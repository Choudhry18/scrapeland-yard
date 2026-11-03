"""Self-check for the Phone page, with a fake phone. Run it with `uv run python -m tests.check_phone`."""

import base64
import json
import tempfile
import threading
import time
from pathlib import Path

import cv2
import httpx
import numpy as np

import sqlite3

from sitefacefinder import db, faces, library, phone, prompt


def file(name, uti="public.heic", taken=1000.0, camera_date=True, burst=None, picked=False):
    return {"key": f"k-{name}", "asset": None, "folder": "202601__", "name": name, "uti": uti, "taken": taken,
            "camera_date": camera_date, "burst": burst, "burst_picked": picked}


# A Live Photo, its edit and its sidecar are one photo. A video alone is not a photo.
files = [
    file("IMG_0001.HEIC"), file("IMG_0001.MOV", "com.apple.quicktime-movie"), file("IMG_E0001.HEIC"),
    file("IMG_O0001.AAE", "com.apple.photos.aae"), file("IMG_0002.MOV", "com.apple.quicktime-movie"),
    file("IMG_0003.PNG", "public.png", taken=5000.0, camera_date=False),
    file("IMG_0004.HEIC", taken=1010.0, burst="b1"), file("IMG_0005.HEIC", taken=1011.0, burst="b1", picked=True),
]
photos = {p["name"]: p for p in phone.group(files)}
assert sorted(photos) == ["IMG_0003.PNG", "IMG_0004.HEIC", "IMG_0005.HEIC", "IMG_E0001.HEIC"], photos
assert sorted(photos["IMG_E0001.HEIC"]["files"]) == ["k-IMG_0001.HEIC", "k-IMG_0001.MOV", "k-IMG_E0001.HEIC",
                                                     "k-IMG_O0001.AAE"]
assert photos["IMG_0003.PNG"]["screenshot"] and not photos["IMG_0004.HEIC"]["screenshot"]

# The filters accept only known values.
assert phone.read_filters({"faces": "none", "screenshots": "x", "from": "2026-01-01", "to": "1; DROP"}) == {
    "faces": "none", "from": "2026-01-01"}

# Near-duplicates: the sharpest photo of the group is not a near-duplicate. A far-off photo is not in the group.
rows = [{"id": 1, "hash": "ff00ff00ff00ff00", "taken": 0, "sharpness": 5},
        {"id": 2, "hash": "ff00ff00ff00ff01", "taken": 10, "sharpness": 9},
        {"id": 3, "hash": "ff00ff00ff00ff00", "taken": 9999, "sharpness": 1}]
assert phone.near_duplicates(rows) == {1: 1.0, 2: 0.0, 3: 0.0}

# One Jev request asks all the prompts. A single prompt sends the same request as before.
sent = []


class FakeResponse:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"answers": {"shows": {"noul": 0.8}, "shows7": {"noul": 0.1}}, "usage": {"input_tokens": 600}}


httpx.post = lambda url, **kw: sent.append(json.loads(kw["files"]["request"][1])) or FakeResponse()
assert prompt.score(b"jpeg", "a cat") == 0.8
assert sent[0]["state"]["prompt"] == "a cat" and "Does `photo` show what `prompt` describes?" in json.dumps(sent[0])
assert prompt.ask(b"jpeg", {"": "a", "7": "b"}) == ({"": 0.8, "7": 0.1}, 600)

# The Photos database: favorites, albums, hidden photos and screenshots, matched by asset UUID or by name and date.
lib_path = Path(tempfile.mkdtemp()) / "Photos.sqlite"
fake = sqlite3.connect(lib_path)
fake.executescript(f"""
    CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZFILENAME TEXT, ZDATECREATED REAL, ZFAVORITE INT,
        ZHIDDEN INT, ZISDETECTEDSCREENSHOT INT, ZKINDSUBTYPE INT, ZTRASHEDSTATE INT);
    CREATE TABLE ZADDITIONALASSETATTRIBUTES (Z_PK INTEGER PRIMARY KEY, ZASSET INT, ZORIGINALFILENAME TEXT);
    INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (1, 4, 'IMG_0005.HEIC');
    INSERT INTO ZASSET VALUES (4, 'dddd-4', 'IMG_5555.HEIC', {1011 + 2 * 3600 - library.APPLE_EPOCH}, 0, 0, 0, 0, 0);
    INSERT INTO ZASSET VALUES (5, 'eeee-5', 'IMG_0005.HEIC', {1011 + 600 - library.APPLE_EPOCH}, 1, 0, 0, 0, 0);
    CREATE TABLE ZGENERICALBUM (Z_PK INTEGER PRIMARY KEY, ZKIND INT, ZTRASHEDSTATE INT, ZTITLE TEXT);
    CREATE TABLE Z_3MEMORIESBEINGCURATEDASSETS (Z_3CURATEDASSETS INT, Z_56MEMORIESBEINGCURATEDASSETS INT);
    CREATE TABLE Z_33ASSETS (Z_33ALBUMS INT, Z_3ASSETS INT, Z_FOK_3ASSETS INT);
    INSERT INTO ZASSET VALUES (1, 'aaaa-1', 'IMG_0001.HEIC', {1000 - library.APPLE_EPOCH}, 1, 0, 0, 0, 0);
    INSERT INTO ZASSET VALUES (2, 'BBBB-2', 'IMG_0004.HEIC', {1010 - library.APPLE_EPOCH}, 0, 1, 0, 0, 0);
    INSERT INTO ZASSET VALUES (3, 'CCCC-3', 'IMG_0003.PNG', {5000 - library.APPLE_EPOCH}, 0, 0, 0, 10, 0);
    INSERT INTO ZGENERICALBUM VALUES (33, 2, 0, 'Trip');
    INSERT INTO ZGENERICALBUM VALUES (34, 1000, 0, 'Smart album');
    INSERT INTO Z_33ASSETS VALUES (33, 1, 0);
""")
fake.commit()
fake.close()
lib = library.read(lib_path)
grouped = phone.group(files)
kept = {p["name"]: p for p in phone.add_facts(grouped, lib)}
assert "IMG_0004.HEIC" not in kept  # hidden
assert kept["IMG_E0001.HEIC"]["favorite"] and kept["IMG_E0001.HEIC"]["albums"] == ["Trip"]  # name and date
assert kept["IMG_0003.PNG"]["screenshot"]
# IMG_0005 matches by its original name with a 2-hour time zone offset, not the asset with the same name 10 minutes off.
assert kept["IMG_0005.HEIC"]["favorite"] is False
assert lib.find({"taken": 1011.0 + 600 + 90, "original": "IMG_0005.HEIC"}) is None  # 90 s off is not a time zone

# Two different stills with the same name stay two photos, so that one delete never removes both.
twins = phone.group([file("IMG_0009.HEIC"), file("IMG_0009.JPG", taken=2000.0), file("IMG_0009.MOV", "public.movie")])
assert sorted(len(p["files"]) for p in twins) == [1, 1]
assert phone.group([file("IMG_0010.HEIC", "public.image")])  # iOS 26 sends "public.image" for stills
row = {"favorite": 1, "albums": '["Trip"]', "screenshot": 0, "taken": 1000.0}
assert phone.meta_ok(row, {"favorites": "only", "album": "Trip"}) and not phone.meta_ok(row, {"favorites": "exclude"})
assert not phone.meta_ok({**row, "favorite": None}, {"favorites": "exclude"})  # unknown never passes

# A scan with a fake phone.
db.DATA = Path(tempfile.mkdtemp())
db.DB_PATH = db.DATA / "test.db"
db.init()
preview = base64.b64encode(cv2.imencode(".jpg", np.full((768, 1024, 3), 128, np.uint8))[1].tobytes()).decode()
deleted_keys = []


class FakeHelper:
    def call(self, op, timeout=60, **args):
        if op == "list":
            return {"files": [f for f in files if f["key"] not in deleted_keys]}
        if op == "thumb":
            return {"jpeg": preview}
        if op == "delete":
            deleted_keys.extend(args["keys"])
            return {"deleted": args["keys"], "missing": [], "failed": []}
        raise AssertionError(op)


phone.helper = FakeHelper()
library.load = lambda: (lib, None)
faces.count = lambda img, share: 0
calls = []
prompt.ask = lambda jpeg, prompts: calls.append(prompts) or ({k: 0.9 for k in prompts}, 100)


def scan(filters, limit):
    assert phone.start("SERIAL1", "Test iPhone", filters, limit) is None
    while phone._running:
        time.sleep(0.05)
    with db.db() as con:
        return con.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 1").fetchone()


s = scan({"screenshots": "exclude"}, 1)
assert (s["status"], s["note"], s["jev_calls"], s["tokens"]) == ("done", "Stopped at the Jev call limit.", 1, 100), dict(s)
assert len(calls[0]) == 4  # the four built-in tags that use Jev, in one request
s = scan({"screenshots": "exclude"}, 10)
assert (s["status"], s["note"], s["jev_calls"]) == ("done", None, 1), dict(s)  # only the photo without scores
with db.db() as con:
    tag = {r["name"]: r["id"] for r in con.execute("SELECT * FROM tags")}
    score = {(r["photo_id"], r["tag_id"]): r["score"] for r in con.execute("SELECT * FROM tag_scores")}
    ids = {r["name"]: r["id"] for r in con.execute("SELECT * FROM phone_photos")}
assert score[ids["IMG_0005.HEIC"], tag["unpicked burst"]] == 0.0
assert (ids["IMG_0003.PNG"], tag["screenshot"]) not in score  # the filter excluded the screenshot
# The previews are all the same, so the photos taken close in time are near-duplicates, except the sharpest.
assert sum(score[ids[n], tag["near-duplicate"]] for n in ("IMG_E0001.HEIC", "IMG_0005.HEIC")) == 1

# The hidden photo is not stored, and the favorites filter needs the Photos database.
assert "IMG_0004.HEIC" not in ids
library.load = lambda: (None, "the phone did not send its Photos database")
s = scan({"favorites": "only"}, 10)
assert s["status"] == "failed" and "favorites and album filters need the Photos database" in s["error"], dict(s)
s = scan({}, 10)
assert s["status"] == "done" and s["note"].startswith("Screenshots are a guess"), dict(s)

# A delete removes all the files of the photo, and a second delete finds that the photo is gone.
result = phone.delete("SERIAL1", [ids["IMG_E0001.HEIC"]])
assert result == {"deleted": 1, "missing": [], "failed": []}, result
assert sorted(deleted_keys) == sorted(photos["IMG_E0001.HEIC"]["files"])
with db.db() as con:
    assert con.execute("SELECT COUNT(*) FROM phone_photos WHERE id = ?", (ids["IMG_E0001.HEIC"],)).fetchone()[0] == 0

print("All checks passed.")
