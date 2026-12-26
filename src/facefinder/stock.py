"""Keep what the others of the house processed, also of photos that are not here yet.

Then, when those photos come, in a disk for example, there is nothing to process and nobody has to
be connected. It is in a file of its own, next to the database: about 5 KB for each photo, whose
picture is not in it. Nothing comes from the folders that a computer does not share.
"""

import json
import shutil
import sqlite3
import zlib
from collections.abc import Callable, Iterable
from pathlib import Path

from . import db

NAME = "house.db"
AT_ONCE = 100  # photos in each request
ROOM = 3_000_000_000  # bytes that are left free in the disk
SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (id INTEGER PRIMARY KEY, hash BLOB UNIQUE, told BLOB);
CREATE TABLE IF NOT EXISTS files (
    photo_id INTEGER REFERENCES photos(id), path TEXT, size INTEGER, UNIQUE (photo_id, path)
);
"""


def list_shared(con: sqlite3.Connection, private: set[str]) -> list[str]:
    """Return the photos processed here that the others may keep, by their contents."""
    rows = con.execute(
        "SELECT DISTINCT p.hash FROM photos p JOIN files f ON f.photo_id = p.id"
        " JOIN folders d ON d.id = f.folder_id AND d.active"
        " WHERE p.hash NOTNULL AND f.state = ?",
        (db.DONE,),
    )
    return [one for (digest,) in rows if (one := digest.hex()) not in private]


def list_files(con: sqlite3.Connection, digest: str) -> tuple[int, list[list]] | None:
    """Return a photo processed here and how its files are called, with their last folder."""
    rows = con.execute(
        "SELECT p.id, f.path, f.size FROM photos p JOIN files f ON f.photo_id = p.id"
        " WHERE p.hash = ? AND f.state = ?",
        (bytes.fromhex(digest), db.DONE),
    ).fetchall()
    if not rows:
        return None
    return rows[0][0], [["/".join(path.split("/")[-3:]), size] for _, path, size in rows[:5]]


class Stock:
    """What the others told of all their photos."""

    def __init__(self, database: Path) -> None:
        self._path = database.with_name(NAME)

    def open(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._path, timeout=30)
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
        con.executescript(SCHEMA)
        return con

    @property
    def exists(self) -> bool:
        return self._path.exists()

    def fill(
        self,
        here: Iterable[str],
        theirs: Iterable[str],
        ask: Callable[[list[str]], list[dict | None]],
        goes_on: Callable[[], bool],
    ) -> int:
        """Bring what is missing. 'here' are those processed in this computer. Return how many."""
        con = self.open()
        try:
            kept = {digest.hex() for (digest,) in con.execute("SELECT hash FROM photos")}
            missing = [one for one in theirs if one not in kept.union(here)]
            brought = 0
            for first in range(0, len(missing), AT_ONCE):
                if not goes_on() or shutil.disk_usage(self._path.parent).free < ROOM:
                    break
                with con:
                    for told in ask(missing[first : first + AT_ONCE]):
                        brought += bool(told) and self._keep(con, told)
            return brought
        finally:
            con.close()

    @staticmethod
    def _keep(con: sqlite3.Connection, told: dict) -> bool:
        files = [(str(path)[:500], int(size)) for path, size in told.pop("files")]
        row = con.execute(
            "INSERT OR IGNORE INTO photos(hash, told) VALUES (?, ?)",
            (bytes.fromhex(told["hash"]), zlib.compress(json.dumps(told).encode(), 1)),
        )
        if not row.rowcount:
            return False
        con.executemany(
            "INSERT OR IGNORE INTO files VALUES (?, ?, ?)",
            [(row.lastrowid, path, size) for path, size in files],
        )
        return True

    def list_files(self) -> list[tuple[int, str, int, int, bytes]]:
        """Return the files that are known, as share.Known wants them."""
        con = self.open()
        try:
            return con.execute(
                "SELECT f.rowid, f.path, f.size, p.id, p.hash FROM files f"
                " JOIN photos p ON p.id = f.photo_id"
            ).fetchall()
        finally:
            con.close()

    def read(self, photos: list[int | bytes | None]) -> list[dict | None]:
        """Return what is known of some photos, by their id or by their contents."""
        con = self.open()
        try:
            found = []
            for one in photos:
                key = "hash" if isinstance(one, bytes) else "id"
                row = con.execute(f"SELECT told FROM photos WHERE {key} = ?", (one,)).fetchone()
                found.append(json.loads(zlib.decompress(row[0])) if row else None)
            return found
        finally:
            con.close()
