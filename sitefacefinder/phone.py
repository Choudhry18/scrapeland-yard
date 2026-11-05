"""Scan the photos on one phone, and delete photos. docs/phone-cleaner.md gives the design."""

import base64
import json
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import cv2
import numpy as np

from . import db, faces, library, prompt
from .iphone import STILLS, Helper, PhoneError

# All faces that the detector finds count. A 2% minimum missed real people: on a phone preview,
# the faces in a group photo or a screenshot cover 0.1% to 2% of the photo.
FACE_SHARE = 0.0
SCAN_PREVIEW = 1024  # the long side that the scan asks for; an iPhone on iOS 26 sends 512 at most, and Jev accepts 280 to 1568
REVIEW_PREVIEW = 400
CUTOFF = 0.7
JEV_LIMIT = 200
PRICE = 0.042 / 1e6  # dollars for each Jev input token
TOKENS_PER_CALL = 2300  # an estimate before a phone has scans: the tokens of a 512 px preview and 4 tags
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
    # Each pair of checkboxes sends one value or none. Both boxes ticked is the same as no filter.
    picked = {k: set(source.getlist(k)) & allowed for k, allowed in choices}
    filters = {k: v.pop() for k, v in picked.items() if len(v) == 1}
    if album := (source.get("album") or "").strip()[:200]:
        filters["album"] = album
    filters.update({k: source.get(k) for k in ("from", "to") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", source.get(k) or "")})
    return filters


FREE_TAGS = ("screenshot", "near-duplicate", "unpicked burst")  # built-in tags that the tool finds without Jev


def read_conditions(source, tags: dict) -> list[dict]:
    """Return the valid tag conditions of a layer form. A condition keeps the photos that have a tag, or that do not."""
    conditions, seen = [], set()
    for tag, keep, cutoff in zip(source.getlist("tag"), source.getlist("keep"), source.getlist("cutoff")):
        if not tag.isdigit() or int(tag) not in tags or int(tag) in seen or keep not in ("has", "has_not"):
            continue
        try:
            value = min(max(float(cutoff), 0.0), 1.0)
        except ValueError:
            value = CUTOFF
        seen.add(int(tag))
        conditions.append({"tag": int(tag), "keep": keep, "cutoff": value})
    return conditions


def load(con, serial: str):
    """Return the photos of a phone, their Jev scores, its layers, and the tags."""
    rows = con.execute("SELECT * FROM phone_photos WHERE phone = ? ORDER BY taken DESC", (serial,)).fetchall()
    scores: dict[int, dict[int, float]] = {}
    for s in con.execute(
        "SELECT s.* FROM tag_scores s JOIN phone_photos p ON p.id = s.photo_id JOIN tags t ON t.id = s.tag_id"
        " WHERE p.phone = ? AND t.prompt IS NOT NULL", (serial,)
    ):
        scores.setdefault(s["photo_id"], {})[s["tag_id"]] = s["score"]
    tags = {t["id"]: t for t in con.execute("SELECT * FROM tags WHERE NOT archived ORDER BY id")}
    layers = [
        {"id": r["id"], "filters": json.loads(r["filters"]),
         "conditions": [c for c in json.loads(r["conditions"]) if c["tag"] in tags]}
        for r in con.execute("SELECT * FROM layers WHERE phone = ? ORDER BY id", (serial,))
    ]
    return rows, scores, layers, tags


def layer_pass(rows, scores: dict, layer: dict, tags: dict) -> tuple[list, list, dict]:
    """Return the photos that the layer keeps, the photos that it cannot check yet, and the count after each step.

    The steps are in the order of Apply: the filters, the free tag rules, and then the Jev tag rules.
    The tool finds the free tags here and adds them to scores. It finds near-duplicates
    only among the photos that pass the filters of the layer.
    """
    f = layer["filters"]
    counts = {"in": len(rows)}
    rows = [r for r in rows if meta_ok(r, f)]
    no_faces = [r for r in rows if f.get("faces") and r["faces"] is None]
    rows = [r for r in rows if faces_ok(r, f)]
    free_rules = [c for c in layer["conditions"] if tags[c["tag"]]["prompt"] is None]
    jev_rules = [c for c in layer["conditions"] if tags[c["tag"]]["prompt"] is not None]
    names = {c["tag"]: tags[c["tag"]]["name"] for c in free_rules}
    dups = near_duplicates(rows) if "near-duplicate" in names.values() else {}

    def holds(s, rules):
        return all((s[c["tag"]] >= c["cutoff"]) == (c["keep"] == "has") for c in rules)

    no_hash, passed = [], []
    for r in rows:
        s = scores.setdefault(r["id"], {})
        for tag, name in names.items():
            value = {"screenshot": float(r["screenshot"]), "near-duplicate": dups.get(r["id"]),
                     "unpicked burst": float(bool(r["burst"]) and not r["burst_picked"])}.get(name)
            if value is not None:
                s[tag] = value
        if any(c["tag"] not in s for c in free_rules):
            no_hash.append(r)
        elif holds(s, free_rules):
            passed.append(r)
    unasked = [r for r in passed if any(c["tag"] not in scores[r["id"]] for c in jev_rules)]
    asked = [r for r in passed if all(c["tag"] in scores[r["id"]] for c in jev_rules)]
    kept = [r for r in asked if holds(scores[r["id"]], jev_rules)]
    counts.update(filters=len(rows), free=len(passed), scored=len(passed) - len(unasked), kept=len(kept),
                  no_faces=len(no_faces), no_hash=len(no_hash), unasked=len(unasked),
                  free_rules=bool(free_rules), jev_rules=bool(jev_rules))
    counts["unchecked"] = len(no_faces) + len(no_hash) + len(unasked)
    return kept, no_faces + no_hash + unasked, counts


def describe(layer: dict, tags: dict) -> str:
    """Return the filters and the tag rules of a layer in words."""
    labels = {"screenshots": {"only": "Screenshots", "exclude": "Not screenshots"},
              "faces": {"any": "With faces", "none": "No faces"},
              "favorites": {"only": "Favorites", "exclude": "Not favorites"}}
    f = layer["filters"]
    words = [labels[k][f[k]] for k in labels if f.get(k)]
    words += [f"{text} {f[k]}" for k, text in (("album", "Album"), ("from", "From"), ("to", "To")) if f.get(k)]
    words += [f"{'with' if c['keep'] == 'has' else 'without'} {tags[c['tag']]['name']} ({c['cutoff']})"
              for c in layer["conditions"]]
    return " · ".join(words) or "No filters"


def evaluate(rows, scores: dict, layers: list, tags: dict) -> tuple[list[dict], list]:
    """Send the photos through the layers in sequence. Return the counts of each layer and the photos that stay."""
    counts = []
    for layer in layers:
        rows, _, layer_counts = layer_pass(rows, scores, layer, tags)
        counts.append(layer_counts)
    return counts, rows


def remember(serial: str, name: str):
    with db.db() as con:
        con.execute(
            "INSERT INTO phones (serial, name) VALUES (?, ?) ON CONFLICT (serial) DO UPDATE SET name = ?",
            (serial, name, name),
        )


def start(serial: str, name: str, layer_id: int, limit: int) -> str | None:
    """Apply one layer in the background. Return an error message when a scan is running."""
    with _lock:
        if _running:
            return "A scan is running. Wait for it to finish, or stop it."
        remember(serial, name)
        with db.db() as con:
            layer = con.execute("SELECT * FROM layers WHERE id = ? AND phone = ?", (layer_id, serial)).fetchone()
            if layer is None:
                return "The layer does not exist."
            scan_id = con.execute(
                "INSERT INTO scans (phone, filters, jev_limit) VALUES (?, ?, ?)",
                (serial, json.dumps({"layer": layer_id, **json.loads(layer["filters"])}), limit),
            ).lastrowid
        stop = _running[scan_id] = threading.Event()
    threading.Thread(target=_run, args=(scan_id, serial, layer_id, stop), daemon=True).start()
    return None


def running() -> set[int]:
    """Return the ids of the scans that run in this server now."""
    with _lock:
        return set(_running)


def last_scan(con, serial: str):
    """Return the last scan of a phone. A scan that is "running" in the database but not in this server failed."""
    scan = con.execute("SELECT * FROM scans WHERE phone = ? ORDER BY id DESC LIMIT 1", (serial,)).fetchone()
    if scan and scan["status"] == "running" and scan["id"] not in running():
        # The WHERE clause keeps a status that the scan wrote just now.
        con.execute("UPDATE scans SET status = 'failed', error = ? WHERE id = ? AND status = 'running'",
                    ("The server stopped during the scan. Apply the layer again to continue.", scan["id"]))
        scan = con.execute("SELECT * FROM scans WHERE id = ?", (scan["id"],)).fetchone()
    return scan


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


def _run(scan_id: int, serial: str, layer_id: int, stop: threading.Event):
    """Apply a layer to the photos that the layers before it keep.

    Step 1 gets the free data (faces, hash) when the layer needs it. Step 2 asks Jev, only for the
    photos that pass all the free checks of the layer. Thus each layer makes the Jev calls of the next layer fewer.
    """
    errors: list[str] = []
    limit_reached = threading.Event()
    warning = None

    def work(fn, rows):
        def one(row):
            if stop.is_set():
                return
            try:
                fn(row)
            except LimitReached:
                limit_reached.set()
                stop.set()
            except Exception as e:
                errors.append(str(e))
                stop.set()
            with db.db() as con:
                con.execute("UPDATE scans SET photos_checked = photos_checked + 1 WHERE id = ?", (scan_id,))

        with db.db() as con:
            con.execute("UPDATE scans SET photos_total = COALESCE(photos_total, 0) + ? WHERE id = ?",
                        (len(rows), scan_id))
        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(one, rows))

    try:
        files = helper.call("list", timeout=900)["files"]  # a large phone can take minutes for its catalog
        photos = group(files)
        lib, reason = library.load()
        with db.db() as con:
            rows, scores, layers, tags = load(con, serial)
        index = next(i for i, layer in enumerate(layers) if layer["id"] == layer_id)
        layer = layers[index]
        f = layer["filters"]
        if lib is None and any(x["filters"].get("favorites") or x["filters"].get("album") for x in layers[: index + 1]):
            raise PhoneError(f"The favorites and album filters need the Photos database, but {reason}.")
        if lib is None:
            warning = f"Screenshots are a guess, because {reason}."
        else:
            photos = add_facts(photos, lib)
        with db.db() as con:
            con.execute("UPDATE scans SET note = ? WHERE id = ?", (warning, scan_id))
            _store(con, serial, photos)
            rows, scores, layers, tags = load(con, serial)
        _, before = evaluate(rows, scores, layers[:index], tags)
        free = [c for c in layer["conditions"] if tags[c["tag"]]["prompt"] is None]
        jev = {c["tag"]: tags[c["tag"]] for c in layer["conditions"] if tags[c["tag"]]["prompt"] is not None}

        # Step 1: the free data, for the photos that pass the filters that need no preview.
        if f.get("faces") or any(tags[c["tag"]]["name"] == "near-duplicate" for c in free):
            work(_free_data, [r for r in before if meta_ok(r, f) and (r["hash"] is None or r["faces"] is None)])
            with db.db() as con:
                rows, scores, layers, tags = load(con, serial)
            _, before = evaluate(rows, scores, layers[:index], tags)

        # Step 2: Jev, for the photos that pass all the free checks of the layer and have no score yet.
        if jev and not stop.is_set():
            passed, _, _ = layer_pass(before, scores, {**layer, "conditions": free}, tags)
            todo = [(r, {str(t): jev[t]["prompt"] for t in jev if t not in scores.get(r["id"], {})}) for r in passed]
            work(lambda item: _ask(scan_id, *item), [item for item in todo if item[1]])
        status, error = ("cancelled" if stop.is_set() and not limit_reached.is_set() else "done"), None
    except Exception as e:
        status, error = "failed", str(e)
    note = warning
    if errors:
        status, error = "failed", errors[0]
    elif limit_reached.is_set() and error is None:
        note = " ".join(filter(None, ["Stopped at the Jev call limit. Apply the layer again to continue.", note]))
    try:
        with db.db() as con:
            con.execute("UPDATE scans SET status = ?, error = ?, note = ? WHERE id = ?", (status, error, note, scan_id))
    finally:
        with _lock:
            _running.pop(scan_id, None)


def _free_data(row):
    img = faces.decode(preview(row["key"], SCAN_PREVIEW))
    if img is not None:
        with db.db() as con:
            con.execute("UPDATE phone_photos SET faces = ?, hash = ?, sharpness = ? WHERE id = ?",
                        (*free_data(img), row["id"]))
    return img


def jev_image(img) -> bytes | None:
    """Return the preview as a JPEG for Jev. A screenshot preview is about 512 x 236, so scale it up."""
    h, w = img.shape[:2]
    if min(h, w) < prompt.MIN_SIDE:
        scale = prompt.MIN_SIDE / min(h, w)
        img = cv2.resize(img, (math.ceil(w * scale), math.ceil(h * scale)), interpolation=cv2.INTER_CUBIC)
    return prompt.prepare(img)


def _ask(scan_id: int, row, todo: dict[str, str]):
    img = _free_data(row) if row["hash"] is None else faces.decode(preview(row["key"], SCAN_PREVIEW))
    jpeg = img is not None and jev_image(img)
    if not jpeg:
        return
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
