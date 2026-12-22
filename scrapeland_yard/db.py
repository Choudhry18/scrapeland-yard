"""SQLite storage for searches, reference photos and matches."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

# SCRAPELAND_DATA_DIR moves the data folder, for example to a persistent disk on a server.
DATA = Path(os.environ.get("SCRAPELAND_DATA_DIR") or Path(__file__).resolve().parent.parent / "data")
DB_PATH = DATA / "scrapeland_yard.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY,
    start_url TEXT NOT NULL,
    depth INTEGER NOT NULL,
    page_limit INTEGER NOT NULL,
    face_check INTEGER NOT NULL DEFAULT 1,
    prompt TEXT,  -- NULL when the search has no prompt check
    prompt_limit INTEGER,
    prompt_checks INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    status TEXT NOT NULL DEFAULT 'setup',  -- setup, running, done, cancelled, failed
    pages_crawled INTEGER NOT NULL DEFAULT 0,
    images_checked INTEGER NOT NULL DEFAULT 0,
    source TEXT,  -- "gallery-dl" or "crawler", with a note when gallery-dl found nothing
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    faces TEXT,  -- JSON list of {bbox, embedding}; NULL when the file is not a readable image
    chosen INTEGER  -- index into faces of the subject's face
);
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY,
    search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    image_url TEXT NOT NULL,
    path TEXT,
    face_score REAL,  -- NULL when the search has no face check
    prompt_score REAL  -- NULL when the search has no prompt check
);
CREATE TABLE IF NOT EXISTS match_pages (
    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    page_url TEXT NOT NULL,
    PRIMARY KEY (match_id, page_url)
);
CREATE TABLE IF NOT EXISTS pages (  -- the crawl tree: each page that the search requested
    id INTEGER PRIMARY KEY,
    search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    url TEXT NOT NULL,  -- the requested URL
    parent TEXT,  -- the requested URL of the page with the link; NULL for the start page
    page_url TEXT,  -- the URL after redirects; NULL when the crawler skipped the page
    images INTEGER,
    rendered INTEGER NOT NULL DEFAULT 0,  -- 1 when the browser rendered the page
    skipped TEXT  -- the reason when the crawler could not read the page
);
CREATE INDEX IF NOT EXISTS pages_of_search ON pages (search_id, id);
"""


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def init():
    DATA.mkdir(exist_ok=True)
    old = DATA / "sitefacefinder.db"  # the file name before the rename to Scrapeland Yard
    if old.exists() and not DB_PATH.exists():
        old.rename(DB_PATH)
    with db() as con:
        con.executescript(SCHEMA)
        migrate(con)
        # A search that was running when the server stopped cannot continue.
        con.execute(
            "UPDATE searches SET status = 'failed', error = 'The server stopped during the search.'"
            " WHERE status = 'running'"
        )


def migrate(con):
    """Bring a database from before the prompt check up to the current schema."""
    columns = {row["name"] for row in con.execute("PRAGMA table_info(searches)")}
    for column in ("face_check INTEGER NOT NULL DEFAULT 1", "prompt TEXT", "prompt_limit INTEGER",
                   "prompt_checks INTEGER NOT NULL DEFAULT 0", "note TEXT", "source TEXT"):
        if column.split()[0] not in columns:
            con.execute(f"ALTER TABLE searches ADD COLUMN {column}")
    if "score" in {row["name"] for row in con.execute("PRAGMA table_info(matches)")}:
        # SQLite cannot drop NOT NULL, so copy the table. Foreign keys stay off,
        # because DROP TABLE would otherwise delete the match pages.
        con.commit()
        con.execute("PRAGMA foreign_keys = OFF")
        con.executescript("""
            BEGIN;
            CREATE TABLE new_matches (
                id INTEGER PRIMARY KEY,
                search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
                image_url TEXT NOT NULL,
                path TEXT,
                face_score REAL,
                prompt_score REAL
            );
            INSERT INTO new_matches (id, search_id, image_url, path, face_score)
                SELECT id, search_id, image_url, path, score FROM matches;
            DROP TABLE matches;
            ALTER TABLE new_matches RENAME TO matches;
            COMMIT;
        """)
        con.execute("PRAGMA foreign_keys = ON")
