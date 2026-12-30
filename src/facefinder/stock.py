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
CREATE TABLE IF NOT EXISTS held (
    computer TEXT, hash BLOB, folder INTEGER, PRIMARY KEY (computer, hash)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS read (path TEXT PRIMARY KEY, size INTEGER, hash TEXT, picture TEXT)
    WITHOUT ROWID;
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


def find_folders(con: sqlite3.Connection, digests: list[str], shared: list[int]) -> list[int]:
    """Return in which folder each photo is, of those that are shared."""
    rows = con.execute(
        "SELECT p.hash, MIN(f.folder_id) FROM photos p JOIN files f ON f.photo_id = p.id"
        " WHERE f.state = ? AND f.folder_id IN (SELECT value FROM json_each(?)) GROUP BY p.id",
        (db.DONE, json.dumps(shared)),
    )
    where = {digest.hex(): folder for digest, folder in rows if digest}
    return [where.get(digest, 0) for digest in digests]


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
        self.held_at = 0  # it grows each time that what the others have changes

    def open(self) -> sqlite3.Connection:
        con = db.join(self._path)
        db.use_wal(con)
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
        going: Callable[[int, int], None] = lambda done, total: None,
    ) -> int:
        """Bring what is missing. 'here' are those processed in this computer. Return how many."""
        con = self.open()
        try:
            known = {digest.hex() for (digest,) in con.execute("SELECT hash FROM photos")}
            known.update(here)
            missing = [one for one in theirs if one not in known]
            brought = 0
            for first in range(0, len(missing), AT_ONCE):
                if not goes_on() or shutil.disk_usage(self._path.parent).free < ROOM:
                    break
                answer = ask(missing[first : first + AT_ONCE])
                with con:
                    for told in answer:
                        brought += bool(told) and self._keep(con, told)
                going(min(first + AT_ONCE, len(missing)), len(missing))
            return brought
        finally:
            con.close()

    def note_held(self, computer: str, theirs: dict[bytes, int]) -> None:
        """Remember which photos a computer has now, and in which of its folders."""
        before = self.held_by(computer)
        self.held_at += before != theirs
        con = self.open()
        try:
            with con:
                con.executemany(
                    "INSERT OR REPLACE INTO held VALUES (?, ?, ?)",
                    [(computer, *one) for one in theirs.items() - before.items()],
                )
                con.executemany(
                    "DELETE FROM held WHERE computer = ? AND hash = ?",
                    [(computer, one) for one in before.keys() - theirs.keys()],
                )
        finally:
            con.close()

    def held_by(self, computer: str) -> dict[bytes, int]:
        """Return the photos that a computer said that it has, with the folder of each one."""
        con = self.open()
        try:
            rows = con.execute("SELECT hash, folder FROM held WHERE computer = ?", (computer,))
            return dict(rows.fetchall())
        finally:
            con.close()

    def count_held(self, computer: str) -> int:
        """Return how many photos a computer said that it has."""
        if not self.exists:
            return 0
        con = self.open()
        try:
            many = "SELECT COUNT(*) FROM held WHERE computer = ?"
            return con.execute(many, (computer,)).fetchone()[0]
        finally:
            con.close()

    def list_held(self, computers: set[str]) -> list[tuple[bytes, str, int]]:
        """Return each photo with each one of some computers that has it, and in which folder."""
        con = self.open()
        try:
            rows = con.execute("SELECT hash, computer, folder FROM held").fetchall()
            return [row for row in rows if row[1] in computers]
        finally:
            con.close()

    def find_held(self, digest: bytes) -> list[tuple[str, int]]:
        """Return the computers that have a photo, and in which of their folders."""
        if not self.exists:
            return []
        con = self.open()
        try:
            rows = con.execute("SELECT computer, folder FROM held WHERE hash = ?", (digest,))
            return rows.fetchall()
        finally:
            con.close()

    def files_of(self, hashes: list[bytes]) -> dict[bytes, tuple[str, int]]:
        """Return how some photos are called, and their size."""
        con = self.open()
        try:
            rows = con.execute(
                "SELECT p.hash, f.path, f.size FROM photos p JOIN files f ON f.photo_id = p.id"
                f" WHERE p.hash IN ({','.join('?' * len(hashes))}) ORDER BY f.rowid DESC", hashes,
            )  # fmt: skip
            return {digest: (path, size) for digest, path, size in rows}
        finally:
            con.close()

    def find_read(self, path: Path) -> tuple[int, str, str] | None:
        """Return the size of one of our files and its contents, if it was ever read for this."""
        con = self.open()
        try:
            found = "SELECT size, hash, picture FROM read WHERE path = ?"
            return con.execute(found, (str(path),)).fetchone()
        finally:
            con.close()

    def note_read(self, path: Path, size: int, digest: str, picture: str) -> None:
        """Remember it also when the program is closed, as to read a whole disk takes long."""
        con = self.open()
        try:
            with con:
                con.execute(
                    "INSERT OR REPLACE INTO read VALUES (?, ?, ?, ?)",
                    (str(path), size, digest, picture),
                )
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

    def list_known(self) -> set[str]:
        """Return the photos of which something is known, by their contents."""
        con = self.open()
        try:
            return {digest.hex() for (digest,) in con.execute("SELECT hash FROM photos")}
        finally:
            con.close()

    def read_whole(self, hashes: list[bytes]) -> list[dict]:
        """Return what is known of some photos, with how their files are called."""
        con = self.open()
        try:
            found = []
            for digest in hashes:
                row = con.execute(
                    "SELECT id, told FROM photos WHERE hash = ?", (digest,)
                ).fetchone()
                if row:
                    files = con.execute(
                        "SELECT path, size FROM files WHERE photo_id = ?", (row[0],)
                    ).fetchall()
                    told = json.loads(zlib.decompress(row[1]))
                    if not told.get("only"):  # else it is only for this computer
                        found.append(told | {"files": files})
            return found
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
