"""Check the reference photos and run one search in a background thread."""

import json
import mimetypes
import queue
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import numpy as np

from . import db, faces
from .crawl import MIN_SIDE, crawl

REFERENCE_AGREEMENT = 0.35  # reference faces of one person score above this against each other
MATCH_FLOOR = 0.25  # the lowest score that the tool keeps; the UI slider hides weaker matches
DEFAULT_CUTOFF = 0.40
WORKERS = 6  # requests in parallel to one site
BACKLOG = 32  # downloaded images that wait for face matching, at most

_running: dict[int, threading.Event] = {}
_lock = threading.Lock()


def check_references(photos) -> tuple[np.ndarray | None, list[str]]:
    """Return the subject's reference embeddings, or a list of problems to fix."""
    if not photos:
        return None, ["Add at least one reference photo."]
    problems, embeddings = [], []
    for n, photo in enumerate(photos, 1):
        found = json.loads(photo["faces"]) if photo["faces"] else None
        if found is None:
            problems.append(f"Photo {n} is not a readable image. Use a JPEG or PNG file.")
        elif not found:
            problems.append(f"Photo {n} has no face. Remove it.")
        elif photo["chosen"] is None:
            problems.append(f"Photo {n} has {len(found)} faces. Select the face of the subject.")
        else:
            embeddings.append(found[photo["chosen"]]["embedding"])
    if problems:
        return None, problems

    refs = np.array(embeddings)
    sims = refs @ refs.T
    active, flagged = list(range(len(refs))), []
    # Remove the photo that agrees least with the others until all pairs agree.
    while len(active) > 1 and sims[np.ix_(active, active)].min() < REFERENCE_AGREEMENT:
        if len(active) == 2:
            flagged += active
            break
        worst = active[int(np.argmin(sims[np.ix_(active, active)].sum(axis=1)))]
        flagged.append(worst)
        active.remove(worst)
    for i in sorted(flagged):
        problems.append(f"Photo {i + 1} does not look like the other photos. Remove or replace it.")
    return (None if problems else refs), problems


def start(search_id: int, refs: np.ndarray) -> str | None:
    """Start the search. Return an error message when another search is running."""
    with _lock:
        if _running:
            return "Another search is running. Wait for it to finish, or cancel it."
        stop = _running[search_id] = threading.Event()
    with db.db() as con:
        con.execute("UPDATE searches SET status = 'running' WHERE id = ?", (search_id,))
    threading.Thread(target=_run, args=(search_id, refs, stop), daemon=True).start()
    return None


def cancel(search_id: int):
    if stop := _running.get(search_id):
        stop.set()


def _run(search_id: int, refs: np.ndarray, stop: threading.Event):
    # This thread crawls and downloads in parallel. One matcher thread checks the downloaded images.
    lock = threading.Lock()
    pages_of: dict[str, list[str]] = {}  # image URL -> pages that show it, until the check ends
    match_of: dict[str, int | None] = {}  # image URL -> match id, after the check
    backlog = threading.Semaphore(BACKLOG)
    ready: queue.Queue = queue.Queue()
    errors: list[str] = []

    def matcher():
        while (item := ready.get()) is not None:
            url, future = item
            match_id = None
            try:
                if not stop.is_set() and not future.cancelled() and future.exception() is None:
                    match_id = _check_image(search_id, url, *future.result(), refs)
            except Exception as e:
                errors.append(str(e))
                stop.set()
            finally:
                backlog.release()
            with lock:
                match_of[url] = match_id
                pages = pages_of.pop(url)
            if match_id is not None:
                _add_pages(match_id, pages)

    matcher_thread = threading.Thread(target=matcher, daemon=True)
    matcher_thread.start()
    try:
        with db.db() as con:
            search = con.execute("SELECT * FROM searches WHERE id = ?", (search_id,)).fetchone()
        with (
            httpx.Client(
                follow_redirects=True,
                timeout=15,
                headers={"User-Agent": "siteFaceFinder/0.1"},
                limits=httpx.Limits(max_connections=WORKERS),
            ) as client,
            ThreadPoolExecutor(WORKERS) as pool,
        ):
            pages = crawl(client, pool, search["start_url"], search["depth"], search["page_limit"], stop)
            for page_url, image_urls in pages:
                for url in image_urls:
                    with lock:
                        if url in pages_of:
                            pages_of[url].append(page_url)
                            continue
                        new = url not in match_of
                        if new:
                            pages_of[url] = [page_url]
                    if new:
                        backlog.acquire()
                        future = pool.submit(_download, client, url)
                        future.add_done_callback(lambda f, url=url: ready.put((url, f)))
                    elif match_of[url] is not None:
                        _add_pages(match_of[url], [page_url])
                with db.db() as con:
                    con.execute(
                        "UPDATE searches SET pages_crawled = pages_crawled + 1 WHERE id = ?",
                        (search_id,),
                    )
                if stop.is_set():
                    pool.shutdown(cancel_futures=True)
                    break
        status, error = ("cancelled" if stop.is_set() else "done"), None
    except Exception as e:
        status, error = "failed", str(e)
    # All downloads are complete or cancelled here, so the matcher has every image.
    ready.put(None)
    matcher_thread.join()
    if errors:
        status, error = "failed", errors[0]
    try:
        with db.db() as con:
            con.execute("UPDATE searches SET status = ?, error = ? WHERE id = ?", (status, error, search_id))
    finally:
        with _lock:
            _running.pop(search_id, None)


def _download(client: httpx.Client, url: str) -> tuple[bytes, str]:
    resp = client.get(url)
    resp.raise_for_status()
    return resp.content, resp.headers.get("content-type", "")


def _add_pages(match_id: int, pages: list[str]):
    with db.db() as con:
        con.executemany(
            "INSERT OR IGNORE INTO match_pages VALUES (?, ?)", [(match_id, page) for page in pages]
        )


def _check_image(search_id: int, url: str, data: bytes, content_type: str, refs: np.ndarray) -> int | None:
    """Return the match id when the image shows the subject, else None."""
    with db.db() as con:
        con.execute("UPDATE searches SET images_checked = images_checked + 1 WHERE id = ?", (search_id,))
    img = faces.decode(data)
    if img is None or min(img.shape[:2]) < MIN_SIDE:
        return None
    found = faces.detect(img)
    if not found:
        return None
    # The face data of people who do not match stays in memory only.
    score = float((np.stack([emb for _, emb in found]) @ refs.T).max())
    if score < MATCH_FLOOR:
        return None

    ext = mimetypes.guess_extension(content_type.split(";")[0]) or ".jpg"
    with db.db() as con:
        match_id = con.execute(
            "INSERT INTO matches (search_id, image_url, score) VALUES (?, ?, ?)",
            (search_id, url, score),
        ).lastrowid
        path = f"searches/{search_id}/matches/{match_id}{ext}"
        con.execute("UPDATE matches SET path = ? WHERE id = ?", (path, match_id))
    (db.DATA / path).parent.mkdir(parents=True, exist_ok=True)
    (db.DATA / path).write_bytes(data)
    return match_id
