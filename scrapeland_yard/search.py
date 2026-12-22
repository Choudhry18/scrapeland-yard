"""Check the reference photos and run one search in a background thread."""

import json
import mimetypes
import queue
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import numpy as np

from . import db, faces, gallery, prompt
from .crawl import MIN_SIDE, USER_AGENT, crawl
from .render import Renderer

REFERENCE_AGREEMENT = 0.35  # reference faces of one person score above this against each other
FACE_FLOOR = 0.25  # the lowest face score that the tool keeps; the UI slider hides weaker matches
FACE_CUTOFF = 0.40
PROMPT_FLOOR = 0.20
PROMPT_CUTOFF = 0.50
WORKERS = 6  # requests in parallel to one site
MATCHERS = 6  # images checked in parallel, so that the Jev calls overlap; the face model takes one at a time
BACKLOG = 32  # downloaded images that wait for the checks, at most

_running: dict[int, threading.Event] = {}
_lock = threading.Lock()


class PromptLimitReached(Exception):
    pass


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


def start(search_id: int, refs: np.ndarray | None) -> str | None:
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


def _run(search_id: int, refs: np.ndarray | None, stop: threading.Event):
    # This thread crawls and downloads in parallel. The matcher threads check the downloaded images.
    lock = threading.Lock()
    pages_of: dict[str, list[str]] = {}  # image URL -> pages that show it, until the check ends
    match_of: dict[str, int | None] = {}  # image URL -> match id, after the check
    backlog = threading.Semaphore(BACKLOG)
    ready: queue.Queue = queue.Queue()
    errors: list[str] = []
    limit_reached = threading.Event()

    def matcher():
        while (item := ready.get()) is not None:
            url, future = item
            match_id = None
            try:
                if not stop.is_set() and not future.cancelled() and future.exception() is None:
                    match_id = _check_image(search_id, url, *future.result(), refs, search["prompt"])
            except PromptLimitReached:
                limit_reached.set()
                stop.set()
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

    matchers = [threading.Thread(target=matcher, daemon=True) for _ in range(MATCHERS)]
    for thread in matchers:
        thread.start()
    try:
        with db.db() as con:
            search = con.execute("SELECT * FROM searches WHERE id = ?", (search_id,)).fetchone()
        with (
            httpx.Client(
                follow_redirects=True,
                timeout=15,
                headers={"User-Agent": USER_AGENT},
                limits=httpx.Limits(max_connections=WORKERS),
            ) as client,
            ThreadPoolExecutor(WORKERS) as pool,
        ):
            for page_url, image_urls in _pages(client, pool, search, stop):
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
    # All downloads are complete or cancelled here, so the matchers have every image.
    for thread in matchers:
        ready.put(None)
    for thread in matchers:
        thread.join()
    note = None
    if errors:
        status, error = "failed", errors[0]
    elif limit_reached.is_set() and error is None:
        status, note = "done", "Stopped at the prompt check limit."
    try:
        with db.db() as con:
            con.execute(
                "UPDATE searches SET status = ?, error = ?, note = ? WHERE id = ?",
                (status, error, note, search_id),
            )
    finally:
        with _lock:
            _running.pop(search_id, None)


def _pages(client: httpx.Client, pool, search, stop: threading.Event):
    """Yield (page_url, image_urls). Use gallery-dl when it knows the site and finds images, else crawl."""
    url = search["start_url"]
    note = None
    if gallery.supports(url):
        found, errors = False, []
        for page in gallery.images(url, search["page_limit"], stop, errors):
            if not found:
                found = True
                _set_source(search["id"], "gallery-dl")
            # gallery-dl does not follow links, so its pages have no parent.
            _record_page(search["id"], page[0], None, page[0], len(page[1]), False, None)
            yield page
        if found or stop.is_set():
            return
        note = f"crawler; gallery-dl found no images ({errors[-1] if errors else 'no error message'})"
    source = note or "crawler"
    _set_source(search["id"], source)
    renderer = Renderer(USER_AGENT)
    try:
        yield from crawl(
            client, pool, url, search["depth"], search["page_limit"], stop, renderer.html,
            lambda *page: _record_page(search["id"], *page),
        )
    finally:
        renderer.close()
        if renderer.error:
            _set_source(search["id"], f"{source}; no browser for pages that need JavaScript ({renderer.error})")
        elif renderer.pages:
            pages = f"{renderer.pages} page" + ("s" if renderer.pages > 1 else "")
            _set_source(search["id"], f"{source}; {pages} rendered in a browser")


def _record_page(search_id: int, url, parent, page_url, images, rendered, skipped):
    with db.db() as con:
        con.execute(
            "INSERT INTO pages (search_id, url, parent, page_url, images, rendered, skipped)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (search_id, url, parent, page_url, images, rendered, skipped),
        )


def _set_source(search_id: int, source: str):
    with db.db() as con:
        con.execute("UPDATE searches SET source = ? WHERE id = ?", (source, search_id))


def _download(client: httpx.Client, url: str) -> tuple[bytes, str]:
    resp = client.get(url)
    resp.raise_for_status()
    return resp.content, resp.headers.get("content-type", "")


def _add_pages(match_id: int, pages: list[str]):
    with db.db() as con:
        con.executemany(
            "INSERT OR IGNORE INTO match_pages VALUES (?, ?)", [(match_id, page) for page in pages]
        )


def _check_image(
    search_id: int, url: str, data: bytes, content_type: str, refs: np.ndarray | None, text: str | None
) -> int | None:
    """Return the match id when the image passes every check of the search, else None."""
    with db.db() as con:
        con.execute("UPDATE searches SET images_checked = images_checked + 1 WHERE id = ?", (search_id,))
    img = faces.decode(data)
    if img is None or min(img.shape[:2]) < MIN_SIDE:
        return None
    face_score = prompt_score = None
    if refs is not None:
        found = faces.detect(img)
        if not found:
            return None
        # The face data of people who do not match stays in memory only.
        face_score = float((np.stack([emb for _, emb in found]) @ refs.T).max())
        if face_score < FACE_FLOOR:
            return None
    if text:
        jpeg = prompt.prepare(img)
        if jpeg is None:
            return None
        with db.db() as con:
            reserved = con.execute(
                "UPDATE searches SET prompt_checks = prompt_checks + 1"
                " WHERE id = ? AND prompt_checks < prompt_limit",
                (search_id,),
            ).rowcount
        if not reserved:
            raise PromptLimitReached
        prompt_score = prompt.score(jpeg, text)
        if prompt_score < PROMPT_FLOOR:
            return None

    ext = mimetypes.guess_extension(content_type.split(";")[0]) or ".jpg"
    with db.db() as con:
        match_id = con.execute(
            "INSERT INTO matches (search_id, image_url, face_score, prompt_score) VALUES (?, ?, ?, ?)",
            (search_id, url, face_score, prompt_score),
        ).lastrowid
        path = f"searches/{search_id}/matches/{match_id}{ext}"
        con.execute("UPDATE matches SET path = ? WHERE id = ?", (path, match_id))
    (db.DATA / path).parent.mkdir(parents=True, exist_ok=True)
    (db.DATA / path).write_bytes(data)
    return match_id
