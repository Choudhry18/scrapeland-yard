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
class Form(dict):
    def getlist(self, key):
        value = self.get(key, [])
        return value if isinstance(value, list) else [value]


assert phone.read_filters(Form(faces="none", screenshots="x", favorites=["only", "exclude"], **{
    "from": "2026-01-01", "to": "1; DROP"})) == {"faces": "none", "from": "2026-01-01"}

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
assert sent[0]["state"] == {"photo": "sff-photo-asset"}  # the prompts stay out of the shared state
assert sent[0]["questions"]["shows"]["instructions"] == "Does `photo` show a cat?"
assert prompt.ask(b"jpeg", {"": "a", "7": "b"}) == ({"": 0.8, "7": 0.1}, 600)

# A screenshot preview is too narrow for Jev, so the scan scales it up. A thin strip stays too small.
shot = phone.jev_image(np.zeros((236, 512, 3), np.uint8))
assert shot and cv2.imdecode(np.frombuffer(shot, np.uint8), 1).shape[0] >= prompt.MIN_SIDE
assert phone.jev_image(np.zeros((10, 1568, 3), np.uint8)) is None

# A network timeout gets a retry, and the next try gives the answer.
real_post, tries = httpx.post, []


def flaky_post(url, **kw):
    tries.append(1)
    if len(tries) == 1:
        raise httpx.ConnectTimeout("[Errno 60] Operation timed out")
    return FakeResponse()


httpx.post = flaky_post
prompt.time.sleep = lambda s: None
assert prompt.ask(b"jpeg", {"": "a"})[0] == {"": 0.8} and len(tries) == 2
httpx.post = real_post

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


def scan(layer_id, limit):
    assert phone.start("SERIAL1", "Test iPhone", layer_id, limit) is None
    while phone._running:
        time.sleep(0.05)
    with db.db() as con:
        return con.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 1").fetchone()


def add_layer(filters, conditions):
    phone.remember("SERIAL1", "Test iPhone")
    with db.db() as con:
        return con.execute("INSERT INTO layers (phone, filters, conditions) VALUES ('SERIAL1', ?, ?)",
                           (json.dumps(filters), json.dumps(conditions))).lastrowid


def state():
    with db.db() as con:
        rows, scores, layers, tags = phone.load(con, "SERIAL1")
    return phone.evaluate(rows, scores, layers, tags)


with db.db() as con:
    tag = {r["name"]: r["id"] for r in con.execute("SELECT * FROM tags")}
assert phone.read_conditions(Form(tag=[str(tag["meme"]), "x", str(tag["blurry"])], keep=["has_not", "has", "bad"],
                                  cutoff=["2", "0.5", "0.5"]), {tag["meme"]: {}, tag["blurry"]: {}}) == [
    {"tag": tag["meme"], "keep": "has_not", "cutoff": 1.0}]

# Layer 1 is free: no screenshots and no faces. It makes no Jev calls.
first = add_layer({"screenshots": "exclude", "faces": "none"}, [])
s = scan(first, 0)
assert (s["status"], s["jev_calls"], s["photos_checked"]) == ("done", 0, 2), dict(s)  # previews for the 2 non-screenshots
counts, kept = state()
assert [(c["in"], c["filters"], c["kept"], c["unchecked"]) for c in counts] == [(3, 2, 2, 0)], counts  # the hidden photo is not stored

with db.db() as con:
    ids = {r["name"]: r["id"] for r in con.execute("SELECT * FROM phone_photos")}
assert "IMG_0004.HEIC" not in ids  # hidden

# Layer 2 asks Jev about one tag, only for the 2 photos that layer 1 keeps. The limit stops it after 1 call.
second = add_layer({}, [{"tag": tag["meme"], "keep": "has_not", "cutoff": 0.5}])
c = state()[0][1]
assert (c["in"], c["scored"], c["kept"], c["unasked"]) == (2, 0, 0, 2), c
s = scan(second, 1)
assert (s["jev_calls"], s["note"]) == (1, "Stopped at the Jev call limit. Apply the layer again to continue."), dict(s)
assert [list(c) for c in calls] == [[str(tag["meme"])]]  # only the tag of the layer
s = scan(second, 10)
assert (s["status"], s["jev_calls"]) == ("done", 1), dict(s)  # only the photo without a score
c = state()[0][1]
assert (c["in"], c["scored"], c["kept"], c["unchecked"]) == (2, 2, 0, 0), c  # every score is 0.9, so no photo is "not a meme"

# Layer 3 uses the free tags. The previews are all the same, so the photos close in time are near-duplicates.
with db.db() as con:
    con.execute("UPDATE layers SET conditions = '[]' WHERE id = ?", (second,))
third = add_layer({}, [{"tag": tag["near-duplicate"], "keep": "has", "cutoff": 0.5}])
counts, kept = state()
assert (counts[2]["in"], counts[2]["free"], counts[2]["kept"], counts[2]["unchecked"]) == (2, 1, 1, 0), counts  # IMG_E0001 and IMG_0005 are a pair; one is sharpest

with db.db() as con:
    _, _, layers, tags = phone.load(con, "SERIAL1")
assert phone.describe(layers[0], tags) == "Not screenshots · No faces"
assert phone.describe(layers[2], tags) == "with near-duplicate (0.5)"

# The favorites filter needs the Photos database.
library.load = lambda: (None, "the phone did not send its Photos database")
fav = add_layer({"favorites": "only"}, [])
s = scan(fav, 10)
assert s["status"] == "failed" and "favorites and album filters need the Photos database" in s["error"], dict(s)
with db.db() as con:
    con.execute("DELETE FROM layers WHERE id = ?", (fav,))
s = scan(first, 10)
assert s["status"] == "done" and s["note"].startswith("Screenshots are a guess"), dict(s)
# A delete removes all the files of the photo, and a second delete finds that the photo is gone.
result = phone.delete("SERIAL1", [ids["IMG_E0001.HEIC"]])
assert result == {"deleted": 1, "missing": [], "failed": []}, result
assert sorted(deleted_keys) == sorted(photos["IMG_E0001.HEIC"]["files"])
with db.db() as con:
    assert con.execute("SELECT COUNT(*) FROM phone_photos WHERE id = ?", (ids["IMG_E0001.HEIC"],)).fetchone()[0] == 0

# A scan that is "running" in the database but not in this server failed, so that the page does not stay locked.
with db.db() as con:
    lost = con.execute("INSERT INTO scans (phone, filters, jev_limit) VALUES ('SERIAL1', '{}', 0)").lastrowid
    assert phone.last_scan(con, "SERIAL1")["status"] == "failed"

# While a scan runs, the page shows the scan screen, and the server refuses changes.
from fastapi.testclient import TestClient
from sitefacefinder import app as web

phone.status = lambda: {"serial": "SERIAL1", "name": "Test iPhone"}
client = TestClient(web.app)
with db.db() as con:
    busy_id = con.execute("INSERT INTO scans (phone, filters, jev_limit) VALUES ('SERIAL1', '{}', 0)").lastrowid
    tag_count = con.execute("SELECT COUNT(*) FROM tags").fetchone()[0]
phone._running[busy_id] = threading.Event()
page = client.get("/phone").text
assert 'id="page" inert' in page and f'action="/phone/scan/{busy_id}/stop"' in page
assert 'id="busy" class="busy" role="dialog" aria-modal="true" aria-labelledby="busy-title" hidden' not in page
for path, data in (("/phone/tags", {"name": "x", "prompt": "y"}), ("/phone/layers", {"action": "save"}),
                   ("/phone/delete", {"photo": "1"})):
    r = client.post(path, data=data, follow_redirects=False)
    assert "scan+is+running" in r.headers["location"], (path, r.headers["location"])
with db.db() as con:
    assert con.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == tag_count
phone._running.clear()
with db.db() as con:
    con.execute("UPDATE scans SET status = 'done' WHERE id = ?", (busy_id,))
page = client.get("/phone").text
assert 'id="page" inert' not in page and "hidden>" in page

# A delete of a Jev tag removes its scores and its layer conditions. A built-in free tag cannot be deleted.
client.post("/phone/tags", data={"name": "receipt", "prompt": "a paper receipt"})
with db.db() as con:
    gone = con.execute("SELECT id FROM tags WHERE name = 'receipt'").fetchone()["id"]
    free_tag = con.execute("SELECT id FROM tags WHERE prompt IS NULL").fetchone()["id"]
    photo_id = con.execute("SELECT id FROM phone_photos").fetchone()["id"]
    con.execute("INSERT INTO tag_scores VALUES (?, ?, 0.9)", (photo_id, gone))
    two = [{"tag": gone, "keep": "has", "cutoff": 0.7}, {"tag": free_tag, "keep": "has", "cutoff": 0.7}]
    used = con.execute("INSERT INTO layers (phone, filters, conditions) VALUES ('SERIAL1', '{}', ?)",
                       (json.dumps(two),)).lastrowid
assert "Deleted+the+tag" in client.post(f"/phone/tags/{gone}/delete", follow_redirects=False).headers["location"]
assert client.post(f"/phone/tags/{free_tag}/delete", follow_redirects=False).status_code == 404
with db.db() as con:
    assert con.execute("SELECT COUNT(*) FROM tags WHERE id = ?", (gone,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM tag_scores WHERE tag_id = ?", (gone,)).fetchone()[0] == 0
    assert json.loads(con.execute("SELECT conditions FROM layers WHERE id = ?", (used,)).fetchone()[0]) == two[1:]
phone._running[busy_id] = threading.Event()
assert "scan+is+running" in client.post(f"/phone/tags/{free_tag}/delete", follow_redirects=False).headers["location"]
phone._running.clear()

print("All checks passed.")
