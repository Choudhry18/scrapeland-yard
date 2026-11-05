"""The local web UI."""

import json
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import cv2
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, faces, phone, prompt, search
from .iphone import NOT_PLUGGED_IN, PhoneError

load_dotenv()  # reads TYPESAFE_API_KEY from the .env file of the project, if one exists

MAX_PHOTOS = 5
PROMPT_LIMIT = 500  # shortcut: a guess, pick the default from the Jev prices


@asynccontextmanager
async def lifespan(app):
    db.init()
    yield


app = FastAPI(lifespan=lifespan)
db.DATA.mkdir(exist_ok=True)
app.mount("/files", StaticFiles(directory=db.DATA), name="files")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def redirect(url: str):
    return RedirectResponse(url, status_code=303)


def get_search(con, search_id: int):
    row = con.execute("SELECT * FROM searches WHERE id = ?", (search_id,)).fetchone()
    if row is None:
        raise HTTPException(404)
    return row


def get_photos(con, search_id: int):
    return con.execute("SELECT * FROM photos WHERE search_id = ? ORDER BY id", (search_id,)).fetchall()


def check_photos(s, photos):
    """Check the reference photos, when the search has a face check."""
    return search.check_references(photos) if s["face_check"] else (None, [])


async def save_photos(con, search_id: int, uploads: list[UploadFile]):
    folder = db.DATA / "searches" / str(search_id) / "references"
    folder.mkdir(parents=True, exist_ok=True)
    for upload in uploads:
        data = await upload.read()
        if not data:
            continue
        photo_id = con.execute(
            "INSERT INTO photos (search_id, path) VALUES (?, '')", (search_id,)
        ).lastrowid
        path = f"searches/{search_id}/references/{photo_id}{Path(upload.filename or '').suffix.lower()}"
        (db.DATA / path).write_bytes(data)
        img = faces.decode(data)
        found = None if img is None else [
            {"bbox": bbox, "embedding": emb.tolist()} for bbox, emb in faces.detect(img)
        ]
        chosen = 0 if found and len(found) == 1 else None
        con.execute(
            "UPDATE photos SET path = ?, faces = ?, chosen = ? WHERE id = ?",
            (path, json.dumps(found) if found is not None else None, chosen, photo_id),
        )


@app.get("/")
def index(request: Request, error: str | None = None):
    with db.db() as con:
        searches = con.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM matches m WHERE m.search_id = s.id) AS match_count"
            " FROM searches s ORDER BY s.id DESC"
        ).fetchall()
    return templates.TemplateResponse(
        request,
        "index.html",
        {"searches": searches, "error": error, "max_photos": MAX_PHOTOS, "prompt_limit": PROMPT_LIMIT},
    )


@app.post("/searches")
async def create_search(
    request: Request,
    start_url: str = Form(),
    depth: int = Form(ge=0),
    page_limit: int = Form(ge=1),
    text: str = Form("", alias="prompt"),
    prompt_limit: int = Form(PROMPT_LIMIT, ge=1),
    photos: list[UploadFile | str] = File([]),
):
    # An empty file input sends one part with no file name, which arrives as an empty string.
    photos = [p for p in photos if not isinstance(p, str) and p.filename]
    text = text.strip() or None
    error = None
    if urlsplit(start_url).scheme not in ("http", "https") or not urlsplit(start_url).hostname:
        error = "Enter a start URL that begins with http:// or https://."
    elif not photos and not text:
        error = "Add reference photos, a prompt, or both."
    elif len(photos) > MAX_PHOTOS:
        error = f"Upload {MAX_PHOTOS} reference photos at most."
    elif text and not prompt.api_key():
        error = "Put TYPESAFE_API_KEY in the .env file and start the server again, to use a prompt."
    if error:
        return index(request, error)
    with db.db() as con:
        search_id = con.execute(
            "INSERT INTO searches (start_url, depth, page_limit, face_check, prompt, prompt_limit)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (start_url, depth, page_limit, bool(photos), text, prompt_limit if text else None),
        ).lastrowid
        await save_photos(con, search_id, photos)
    return redirect(f"/searches/{search_id}")


@app.get("/searches/{search_id}")
def show_search(request: Request, search_id: int, error: str | None = None):
    with db.db() as con:
        s = get_search(con, search_id)
        if s["status"] == "setup":
            photos = get_photos(con, search_id)
            _, problems = check_photos(s, photos)
            return templates.TemplateResponse(
                request,
                "setup.html",
                {
                    "search": s,
                    "photos": [{**p, "faces": json.loads(p["faces"] or "null")} for p in photos],
                    "problems": problems,
                    "error": error,
                    "max_photos": MAX_PHOTOS,
                },
            )
        matches = con.execute(
            "SELECT m.*, GROUP_CONCAT(p.page_url, char(10)) AS pages FROM matches m"
            " LEFT JOIN match_pages p ON p.match_id = m.id"
            " WHERE m.search_id = ? GROUP BY m.id ORDER BY m.face_score DESC, m.prompt_score DESC",
            (search_id,),
        ).fetchall()
    sliders = []  # (score name, label, floor, cutoff) for each check of the search
    if s["face_check"]:
        sliders.append(("face", "Minimum face score", search.FACE_FLOOR, search.FACE_CUTOFF))
    if s["prompt"]:
        sliders.append(("prompt", "Minimum prompt score", search.PROMPT_FLOOR, search.PROMPT_CUTOFF))
    return templates.TemplateResponse(
        request, "search.html", {"search": s, "matches": matches, "sliders": sliders}
    )


@app.get("/searches/{search_id}/status")
def search_status(search_id: int):
    with db.db() as con:
        s = get_search(con, search_id)
        count = con.execute("SELECT COUNT(*) FROM matches WHERE search_id = ?", (search_id,)).fetchone()[0]
    return {
        "status": s["status"],
        "pages_crawled": s["pages_crawled"],
        "images_checked": s["images_checked"],
        "prompt_checks": s["prompt_checks"],
        "source": s["source"],
        "matches": count,
    }


@app.post("/searches/{search_id}/photos")
async def add_photos(search_id: int, photos: list[UploadFile] = File()):
    with db.db() as con:
        get_search(con, search_id)
        if len(get_photos(con, search_id)) + len(photos) > MAX_PHOTOS:
            return redirect(f"/searches/{search_id}?error=A search can have {MAX_PHOTOS} reference photos at most.")
        await save_photos(con, search_id, photos)
    return redirect(f"/searches/{search_id}")


@app.post("/photos/{photo_id}/choose")
def choose_face(photo_id: int, face: int = Form()):
    with db.db() as con:
        photo = con.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
        if photo is None or not 0 <= face < len(json.loads(photo["faces"] or "[]")):
            raise HTTPException(404)
        con.execute("UPDATE photos SET chosen = ? WHERE id = ?", (face, photo_id))
    return redirect(f"/searches/{photo['search_id']}")


@app.post("/photos/{photo_id}/delete")
def delete_photo(photo_id: int):
    with db.db() as con:
        photo = con.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
        if photo is None:
            raise HTTPException(404)
        con.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
    (db.DATA / photo["path"]).unlink(missing_ok=True)
    return redirect(f"/searches/{photo['search_id']}")


@app.get("/photos/{photo_id}/faces/{index}")
def face_crop(photo_id: int, index: int):
    with db.db() as con:
        photo = con.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
    found = json.loads(photo["faces"] or "[]") if photo else []
    if not 0 <= index < len(found):
        raise HTTPException(404)
    img = cv2.imread(str(db.DATA / photo["path"]))
    x1, y1, x2, y2 = found[index]["bbox"]
    pad = (x2 - x1) // 4
    h, w = img.shape[:2]
    crop = img[max(0, y1 - pad) : min(h, y2 + pad), max(0, x1 - pad) : min(w, x2 + pad)]
    return Response(cv2.imencode(".jpg", crop)[1].tobytes(), media_type="image/jpeg")


@app.post("/searches/{search_id}/start")
def start_search(search_id: int):
    with db.db() as con:
        refs, problems = check_photos(get_search(con, search_id), get_photos(con, search_id))
    if problems:
        return redirect(f"/searches/{search_id}")
    if error := search.start(search_id, refs):
        return redirect(f"/searches/{search_id}?error={error}")
    return redirect(f"/searches/{search_id}")


@app.post("/searches/{search_id}/cancel")
def cancel_search(search_id: int):
    search.cancel(search_id)
    return redirect(f"/searches/{search_id}")


@app.post("/searches/{search_id}/delete")
def delete_search(search_id: int):
    with db.db() as con:
        if get_search(con, search_id)["status"] == "running":
            return redirect(f"/searches/{search_id}")
        con.execute("DELETE FROM searches WHERE id = ?", (search_id,))
    shutil.rmtree(db.DATA / "searches" / str(search_id), ignore_errors=True)
    return redirect("/")


def phone_redirect(**params):
    return redirect("/phone?" + urlencode({k: v for k, v in params.items() if v}))


BUSY = "A scan is running. Wait for it to finish, or stop it."


@app.get("/phone")
def phone_page(request: Request, error: str | None = None, result: str | None = None, ask: bool = False):
    st = phone.status()
    info, scan, photos, albums, layers, counts, tags, applied = None, None, [], set(), [], [], {}, set()
    per_call = phone.TOKENS_PER_CALL
    with db.db() as con:
        if st["serial"]:
            info = con.execute("SELECT * FROM phones WHERE serial = ?", (st["serial"],)).fetchone()
            scan = phone.last_scan(con, st["serial"])
            rows, scores, layers, tags = phone.load(con, st["serial"])
            counts, kept = phone.evaluate(rows, scores, layers, tags)
            calls, tokens = con.execute(
                "SELECT SUM(jev_calls), SUM(tokens) FROM scans WHERE phone = ?", (st["serial"],)).fetchone()
            per_call = tokens / calls if calls else phone.TOKENS_PER_CALL
            applied = {layer for (layer,) in con.execute(
                "SELECT json_extract(filters, '$.layer') FROM scans WHERE phone = ? AND status IN ('done', 'cancelled')",
                (st["serial"],))}
            photos = [{**dict(r), "scores": scores.get(r["id"], {})} for r in kept]
            for r in rows:
                albums.update(json.loads(r["albums"] or "[]"))
        else:
            tags = {t["id"]: t for t in con.execute("SELECT * FROM tags WHERE NOT archived ORDER BY id")}
    return templates.TemplateResponse(
        request,
        "phone.html",
        {
            "status": st,
            "info": info,
            "scan": scan,
            "running": bool(scan and scan["status"] == "running"),
            "cost": scan and scan["tokens"] * phone.PRICE,
            "tags": list(tags.values()),
            "layers": [({**x, "text": phone.describe(x, tags)}, c) for x, c in zip(layers, counts)],
            "applied": applied,
            "per_call": per_call,
            "price": phone.PRICE,
            "narrowed": any(x["filters"] or x["conditions"] for x in layers),
            "photos": photos,
            "albums": sorted(albums),
            "cutoff": phone.CUTOFF,
            "jev_limit": phone.JEV_LIMIT,
            "error": error,
            "result": result,
            "ask": ask,
        },
    )


@app.get("/phone/status")
def phone_status():
    st = phone.status()
    with db.db() as con:
        scan = st["serial"] and phone.last_scan(con, st["serial"])
    keys = ("id", "status", "photos_checked", "photos_total", "jev_calls")
    return {"name": st["name"], "scan": {k: scan[k] for k in keys} if scan else None}


@app.post("/phone/layers")
@app.post("/phone/layers/{layer_id}")
async def save_layer(request: Request, layer_id: int | None = None):
    """Add, change, remove or apply a layer. Save and remove are free. Apply runs a scan with the layer."""
    form = await request.form()
    st = phone.status()
    if not st["serial"]:
        return phone_redirect(error=NOT_PLUGGED_IN)
    if phone.running():  # a running scan reads the layers, so they must not change
        return phone_redirect(error=BUSY)
    action = form.get("action", "save")
    phone.remember(st["serial"], st["name"])
    with db.db() as con:
        tags = {t["id"]: t for t in con.execute("SELECT * FROM tags WHERE NOT archived")}
        conditions = phone.read_conditions(form, tags)
        values = (json.dumps(phone.read_filters(form)), json.dumps(conditions))
        if layer_id is None:
            layer_id = con.execute(
                "INSERT INTO layers (phone, filters, conditions) VALUES (?, ?, ?)", (st["serial"], *values)
            ).lastrowid
        elif action == "remove":
            con.execute("DELETE FROM layers WHERE id = ? AND phone = ?", (layer_id, st["serial"]))
            return phone_redirect()
        else:
            con.execute("UPDATE layers SET filters = ?, conditions = ? WHERE id = ? AND phone = ?",
                        (*values, layer_id, st["serial"]))
    if action != "apply":
        return phone_redirect()
    limit = form.get("jev_limit", "")
    if not limit.isdigit():
        return phone_redirect(error="Enter a Jev call limit of 0 or more.")
    if any(tags[c["tag"]]["prompt"] for c in conditions) and int(limit) and not prompt.api_key():
        return phone_redirect(error="Put TYPESAFE_API_KEY in the .env file and start the server again, to use Jev tags.")
    return phone_redirect(error=phone.start(st["serial"], st["name"], layer_id, int(limit)))


@app.post("/phone/scan/{scan_id}/stop")
def stop_scan(scan_id: int):
    phone.stop(scan_id)
    return phone_redirect()


@app.post("/phone/tags")
def add_tag(name: str = Form(), text: str = Form(alias="prompt")):
    if phone.running():
        return phone_redirect(error=BUSY)
    if not name.strip() or not text.strip():
        return phone_redirect(error="A tag needs a name and a prompt.")
    with db.db() as con:
        con.execute("INSERT INTO tags (name, prompt) VALUES (?, ?)", (name.strip(), text.strip()))
    return phone_redirect()


@app.post("/phone/tags/{tag_id}/edit")
def edit_tag(tag_id: int, text: str = Form(alias="prompt")):
    if phone.running():  # a running scan reads the tags, so they must not change
        return phone_redirect(error=BUSY)
    with db.db() as con:
        tag = con.execute("SELECT * FROM tags WHERE id = ? AND NOT archived", (tag_id,)).fetchone()
        if tag is None or tag["prompt"] is None:
            raise HTTPException(404)
        if text.strip() and text.strip() != tag["prompt"]:
            # A changed prompt is a new tag. The old tag keeps its scores in the archive.
            con.execute("UPDATE tags SET archived = 1 WHERE id = ?", (tag_id,))
            new_id = con.execute("INSERT INTO tags (name, prompt) VALUES (?, ?)", (tag["name"], text.strip())).lastrowid
            # The layers use the new tag. Its photos need a Jev call again.
            for layer in con.execute("SELECT id, conditions FROM layers").fetchall():
                conditions = [{**c, "tag": new_id if c["tag"] == tag_id else c["tag"]} for c in json.loads(layer["conditions"])]
                con.execute("UPDATE layers SET conditions = ? WHERE id = ?", (json.dumps(conditions), layer["id"]))
    return phone_redirect()


@app.post("/phone/tags/{tag_id}/delete")
def delete_tag(tag_id: int):
    """Delete a Jev tag and its scores. The layers stop using it. The built-in free tags cannot be deleted."""
    if phone.running():
        return phone_redirect(error=BUSY)
    with db.db() as con:
        tag = con.execute("SELECT * FROM tags WHERE id = ? AND NOT archived", (tag_id,)).fetchone()
        if tag is None or tag["prompt"] is None:
            raise HTTPException(404)
        for layer in con.execute("SELECT id, conditions FROM layers").fetchall():
            conditions = [c for c in json.loads(layer["conditions"]) if c["tag"] != tag_id]
            con.execute("UPDATE layers SET conditions = ? WHERE id = ?", (json.dumps(conditions), layer["id"]))
        con.execute("DELETE FROM tags WHERE id = ?", (tag_id,))  # the foreign key deletes the scores too
    return phone_redirect(result=f'Deleted the tag "{tag["name"]}".')


@app.get("/phone/photos/{photo_id}/preview")
def photo_preview(photo_id: int):
    with db.db() as con:
        row = con.execute("SELECT key FROM phone_photos WHERE id = ?", (photo_id,)).fetchone()
    if row is None:
        raise HTTPException(404)
    try:
        jpeg = phone.preview(row["key"], phone.REVIEW_PREVIEW)
    except PhoneError:
        raise HTTPException(404) from None
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/phone/delete")
def delete_phone_photos(photo: list[int] = Form([]), confirm_count: str = Form("")):
    st = phone.status()
    if not st["serial"]:
        return phone_redirect(error=NOT_PLUGGED_IN)
    if phone.running():  # the scan uses the phone connection
        return phone_redirect(error=BUSY)
    with db.db() as con:
        info = con.execute("SELECT * FROM phones WHERE serial = ?", (st["serial"],)).fetchone()
    mode = info["recently_deleted"] if info else None
    if not photo:
        return phone_redirect(error="Select the photos to delete.")
    if mode == 0 and confirm_count != str(len(photo)):
        return phone_redirect(error="Deletes on this phone are permanent. Type the number of photos to confirm.")
    try:
        done = phone.delete(st["serial"], photo)
    except PhoneError as e:
        return phone_redirect(error=str(e))
    text = f"Deleted {done['deleted']} photos."
    if done["missing"]:
        text += f" Not on the phone now: {', '.join(done['missing'])}."
    if done["failed"]:
        text += f" The phone did not delete: {', '.join(done['failed'])}."
    return phone_redirect(result=text, ask=int(mode is None and done["deleted"] > 0))


@app.post("/phone/recently-deleted")
def set_recently_deleted(answer: str = Form()):
    st = phone.status()
    if not st["serial"] or answer not in ("yes", "no"):
        return phone_redirect(error=NOT_PLUGGED_IN)
    with db.db() as con:
        con.execute(
            "UPDATE phones SET recently_deleted = ? WHERE serial = ?", (int(answer == "yes"), st["serial"])
        )
    return phone_redirect()
