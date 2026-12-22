"""The local web UI."""

import base64
import io
import json
import os
import secrets
import shutil
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import cv2
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, faces, prompt, search

load_dotenv()  # reads TYPESAFE_API_KEY from the .env file of the project, if one exists

MAX_PHOTOS = 5
PROMPT_LIMIT = 500  # shortcut: a guess, pick the default from the Jev prices

# On a server, set SITE_PASSWORD. Without it, any visitor can start searches and use the Jev credits.
PASSWORD = os.environ.get("SITE_PASSWORD")
if os.environ.get("SPACE_ID") and not PASSWORD:  # Hugging Face sets SPACE_ID in each Space
    raise RuntimeError("Set the SITE_PASSWORD secret of the Space. Without it, any visitor can use the tool.")


@asynccontextmanager
async def lifespan(app):
    db.init()
    yield


app = FastAPI(lifespan=lifespan)
db.DATA.mkdir(exist_ok=True)
app.mount("/files", StaticFiles(directory=db.DATA), name="files")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


@app.middleware("http")
async def check_password(request: Request, call_next):
    """Ask for SITE_PASSWORD with HTTP Basic auth, when it is set. The tool ignores the user name."""
    if PASSWORD:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        try:
            given = base64.b64decode(value).decode().partition(":")[2]
        except ValueError:
            given = ""
        if scheme.lower() != "basic" or not secrets.compare_digest(given.encode(), PASSWORD.encode()):
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Scrapeland Yard"'})
    return await call_next(request)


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
        pages = get_pages(con, search_id)
    sliders = []  # (score name, label, floor, cutoff) for each check of the search
    if s["face_check"]:
        sliders.append(("face", "Minimum face score", search.FACE_FLOOR, search.FACE_CUTOFF))
    if s["prompt"]:
        sliders.append(("prompt", "Minimum prompt score", search.PROMPT_FLOOR, search.PROMPT_CUTOFF))
    return templates.TemplateResponse(
        request, "search.html", {"search": s, "matches": matches, "sliders": sliders, "pages": pages}
    )


def get_pages(con, search_id: int, after: int = 0, limit: int = -1) -> list[dict]:
    """Return the crawl tree rows with an id above after, oldest first. Mark the pages that show a match."""
    matched = {
        row[0]
        for row in con.execute(
            "SELECT DISTINCT p.page_url FROM match_pages p JOIN matches m ON m.id = p.match_id"
            " WHERE m.search_id = ?",
            (search_id,),
        )
    }
    rows = con.execute(
        "SELECT id, url, parent, page_url, images, rendered, skipped FROM pages"
        " WHERE search_id = ? AND id > ? ORDER BY id LIMIT ?",
        (search_id, after, limit),
    )
    return [{**row, "matched": row["page_url"] in matched} for row in rows]


@app.get("/searches/{search_id}/status")
def search_status(search_id: int, after: int = 0):
    """Return the counts of the search, and the crawl tree rows with an id above after."""
    with db.db() as con:
        s = get_search(con, search_id)
        count = con.execute("SELECT COUNT(*) FROM matches WHERE search_id = ?", (search_id,)).fetchone()[0]
        pages = get_pages(con, search_id, after, 500)
    return {
        "status": s["status"],
        "pages_crawled": s["pages_crawled"],
        "images_checked": s["images_checked"],
        "prompt_checks": s["prompt_checks"],
        "source": s["source"],
        "matches": count,
        "pages": pages,
    }


@app.get("/searches/{search_id}/download")
def download_matches(search_id: int, face: float = 0, prompt: float = 0):
    """Return a zip of the matched images whose scores are at or above the cutoffs."""
    with db.db() as con:
        get_search(con, search_id)
        paths = con.execute(
            "SELECT path FROM matches WHERE search_id = ?"
            " AND (face_score IS NULL OR face_score >= ?) AND (prompt_score IS NULL OR prompt_score >= ?)",
            (search_id, face, prompt),
        ).fetchall()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:  # the images are JPEGs already, so no compression
        for (path,) in paths:
            zf.write(db.DATA / path, Path(path).name)
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="search-{search_id}-matches.zip"'},
    )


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
def start_search(search_id: int, consent: bool = Form(False)):
    with db.db() as con:
        s = get_search(con, search_id)
        refs, problems = check_photos(s, get_photos(con, search_id))
    if problems:
        return redirect(f"/searches/{search_id}")
    if s["face_check"] and not consent:
        return redirect(f"/searches/{search_id}?error=Confirm that the person agreed to the search.")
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
