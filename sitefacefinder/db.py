"""SQLite storage for searches, reference photos, matches, and the photos on each phone."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DATA / "sitefacefinder.db"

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
CREATE TABLE IF NOT EXISTS phones (
    serial TEXT PRIMARY KEY,
    name TEXT,
    recently_deleted INTEGER  -- NULL until the test delete; 1 when deleted photos go to Recently Deleted
);
CREATE TABLE IF NOT EXISTS phone_photos (
    id INTEGER PRIMARY KEY,
    phone TEXT NOT NULL REFERENCES phones(serial) ON DELETE CASCADE,
    key TEXT NOT NULL,  -- the key of the still file
    name TEXT NOT NULL,
    files TEXT NOT NULL,  -- JSON list of the keys of all the files of the photo
    taken REAL,  -- seconds since 1970
    screenshot INTEGER NOT NULL,
    burst TEXT,
    burst_picked INTEGER NOT NULL DEFAULT 0,
    faces INTEGER,  -- NULL until a scan gets the preview
    hash TEXT,  -- perceptual hash of the preview, hex
    sharpness REAL,
    favorite INTEGER,  -- NULL when the tool cannot read the Photos database of the phone
    albums TEXT,  -- JSON list of album titles; NULL when the tool cannot read the Photos database
    UNIQUE (phone, key)
);
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    prompt TEXT,  -- NULL for a built-in tag that does not use Jev
    enabled INTEGER NOT NULL DEFAULT 1,
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tag_scores (
    photo_id INTEGER NOT NULL REFERENCES phone_photos(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    score REAL NOT NULL,
    PRIMARY KEY (photo_id, tag_id)
);
CREATE TABLE IF NOT EXISTS layers (
    id INTEGER PRIMARY KEY,
    phone TEXT NOT NULL REFERENCES phones(serial) ON DELETE CASCADE,
    filters TEXT NOT NULL,  -- JSON, the same keys as the filter fields
    conditions TEXT NOT NULL  -- JSON list of {"tag": id, "keep": "has" or "has_not", "cutoff": score}
);
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY,
    phone TEXT NOT NULL REFERENCES phones(serial) ON DELETE CASCADE,
    filters TEXT NOT NULL,  -- JSON, the layer and its filters
    jev_limit INTEGER NOT NULL,
    jev_calls INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    photos_checked INTEGER NOT NULL DEFAULT 0,
    photos_total INTEGER,
    status TEXT NOT NULL DEFAULT 'running',  -- running, done, cancelled, failed
    note TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

BUILT_IN_TAGS = [
    ("screenshot", None),
    ("near-duplicate", None),
    ("unpicked burst", None),
    ("blurry", "a blurry or out-of-focus photo"),
    ("accidental shot", "an accidental photo, such as the inside of a pocket, the floor, a finger over the lens, or an almost black frame"),
    ("document or receipt", "a document, a receipt, or a page of text"),
    ("meme", "a meme, or an image saved from social media or a chat, not a photo from the camera"),
]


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
    with db() as con:
        con.executescript(SCHEMA)
        migrate(con)
        if con.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 0:
            con.executemany("INSERT INTO tags (name, prompt) VALUES (?, ?)", BUILT_IN_TAGS)
        # A search that was running when the server stopped cannot continue.
        con.execute(
            "UPDATE searches SET status = 'failed', error = 'The server stopped during the search.'"
            " WHERE status = 'running'"
        )
        con.execute(
            "UPDATE scans SET status = 'failed', error = 'The server stopped during the scan.'"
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
