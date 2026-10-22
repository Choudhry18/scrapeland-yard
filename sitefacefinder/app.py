"""The local web UI."""

import json
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import cv2
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, faces, search

MAX_PHOTOS = 5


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
        request, "index.html", {"searches": searches, "error": error, "max_photos": MAX_PHOTOS}
    )


@app.post("/searches")
async def create_search(
    request: Request,
    start_url: str = Form(),
    depth: int = Form(ge=0),
    page_limit: int = Form(ge=1),
    photos: list[UploadFile] = File(),
):
    error = None
    if urlsplit(start_url).scheme not in ("http", "https") or not urlsplit(start_url).hostname:
        error = "Enter a start URL that begins with http:// or https://."
    elif not 1 <= len(photos) <= MAX_PHOTOS:
        error = f"Upload 1 to {MAX_PHOTOS} reference photos."
    if error:
        return index(request, error)
    with db.db() as con:
        search_id = con.execute(
            "INSERT INTO searches (start_url, depth, page_limit) VALUES (?, ?, ?)",
            (start_url, depth, page_limit),
        ).lastrowid
        await save_photos(con, search_id, photos)
    return redirect(f"/searches/{search_id}")


@app.get("/searches/{search_id}")
def show_search(request: Request, search_id: int, error: str | None = None):
    with db.db() as con:
        s = get_search(con, search_id)
        if s["status"] == "setup":
            photos = get_photos(con, search_id)
            _, problems = search.check_references(photos)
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
            " WHERE m.search_id = ? GROUP BY m.id ORDER BY m.score DESC",
            (search_id,),
        ).fetchall()
    return templates.TemplateResponse(
        request,
        "search.html",
        {"search": s, "matches": matches, "cutoff": search.DEFAULT_CUTOFF, "floor": search.MATCH_FLOOR},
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
        get_search(con, search_id)
        refs, problems = search.check_references(get_photos(con, search_id))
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
