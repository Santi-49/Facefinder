"""Which photos have been on the television, the same for all the computers of the house.

Each one says what has been seen since the last time. What is forgotten with the buttons of the
settings is forgotten in all of them: only that takes something out of here. It may be all since a
moment, or only some photos, like those of the guests.
"""

import json
import sqlite3
import time
from collections.abc import Iterable

from .db import read_setting

FORGOTTEN = "seen_forgotten"  # in the settings: from when, and when it was asked for
KEPT = 50


def _is_ready(con: sqlite3.Connection) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'again'").fetchone())


def forget(con: sqlite3.Connection, moment: float) -> None:
    """Forget what was seen from a moment until now, here and in the others. The caller saves it."""
    con.execute("DELETE FROM shown WHERE at >= ?", (moment,))
    _keep(con, [*read_setting(con, FORGOTTEN, []), [moment, time.time()]])


def forget_photos(con: sqlite3.Connection, photos: Iterable[int]) -> None:
    """Forget that some photos were seen, here and in the others. The caller saves it."""
    now, some = time.time(), [(photo,) for photo in photos]
    con.executemany("DELETE FROM shown WHERE photo_id = ?", some)
    con.executemany("INSERT OR REPLACE INTO again VALUES (?, ?)", [(i, now) for (i,) in some])


def _keep(con: sqlite3.Connection, forgotten: list) -> None:
    con.execute(
        "INSERT OR REPLACE INTO settings VALUES (?, ?)",
        (FORGOTTEN, json.dumps(sorted(forgotten, key=lambda one: one[1])[-KEPT:])),
    )


def mark(con: sqlite3.Connection) -> list:
    """Return something that changes whenever something is seen or forgotten."""
    if not _is_ready(con):
        return []
    last, many = con.execute("SELECT MAX(at), COUNT(*) FROM shown").fetchone()
    again = con.execute("SELECT COALESCE(MAX(at), 0), COUNT(*) FROM again").fetchone()
    return [last or 0, many, len(read_setting(con, FORGOTTEN, [])), *again]


def write(con: sqlite3.Connection, since: float, private: set[str]) -> dict:
    """Return what has been seen since a moment, and what has been forgotten."""
    if not _is_ready(con):
        return {"seen": [], "again": [], "forgotten": []}

    def read_all(table: str) -> list[list]:
        rows = con.execute(
            f"SELECT p.hash, s.at FROM {table} s JOIN photos p ON p.id = s.photo_id"
            " WHERE p.hash NOTNULL AND s.at >= ?", (since,),
        )  # fmt: skip
        return [[digest.hex(), at] for digest, at in rows if digest.hex() not in private]

    return {
        "seen": read_all("shown"),
        "again": read_all("again"),  # an older version does not look at it
        "forgotten": read_setting(con, FORGOTTEN, []),
    }


def read(con: sqlite3.Connection, message: dict) -> bool:
    """Take what another computer says. Return whether something changed here."""
    if not _is_ready(con):
        return False
    before = mark(con)
    soon = time.time() + 60  # a clock that is ahead does not hide a photo for ever
    with con:
        ours = read_setting(con, FORGOTTEN, [])
        theirs = [[float(a), float(b)] for a, b in message["forgotten"][:KEPT]]
        forgotten = [*ours, *(one for one in theirs if one not in ours)]
        if len(forgotten) > len(ours):
            _keep(con, forgotten)
            con.executemany("DELETE FROM shown WHERE at BETWEEN ? AND ?", theirs)
        # An older version goes on saying that they were seen: that does not bring them back
        con.executemany(
            "INSERT INTO again SELECT id, ?1 FROM photos WHERE hash = ?2"
            " ON CONFLICT(photo_id) DO UPDATE SET at = MAX(at, excluded.at)",
            [(min(float(at), soon), bytes.fromhex(one)) for one, at in message.get("again", [])],
        )
        rows = [
            (min(float(at), soon), bytes.fromhex(digest))
            for digest, at in message["seen"]
            if not any(a <= at <= b for a, b in forgotten)
        ]
        con.executemany(
            "INSERT INTO shown SELECT id, ?1 FROM photos WHERE hash = ?2"
            " ON CONFLICT(photo_id) DO UPDATE SET at = MAX(at, excluded.at)", rows,
        )  # fmt: skip
        con.execute(
            "DELETE FROM shown WHERE at <="
            " (SELECT a.at FROM again a WHERE a.photo_id = shown.photo_id)"
        )
    return mark(con) != before
