"""Read the Photos database of the phone, for favorites, albums, hidden photos and screenshots.

The tool copies Photos.sqlite over AFC to a temporary folder, reads it, and deletes the copy.
It never writes to the phone through AFC, because that corrupts the Photos library of the phone.
"""

import sqlite3
import subprocess
import tempfile
from pathlib import Path

DB = "/PhotoData/Photos.sqlite"  # AFC paths start at /private/var/mobile/Media
MAX_OFFSET = 26 * 3600  # the largest time zone difference
APPLE_EPOCH = 978307200  # Core Data dates count seconds from 2001-01-01
USER_ALBUM = 2  # ZGENERICALBUM.ZKIND of an album that the user made
SCREENSHOT_SUBTYPE = 10


class Library:
    def __init__(self, assets: list[dict]):
        self.count = len(assets)
        self.by_name: dict[str, list[dict]] = {}
        for a in assets:
            for name in {a["name"].upper(), a["original_name"].upper()} - {""}:
                self.by_name.setdefault(name, []).append(a)

    def find(self, photo: dict) -> dict | None:
        """Return the facts for a photo from the phone catalog, or None when no asset has the same name and date.

        On a real phone, the USB date can differ from the database date by a whole number of hours
        (the time zone), and file names can repeat. A match by date alone is not safe.
        shortcut: photos with app-made names (about 40% on the test phone) get no facts; match on more fields if that matters
        """
        if photo["taken"] is None:
            return None
        best = None
        for a in self.by_name.get(photo["original"].upper(), []):
            delta = abs(photo["taken"] - a["taken"]) if a["taken"] is not None else None
            if delta is None or delta > MAX_OFFSET or min(delta % 3600, 3600 - delta % 3600) > 1:
                continue
            if best is None or delta < best[0]:
                best = (delta, a)
        return best and best[1]


def read(path: Path) -> Library:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        # The name of the table that joins albums and assets changes between iOS versions.
        join = next(
            (name, a, b)
            for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'Z\\_%ASSETS' ESCAPE '\\'")
            for cols in [[c[1] for c in con.execute(f'PRAGMA table_info("{name}")')]]
            for a in cols if a.endswith("ALBUMS") and a[2:-6].isdigit()
            for b in cols if b.endswith("ASSETS") and b[2:-6].isdigit()
        )
        table, album_col, asset_col = join
        albums: dict[int, list[str]] = {}
        for row in con.execute(
            f'SELECT j."{asset_col}" AS asset, g.ZTITLE AS title FROM "{table}" j'
            f' JOIN ZGENERICALBUM g ON g.Z_PK = j."{album_col}"'
            " WHERE g.ZKIND = ? AND g.ZTRASHEDSTATE = 0 AND g.ZTITLE IS NOT NULL",
            (USER_ALBUM,),
        ):
            albums.setdefault(row["asset"], []).append(row["title"])
        assets = [
            {
                "name": row["ZFILENAME"] or "",
                "original_name": row["ZORIGINALFILENAME"] or "",
                "taken": row["ZDATECREATED"] + APPLE_EPOCH if row["ZDATECREATED"] is not None else None,
                "favorite": bool(row["ZFAVORITE"]),
                "hidden": bool(row["ZHIDDEN"]),
                "screenshot": bool(row["ZISDETECTEDSCREENSHOT"]) or row["ZKINDSUBTYPE"] == SCREENSHOT_SUBTYPE,
                "albums": sorted(albums.get(row["Z_PK"], [])),
            }
            for row in con.execute(
                "SELECT a.Z_PK, a.ZFILENAME, x.ZORIGINALFILENAME, a.ZDATECREATED, a.ZFAVORITE, a.ZHIDDEN,"
                " a.ZISDETECTEDSCREENSHOT, a.ZKINDSUBTYPE FROM ZASSET a"
                " LEFT JOIN ZADDITIONALASSETATTRIBUTES x ON x.ZASSET = a.Z_PK WHERE a.ZTRASHEDSTATE = 0"
            )
        ]
    finally:
        con.close()
    return Library(assets)


def load() -> tuple[Library | None, str | None]:
    """Copy the Photos database from the phone and read it. Return the library, or None and the reason."""
    with tempfile.TemporaryDirectory() as tmp:
        for suffix in ("", "-wal", "-shm"):  # the database is live, so its write-ahead log has recent changes
            dest = Path(tmp) / f"Photos.sqlite{suffix}"
            try:
                subprocess.run(["afcclient", "get", DB + suffix, str(dest)], capture_output=True, timeout=600)
            except (OSError, subprocess.TimeoutExpired) as e:
                return None, f"afcclient did not run: {e}"
        main = Path(tmp) / "Photos.sqlite"
        if not main.exists() or main.stat().st_size == 0:
            return None, "the phone did not send its Photos database"
        try:
            return read(main), None
        except (sqlite3.Error, StopIteration, KeyError, IndexError) as e:
            return None, f"the Photos database has an unknown format ({e or type(e).__name__})"
