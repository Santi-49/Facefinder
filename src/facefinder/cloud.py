"""The photos that are only in other computers of the house, to find and see them here too.

What is known of them comes from stock.py, and they are kept with the rest of the photos: who is in
them, when and where. Their files are in a folder that is not of this computer, one for each of
theirs, so nothing here processes them, shares them, copies them or puts them on the television.
"""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from . import db
from .index import new_photo
from .stock import Stock
from .video import is_video

AT_ONCE = 100  # photos each time that it writes
Unpack = Callable[[sqlite3.Connection, int, dict], object]


NAMES = "house_folders"  # in the settings: how each one is called, and whether only we hear of it


@dataclass
class HouseFolder:
    """A folder of another computer, whose photos are seen here."""

    id: int
    computer: str
    name: str
    is_only_ours: bool  # that computer tells about it to this one, and to nobody else
    photos: int
    path: str


def list_house_folders(con: sqlite3.Connection) -> list[HouseFolder]:
    """Return them with how many photos of each one are not here."""
    names = db.read_setting(con, NAMES, {})
    rows = con.execute(
        "SELECT d.id, d.path, COUNT(f.id) FROM folders d JOIN files f ON f.folder_id = d.id"
        " WHERE d.path LIKE ? GROUP BY d.id ORDER BY d.path", (db.HOUSE_FOLDER + "%",),
    )  # fmt: skip
    return [
        HouseFolder(
            folder, computer_of(path), names.get(path, {}).get("name", ""),
            bool(names.get(path, {}).get("only")), photos, path,
        )
        for folder, path, photos in rows
    ]  # fmt: skip


def computer_of(path: str) -> str:
    """Return the computer that has a folder."""
    return path.removeprefix(db.HOUSE_FOLDER).partition("/")[0]


def note_names(con: sqlite3.Connection, computer: str, folders: dict[int, dict]) -> None:
    """Remember how the folders of a computer are called."""
    begins = f"{db.HOUSE_FOLDER}{computer}/"
    known = db.read_setting(con, NAMES, {})
    now = {path: one for path, one in known.items() if not path.startswith(begins)}
    now |= {f"{begins}{folder}": one for folder, one in folders.items()}
    if now != known:
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (NAMES, json.dumps(now)))


def _folder(con: sqlite3.Connection, computer: str, folder: int) -> int:
    path = f"{db.HOUSE_FOLDER}{computer}/{folder}"
    con.execute("INSERT OR IGNORE INTO folders(path, active) VALUES (?, 0)", (path,))
    return con.execute("SELECT id FROM folders WHERE path = ?", (path,)).fetchone()[0]


def _here(con: sqlite3.Connection) -> set[bytes]:
    """Return the photos that this computer has by itself."""
    rows = con.execute(
        "SELECT p.hash FROM photos p JOIN files f ON f.photo_id = p.id"
        " JOIN folders d ON d.id = f.folder_id AND d.active"
        " WHERE p.hash NOTNULL AND f.state NOT IN (?, ?)", (db.MISSING, db.HOUSE),
    )  # fmt: skip
    return {digest for (digest,) in rows}


def update(
    con: sqlite3.Connection, stock: Stock, computer: str, unpack: Unpack,
    goes_on: Callable[[], bool] = lambda: True,
) -> int:  # fmt: skip
    """Leave here the photos that a computer has and this one has not. Return how many are new."""
    here = _here(con)
    theirs = {one: where for one, where in stock.held_by(computer).items() if one not in here}
    with con:
        places = {where: _folder(con, computer, where) for where in set(theirs.values())}
    rows = con.execute(
        "SELECT p.hash, f.id, f.folder_id, f.path FROM files f JOIN photos p ON p.id = f.photo_id"
        " JOIN folders d ON d.id = f.folder_id WHERE d.path LIKE ?",
        (f"{db.HOUSE_FOLDER}{computer}/%",),
    ).fetchall()
    names: dict[int, set[str]] = defaultdict(set)
    kept = {}
    for digest, file, folder, path in rows:
        names[folder].add(path)
        kept[digest] = file, folder, path
    _forget(con, [file for digest, (file, *_) in kept.items() if digest not in theirs])
    with con:
        for digest, (file, folder, path) in kept.items():
            if digest in theirs and (now := places[theirs[digest]]) != folder:
                names[now].add(path := _free(path, names[now]))
                con.execute("UPDATE files SET folder_id = ?, path = ? WHERE id = ?",
                            (now, path, file))  # fmt: skip
    new, added = sorted(theirs.keys() - kept.keys()), 0
    for first in range(0, len(new), AT_ONCE):
        if not goes_on():
            break
        some = new[first : first + AT_ONCE]
        told, files = stock.read(some), stock.files_of(some)
        db.give_turn()
        with con:
            for digest, one in zip(some, told, strict=True):
                if one and digest in files:
                    path, size = files[digest]
                    folder = places[theirs[digest]]
                    names[folder].add(path := _free(path, names[folder]))
                    _add(con, folder, digest, one, path, size, unpack)
                    added += 1
    return added


def _free(path: str, names: set[str]) -> str:
    """Return a path that is not used: only its last folders are told, so two can be equal."""
    known, number = PurePosixPath(path), 2
    while path in names:
        path = str(known.with_name(f"{known.stem} ({number}){known.suffix}"))
        number += 1
    return path


def _add(
    con: sqlite3.Connection, folder: int, digest: bytes, told: dict, path: str, size: int,
    unpack: Unpack,
) -> None:  # fmt: skip
    row = con.execute("SELECT id FROM photos WHERE hash = ?", (digest,)).fetchone()
    photo = row[0] if row else new_photo(con, path)
    file = con.execute(
        "INSERT INTO files(folder_id, path, size, photo_id, video) VALUES (?, ?, ?, ?, ?)",
        (folder, path, size, photo, is_video(path)),
    ).lastrowid
    if not row:
        unpack(con, file, told)
    con.execute("UPDATE files SET state = ? WHERE id = ?", (db.HOUSE, file))


def _forget(con: sqlite3.Connection, files: Iterable[int]) -> None:
    files = list(files)
    for first in range(0, len(files), 500):
        some = files[first : first + 500]
        marks = ",".join("?" * len(some))
        with con:
            photos = [i for (i,) in con.execute(
                f"SELECT photo_id FROM files WHERE id IN ({marks})", some)]  # fmt: skip
            con.execute(f"DELETE FROM files WHERE id IN ({marks})", some)
            con.executemany(
                "DELETE FROM photos WHERE id = ?1"
                " AND NOT EXISTS (SELECT 1 FROM files WHERE photo_id = ?1)",
                [(photo,) for photo in photos],
            )


def leave(con: sqlite3.Connection, others: Iterable[str]) -> None:
    """Forget the photos of the computers that are not in the house any more."""
    left = set(others)
    rows = con.execute(
        "SELECT id, path FROM folders WHERE path LIKE ?", (db.HOUSE_FOLDER + "%",)
    ).fetchall()
    for folder, path in rows:
        if computer_of(path) not in left:
            _forget(con, [i for (i,) in con.execute(
                "SELECT id FROM files WHERE folder_id = ?", (folder,))])  # fmt: skip
            with con:
                con.execute("DELETE FROM folders WHERE id = ?", (folder,))
