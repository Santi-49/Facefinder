"""What each disk of the house has, also when it is not connected.

The disk is the one that knows it: whoever has it plugged in writes it down with a number that
grows, in the disk and here, and tells the others. As a disk is only in one computer at a time,
there are never two different truths, and the highest number is the last one.
"""

import json
import sqlite3
import time
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from . import db

NAME = "house.db"  # the same file as stock.py
PREFIX = "disk-"  # of the ids of the disks, to tell them from those of the computers
NAMES = "disk_names"  # in the settings: {"name", "gone"} for each one, as the user decides
MOST_FILES = 1_000_000
CONNECTED = 600  # seconds since another computer said that it has it
SCHEMA = """
CREATE TABLE IF NOT EXISTS disks (
    id TEXT PRIMARY KEY, version INTEGER, mark TEXT, told TEXT, seen REAL, place TEXT
);
CREATE TABLE IF NOT EXISTS placed (
    disk TEXT, path TEXT, hash BLOB, size INTEGER, PRIMARY KEY (disk, path)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS placed_hash ON placed (hash);
CREATE TABLE IF NOT EXISTS heard (computer TEXT PRIMARY KEY, at REAL);
"""

File = tuple[bytes, str, int]  # its contents, where it is in the disk, and its size


@dataclass
class Disk:
    """A disk of the house, as it was the last time that somebody saw it."""

    id: str
    version: int
    serial: str  # the number that Windows gives it
    label: str  # how Windows calls it
    uses: list[str]  # 'photos', 'copy' and 'tv'
    folders: list[str] = field(default_factory=list)  # those of the photos, inside it
    seen: float = 0
    place: str = ""  # the computer, or 'tv:' and the name of the television, where it was
    photos: int = 0


class Register:
    """The disks of the house, and the photos that each one has."""

    def __init__(self, database: Path) -> None:
        self._path = database.with_name(NAME)
        self._photos: dict[str, tuple[int, int]] = {}  # the version of each one, and how many
        self.changes = 0  # it grows each time that something of this changes

    def _open(self) -> sqlite3.Connection:
        con = db.join(self._path)
        db.use_wal(con)
        con.execute("PRAGMA synchronous = NORMAL")
        con.executescript(SCHEMA)
        return con

    def note(
        self, disk: str, serial: str, label: str, uses: list[str], folders: list[str],
        files: list[File], place: str,
    ) -> bool:  # fmt: skip
        """Write down what a disk that is here has. Return whether it has changed."""
        told = {"serial": serial, "label": label, "uses": uses, "folders": sorted(folders)}
        files = sorted(files, key=lambda file: file[1])
        mark = _mark(told, files)
        con = self._open()
        try:
            row = con.execute("SELECT version, mark FROM disks WHERE id = ?", (disk,)).fetchone()
            if row and row[1] == mark:
                return False
            self._keep(con, disk, (row[0] if row else 0) + 1, mark, told, files, time.time(), place)
        finally:
            con.close()
        self.changes += 1
        return True

    @staticmethod
    def _keep(
        con: sqlite3.Connection, disk: str, version: int, mark: str, told: dict,
        files: list[File], seen: float, place: str,
    ) -> None:  # fmt: skip
        with con:
            con.execute(
                "INSERT OR REPLACE INTO disks VALUES (?, ?, ?, ?, ?, ?)",
                (disk, version, mark, json.dumps(told), seen, place),
            )
            con.execute("DELETE FROM placed WHERE disk = ?", (disk,))
            con.executemany(
                "INSERT OR REPLACE INTO placed VALUES (?, ?, ?, ?)",
                [(disk, path, digest, size) for digest, path, size in files],
            )

    def saw(self, disk: str, place: str, at: float | None = None) -> None:
        """Remember where a disk is, or was."""
        at = min(at or time.time(), time.time())
        con = self._open()
        try:
            with con:
                con.execute(
                    "UPDATE disks SET seen = ?1, place = ?2 WHERE id = ?3 AND seen < ?1",
                    (at, place, disk),
                )
        finally:
            con.close()

    def every(self) -> list[Disk]:
        """Return all of them."""
        if not self._path.exists():
            return []
        con = self._open()
        try:
            rows = con.execute("SELECT id, version, told, seen, place FROM disks").fetchall()
            for one, version, *_ in rows:  # to count them is slow, and it is asked all the time
                if self._photos.get(one, (0, 0))[0] != version:
                    many = "SELECT COUNT(DISTINCT hash) FROM placed WHERE disk = ?"
                    self._photos[one] = version, con.execute(many, (one,)).fetchone()[0]
            rows = [(*row, self._photos[row[0]][1]) for row in rows]
        finally:
            con.close()
        return [
            Disk(
                one, version, told["serial"], told["label"], told["uses"], told["folders"],
                seen, place, photos,
            )
            for one, version, told, seen, place, photos in (
                (row[0], row[1], json.loads(row[2]), *row[3:]) for row in rows
            )
        ]  # fmt: skip

    def files_of(self, disk: str) -> list[File]:
        """Return what a disk has."""
        con = self._open()
        try:
            rows = con.execute("SELECT hash, path, size FROM placed WHERE disk = ?", (disk,))
            return rows.fetchall()
        finally:
            con.close()

    def find(self, digest: bytes) -> list[tuple[str, str]]:
        """Return in which disks a photo is, and where in each one."""
        if not self._path.exists():
            return []
        con = self._open()
        try:
            rows = con.execute("SELECT disk, path FROM placed WHERE hash = ?", (digest,))
            return rows.fetchall()
        finally:
            con.close()

    def list_held(self) -> list[tuple[bytes, str]]:
        """Return each photo with each disk that has it."""
        if not self._path.exists():
            return []
        con = self._open()
        try:
            return con.execute("SELECT DISTINCT hash, disk FROM placed").fetchall()
        finally:
            con.close()

    # To tell it to the others, and in the disk itself

    def marks(self) -> dict[str, list]:
        """Return the version of each disk, when it was seen and where."""
        return {one.id: [one.version, one.seen, one.place] for one in self.every()}

    def tell(self, disk: str) -> dict | None:
        """Return all that is known of a disk."""
        con = self._open()
        try:
            row = con.execute(
                "SELECT version, told, seen, place FROM disks WHERE id = ?", (disk,)
            ).fetchone()
        finally:
            con.close()
        if not row:
            return None
        files = [[digest.hex(), path, size] for digest, path, size in self.files_of(disk)]
        return {
            "id": disk, "version": row[0], "told": json.loads(row[1]), "seen": row[2],
            "place": row[3], "files": files,
        }  # fmt: skip

    def hear(self, message: dict) -> bool:
        """Take what somebody else says of a disk, if it is newer. Return whether it was."""
        disk, version, told = str(message["id"]), int(message["version"]), message["told"]
        if not disk.startswith(PREFIX) or len(message["files"]) > MOST_FILES:
            return False
        told = {
            "serial": str(told["serial"])[:20], "label": str(told["label"])[:40],
            "uses": [one for one in ("photos", "copy", "tv") if one in told["uses"]],
            "folders": [one for one in map(str, told["folders"]) if is_inside(one)][:100],
        }  # fmt: skip
        files = [
            (bytes.fromhex(digest), str(path), int(size))
            for digest, path, size in message["files"] if is_inside(str(path))
        ]  # fmt: skip
        seen = min(float(message["seen"]), time.time())
        con = self._open()
        try:
            row = con.execute("SELECT version, seen, place FROM disks WHERE id = ?", (disk,))
            row = row.fetchone()
            if row and row[0] >= version:
                return False
            place = str(message["place"])[:60]
            if row and row[1] > seen:
                _, seen, place = row
            self._keep(con, disk, version, _mark(told, files), told, files, seen, place)
        finally:
            con.close()
        self.changes += 1
        return True

    def forget(self, disk: str) -> None:
        """Take a disk out of the house."""
        con = self._open()
        try:
            with con:
                con.execute("DELETE FROM placed WHERE disk = ?", (disk,))
                con.execute("DELETE FROM disks WHERE id = ?", (disk,))
        finally:
            con.close()
        self.changes += 1

    # When something was heard of what another computer has, to know which news are newer

    def heard_at(self, computer: str) -> float:
        """Return when it was."""
        con = self._open()
        try:
            row = con.execute("SELECT at FROM heard WHERE computer = ?", (computer,)).fetchone()
            return row[0] if row else 0.0
        finally:
            con.close()

    def note_heard(self, computer: str, at: float) -> None:
        """Remember it."""
        con = self._open()
        try:
            with con:
                con.execute("INSERT OR REPLACE INTO heard VALUES (?, ?)", (computer, at))
        finally:
            con.close()


def is_inside(path: str) -> bool:
    """Tell whether a path that somebody else tells stays inside the disk."""
    parts = path.split("/")
    return bool(path) and ":" not in path and "\\" not in path and not {"", ".."} & set(parts)


def is_under(path: str, folder: str) -> bool:
    """Tell whether a file is in one of the folders of a disk. '.' is the whole disk."""
    return folder == "." or path.startswith(f"{folder}/")


def _mark(told: dict, files: list[File]) -> str:
    told_files = [(digest.hex(), path, size) for digest, path, size in files]
    return sha256(json.dumps([told, sorted(told_files)]).encode()).hexdigest()[:16]


# How each one is called, and whether the user still has it. It is of all the house: see sync.py


def names(con: sqlite3.Connection) -> dict[str, dict]:
    """Return what the user has decided about the disks."""
    return db.read_setting(con, NAMES, {})


def decide(con: sqlite3.Connection, disk: str, name: str = "", gone: float = 0) -> None:
    """Call a disk in another way, or say that it is not in the house any more."""
    known = names(con)
    now = known.get(disk, {"name": "", "gone": 0})
    known[disk] = {"name": " ".join(name.split())[:40] or now["name"], "gone": gone}
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (NAMES, json.dumps(known)))
