"""Scan the photos on one phone, and delete photos. docs/phone-cleaner.md gives the design."""

import base64
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import cv2
import numpy as np

from . import db, faces, library, prompt
from .iphone import STILLS, Helper, PhoneError

FACE_SHARE = 0.02  # a face that covers less of the photo is in the background and does not count
SCAN_PREVIEW = 1024  # the long side that the scan asks for; an iPhone on iOS 26 sends 512 at most, and Jev accepts 280 to 1568
REVIEW_PREVIEW = 400
CUTOFF = 0.7
JEV_LIMIT = 200
PRICE = 0.042 / 1e6  # dollars for each Jev input token
WORKERS = 6  # photos checked in parallel, so that the Jev calls overlap
DUP_BITS = 6  # two hashes that differ in this many of 64 bits or fewer are near-duplicates
DUP_WINDOW = 120  # shortcut: compares only photos taken within 2 minutes; compare all pairs if far-apart copies matter

helper = Helper()
_running: dict[int, threading.Event] = {}
_lock = threading.Lock()


class LimitReached(Exception):
    pass


def status() -> dict:
    try:
        return helper.call("status", timeout=5)
    except PhoneError:
        return {"name": None, "serial": None}


def group(files: list[dict]) -> list[dict]:
    """Return one dict for each photo. A photo is a still and the files that belong to it."""
    groups: dict[tuple, list[dict]] = {}
    for f in files:
        # IMG_1234.HEIC, IMG_1234.MOV (Live Photo), IMG_E1234.HEIC (edit) and IMG_O1234.AAE are one photo.
        # shortcut: groups by file name only; use groupUUID or sidecarFiles if a real phone shows other names
        stem = re.sub(r"^([A-Za-z]+_)[EO](?=\d)", r"\1", f["name"].rsplit(".", 1)[0])
        groups.setdefault((f["folder"], stem.upper()), []).append(f)
    photos = []
    for group_files in groups.values():
        stills = [f for f in group_files if f["uti"] in STILLS]
        if not stills:
            continue  # a video
        if sum("_E" not in f["name"].upper() for f in stills) > 1:
            # Two different photos can have the same name. Do not join them, so that one delete never removes both.
            photos += [photo(f, f, [f]) for f in stills]
            continue
        still = max(stills, key=lambda f: "_E" in f["name"].upper())  # the edit is what the phone shows
        original = min(stills, key=lambda f: "_E" in f["name"].upper())
        photos.append(photo(still, original, group_files))
    return photos


def photo(still: dict, original: dict, group_files: list[dict]) -> dict:
    return {
        "key": still["key"],
        "name": still["name"],
        "files": [still["key"]] + [f["key"] for f in group_files if f is not still],
        "original": original["name"],
        "taken": still["taken"],
        # A guess from the file type. The Photos database replaces it, when the tool can read the database.
        "screenshot": still["name"].upper().endswith(".PNG"),
        "favorite": None,
        "albums": None,
        "burst": still["burst"],
        "burst_picked": still["burst_picked"],
    }


def add_facts(photos: list[dict], lib: library.Library) -> list[dict]:
    """Add the facts from the Photos database. Remove hidden photos."""
    kept = []
    for p in photos:
        if facts := lib.find(p):
            if facts["hidden"]:
                continue
            p.update(screenshot=facts["screenshot"], favorite=facts["favorite"], albums=facts["albums"])
        kept.append(p)
    return kept


def meta_ok(row, filters: dict) -> bool:
    """Return True when the photo passes the filters that do not need the preview."""
    shots = filters.get("screenshots")
    if (shots == "only" and not row["screenshot"]) or (shots == "exclude" and row["screenshot"]):
        return False
    favorites = filters.get("favorites")
    if favorites and (row["favorite"] is None or bool(row["favorite"]) != (favorites == "only")):
        return False
    if filters.get("album") and filters["album"] not in json.loads(row["albums"] or "[]"):
        return False
    day = row["taken"] is not None and datetime.fromtimestamp(row["taken"]).date().isoformat()
    if filters.get("from") and (not day or day < filters["from"]):
        return False
    return not (filters.get("to") and (not day or day > filters["to"]))


def faces_ok(row, filters: dict) -> bool:
    want = filters.get("faces")
    if not want:
        return True
    if row["faces"] is None:
        return False  # the tool did not get a preview of this photo
    return row["faces"] == 0 if want == "none" else row["faces"] > 0


def free_data(img) -> tuple[int, str, float]:
    """Return the face count, the perceptual hash, and the sharpness of a preview."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()  # difference hash
    hash_hex = f"{int(''.join('1' if b else '0' for b in bits), 2):016x}"
    return faces.count(img, FACE_SHARE), hash_hex, float(cv2.Laplacian(gray, cv2.CV_64F).var())


def near_duplicates(rows) -> dict[int, float]:
    """Return 1 for each photo that is a near-duplicate of a sharper photo, else 0."""
    rows = sorted((r for r in rows if r["hash"] and r["taken"] is not None), key=lambda r: r["taken"])
    parent = {r["id"]: r["id"] for r in rows}

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    for i, a in enumerate(rows):
        for b in rows[i + 1 :]:
            if b["taken"] - a["taken"] > DUP_WINDOW:
                break
            if bin(int(a["hash"], 16) ^ int(b["hash"], 16)).count("1") <= DUP_BITS:
                parent[root(b["id"])] = root(a["id"])
    groups: dict[int, list] = {}
    for r in rows:
        groups.setdefault(root(r["id"]), []).append(r)
    result = {r["id"]: 0.0 for r in rows}
    for members in groups.values():
        sharpest = max(members, key=lambda r: r["sharpness"] or 0)
        for r in members:
            result[r["id"]] = float(r is not sharpest)
    return result


def preview(key: str, size: int) -> bytes:
    """Return a JPEG preview from the phone. The first call waits for the catalog of the phone."""
    return base64.b64decode(helper.call("thumb", timeout=900, key=key, size=size)["jpeg"])


def read_filters(source) -> dict:
    """Return the valid filters from a form or a query string."""
    choices = (("faces", {"none", "any"}), ("screenshots", {"only", "exclude"}), ("favorites", {"only", "exclude"}))
    filters = {k: source.get(k) for k, allowed in choices if source.get(k) in allowed}
    if album := (source.get("album") or "").strip()[:200]:
        filters["album"] = album
    filters.update({k: source.get(k) for k in ("from", "to") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", source.get(k) or "")})
    return filters


def start(serial: str, name: str, filters: dict, limit: int) -> str | None:
    """Start a scan. Return an error message when a scan is running."""
    with _lock:
        if _running:
            return "A scan is running. Wait for it to finish, or stop it."
        with db.db() as con:
            con.execute(
                "INSERT INTO phones (serial, name) VALUES (?, ?) ON CONFLICT (serial) DO UPDATE SET name = ?",
                (serial, name, name),
            )
            scan_id = con.execute(
                "INSERT INTO scans (phone, filters, jev_limit) VALUES (?, ?, ?)", (serial, json.dumps(filters), limit)
            ).lastrowid
        stop = _running[scan_id] = threading.Event()
    threading.Thread(target=_run, args=(scan_id, serial, filters, stop), daemon=True).start()
    return None


def stop(scan_id: int):
    if event := _running.get(scan_id):
        event.set()


def _store(con, serial: str, photos: list[dict]):
    con.executemany(
        "INSERT INTO phone_photos (phone, key, name, files, taken, screenshot, burst, burst_picked, favorite, albums)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (phone, key) DO UPDATE SET name = excluded.name,"
        " files = excluded.files, taken = excluded.taken, screenshot = excluded.screenshot,"
        " burst = excluded.burst, burst_picked = excluded.burst_picked, favorite = excluded.favorite,"
        " albums = excluded.albums",
        [(serial, p["key"], p["name"], json.dumps(p["files"]), p["taken"], p["screenshot"], p["burst"],
          p["burst_picked"], p["favorite"], None if p["albums"] is None else json.dumps(p["albums"]))
         for p in photos],
    )
    keys = {p["key"] for p in photos}
    gone = [r["id"] for r in con.execute("SELECT id, key FROM phone_photos WHERE phone = ?", (serial,))
            if r["key"] not in keys]
    con.executemany("DELETE FROM phone_photos WHERE id = ?", [(i,) for i in gone])


def _run(scan_id: int, serial: str, filters: dict, stop: threading.Event):
    errors: list[str] = []
    limit_reached = threading.Event()
    warning = None
    try:
        files = helper.call("list", timeout=900)["files"]  # a large phone can take minutes for its catalog
        photos = group(files)
        lib, reason = library.load()
        if lib is None and (filters.get("favorites") or filters.get("album")):
            raise PhoneError(f"The favorites and album filters need the Photos database, but {reason}.")
        if lib is None:
            warning = f"Screenshots are a guess, because {reason}."
        else:
            photos = add_facts(photos, lib)
        with db.db() as con:
            con.execute("UPDATE scans SET note = ? WHERE id = ?", (warning, scan_id))
            _store(con, serial, photos)
            rows = [r for r in con.execute("SELECT * FROM phone_photos WHERE phone = ? ORDER BY taken", (serial,))
                    if meta_ok(r, filters)]
            tags = con.execute("SELECT * FROM tags WHERE enabled AND NOT archived").fetchall()
            scored = {tuple(r) for r in con.execute(
                "SELECT s.photo_id, s.tag_id FROM tag_scores s JOIN phone_photos p ON p.id = s.photo_id"
                " WHERE p.phone = ?", (serial,))}
            con.execute("UPDATE scans SET photos_total = ? WHERE id = ?", (len(rows), scan_id))
        jev = [t for t in tags if t["prompt"]]

        def check(row):
            if stop.is_set():
                return
            try:
                _check(scan_id, row, jev, scored, filters)
            except LimitReached:
                limit_reached.set()
                stop.set()
            except Exception as e:
                errors.append(str(e))
                stop.set()

        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(check, rows))
        _free_tags(serial, filters, {t["name"]: t["id"] for t in tags if not t["prompt"]})
        status, error = ("cancelled" if stop.is_set() and not limit_reached.is_set() else "done"), None
    except Exception as e:
        status, error = "failed", str(e)
    note = warning
    if errors:
        status, error = "failed", errors[0]
    elif limit_reached.is_set() and error is None:
        note = " ".join(filter(None, ["Stopped at the Jev call limit.", note]))
    try:
        with db.db() as con:
            con.execute("UPDATE scans SET status = ?, error = ?, note = ? WHERE id = ?", (status, error, note, scan_id))
    finally:
        with _lock:
            _running.pop(scan_id, None)


def _check(scan_id: int, row, jev: list, scored: set, filters: dict):
    todo = {str(t["id"]): t["prompt"] for t in jev if (row["id"], t["id"]) not in scored}
    img = None
    if row["hash"] is None:
        img = faces.decode(preview(row["key"], SCAN_PREVIEW))
        if img is not None:
            with db.db() as con:
                con.execute("UPDATE phone_photos SET faces = ?, hash = ?, sharpness = ? WHERE id = ?",
                            (*free_data(img), row["id"]))
                row = con.execute("SELECT * FROM phone_photos WHERE id = ?", (row["id"],)).fetchone()
    if faces_ok(row, filters) and todo:
        if img is None:
            img = faces.decode(preview(row["key"], SCAN_PREVIEW))
        jpeg = img is not None and prompt.prepare(img)
        if jpeg:
            with db.db() as con:
                reserved = con.execute(
                    "UPDATE scans SET jev_calls = jev_calls + 1 WHERE id = ? AND jev_calls < jev_limit", (scan_id,)
                ).rowcount
            if not reserved:
                raise LimitReached
            scores, tokens = prompt.ask(jpeg, todo)
            with db.db() as con:
                con.executemany("INSERT OR REPLACE INTO tag_scores VALUES (?, ?, ?)",
                                [(row["id"], int(k), v) for k, v in scores.items()])
                con.execute("UPDATE scans SET tokens = tokens + ? WHERE id = ?", (tokens, scan_id))
    with db.db() as con:
        con.execute("UPDATE scans SET photos_checked = photos_checked + 1 WHERE id = ?", (scan_id,))


def _free_tags(serial: str, filters: dict, free: dict[str, int]):
    """Give the built-in tags that do not use Jev to the photos that pass the filters."""
    with db.db() as con:
        rows = [r for r in con.execute("SELECT * FROM phone_photos WHERE phone = ?", (serial,))
                if meta_ok(r, filters) and faces_ok(r, filters)]
        scores = []
        if "screenshot" in free:
            scores += [(r["id"], free["screenshot"], float(r["screenshot"])) for r in rows]
        if "unpicked burst" in free:
            scores += [(r["id"], free["unpicked burst"], float(bool(r["burst"]) and not r["burst_picked"])) for r in rows]
        if "near-duplicate" in free:
            scores += [(i, free["near-duplicate"], s) for i, s in near_duplicates(rows).items()]
        con.executemany("INSERT OR REPLACE INTO tag_scores VALUES (?, ?, ?)", scores)


def delete(serial: str, photo_ids: list[int]) -> dict:
    """Find the photos on the phone again, and delete all their files. Return the names of the problems."""
    with db.db() as con:
        rows = con.execute(
            f"SELECT * FROM phone_photos WHERE phone = ? AND id IN ({','.join('?' * len(photo_ids))})",
            (serial, *photo_ids),
        ).fetchall()
    on_phone = {f["key"] for f in helper.call("list", timeout=900)["files"]}
    missing = [r["name"] for r in rows if r["key"] not in on_phone]
    found = [r for r in rows if r["key"] in on_phone]
    keys = [k for r in found for k in json.loads(r["files"]) if k in on_phone]
    result = helper.call("delete", timeout=300, keys=keys) if keys else {"deleted": [], "failed": []}
    deleted = set(result["deleted"])
    gone = [r for r in found if r["key"] in deleted]
    with db.db() as con:
        con.executemany("DELETE FROM phone_photos WHERE id = ?", [(r["id"],) for r in gone])
    return {
        "deleted": len(gone),
        "missing": missing,
        "failed": [r["name"] for r in found if r["key"] not in deleted],
    }
