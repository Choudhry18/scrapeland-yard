"""Self-check for the prompt check. Run it with `uv run python -m tests.check_prompt`."""

import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import httpx
import numpy as np

from scrapeland_yard import db, prompt, search
from scrapeland_yard.crawl import crawl


def image(h, w):
    return np.zeros((h, w, 3), np.uint8)


# The prompt check shrinks large images, and skips images that are too small for Jev.
assert prompt.prepare(image(279, 1000)) is None
assert cv2.imdecode(np.frombuffer(prompt.prepare(image(3000, 2000)), np.uint8), 1).shape[:2] == (1568, 1045)
assert prompt.prepare(image(400, 4000)) is None  # the short side is below 280 after the shrink

# A start page that cannot be read fails the search, instead of ending it with no pages.
blocked = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(403)))
try:
    list(crawl(blocked, ThreadPoolExecutor(1), "https://a.example/", 0, 1, threading.Event()))
    raise AssertionError("the crawl did not fail")
except RuntimeError as e:
    assert str(e) == "The start page could not be read: HTTP 403."

# The migration keeps the searches, matches and match pages of an old database.
db.DATA = Path(tempfile.mkdtemp())
db.DB_PATH = db.DATA / "old.db"
old = sqlite3.connect(db.DB_PATH)
old.executescript("""
    CREATE TABLE searches (id INTEGER PRIMARY KEY, start_url TEXT NOT NULL, depth INTEGER NOT NULL,
        page_limit INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'setup',
        pages_crawled INTEGER NOT NULL DEFAULT 0, images_checked INTEGER NOT NULL DEFAULT 0,
        error TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE matches (id INTEGER PRIMARY KEY,
        search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
        image_url TEXT NOT NULL, path TEXT, score REAL NOT NULL);
    CREATE TABLE match_pages (match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
        page_url TEXT NOT NULL, PRIMARY KEY (match_id, page_url));
    INSERT INTO searches (start_url, depth, page_limit, status) VALUES ('https://a.example', 1, 10, 'done');
    INSERT INTO matches (search_id, image_url, score) VALUES (1, 'https://a.example/1.jpg', 0.6);
    INSERT INTO match_pages VALUES (1, 'https://a.example/');
""")
old.commit()
old.close()
db.init()
db.init()  # a second start must not change the database
with db.db() as con:
    assert con.execute("SELECT face_score, prompt_score FROM matches").fetchone()[:] == (0.6, None)
    assert con.execute("SELECT COUNT(*) FROM match_pages").fetchone()[0] == 1
    assert con.execute("SELECT face_check FROM searches").fetchone()[0] == 1
    # The foreign keys still point to the matches table: a delete removes the match pages.
    con.execute("DELETE FROM searches")
    assert con.execute("SELECT COUNT(*) FROM match_pages").fetchone()[0] == 0

# A prompt-only search keeps an image above the floor, and stops at the prompt check limit.
with db.db() as con:
    con.execute(
        "INSERT INTO searches (id, start_url, depth, page_limit, face_check, prompt, prompt_limit)"
        " VALUES (2, 'https://b.example', 0, 1, 0, 'a black square', 1)"
    )
prompt.score = lambda jpeg, text: 0.9
data = cv2.imencode(".png", image(300, 300))[1].tobytes()
assert search._check_image(2, "https://b.example/1.png", data, "image/png", None, "a black square")
try:
    search._check_image(2, "https://b.example/2.png", data, "image/png", None, "a black square")
    raise AssertionError("The prompt check limit did not stop the search.")
except search.PromptLimitReached:
    pass
with db.db() as con:
    assert con.execute("SELECT face_score, prompt_score FROM matches").fetchone()[:] == (None, 0.9)

print("All checks passed.")
