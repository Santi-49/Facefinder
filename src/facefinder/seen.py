"""Which photos have been on the television, the same for all the computers of the house.

Each one says what has been seen since the last time. What is forgotten with the buttons of the
settings is forgotten in all of them: only that takes something out of here.
"""

import json
import sqlite3
import time

from .db import read_setting

FORGOTTEN = "seen_forgotten"  # in the settings: from when, and when it was asked for
KEPT = 50


def _is_ready(con: sqlite3.Connection) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'shown'").fetchone())


def forget(con: sqlite3.Connection, moment: float) -> None:
    """Forget what was seen from a moment until now, here and in the others. The caller saves it."""
    con.execute("DELETE FROM shown WHERE at >= ?", (moment,))
    _keep(con, [*read_setting(con, FORGOTTEN, []), [moment, time.time()]])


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
    return [last or 0, many, len(read_setting(con, FORGOTTEN, []))]


def write(con: sqlite3.Connection, since: float, private: set[str]) -> dict:
    """Return what has been seen since a moment."""
    if not _is_ready(con):
        return {"seen": [], "forgotten": []}
    rows = con.execute(
        "SELECT p.hash, s.at FROM shown s JOIN photos p ON p.id = s.photo_id"
        " WHERE p.hash NOTNULL AND s.at >= ?", (since,),
    )  # fmt: skip
    seen = [[digest.hex(), at] for digest, at in rows]
    return {
        "seen": [one for one in seen if one[0] not in private],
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
        rows = [
            (min(float(at), soon), bytes.fromhex(digest))
            for digest, at in message["seen"]
            if not any(a <= at <= b for a, b in forgotten)
        ]
        con.executemany(
            "INSERT INTO shown SELECT id, ?1 FROM photos WHERE hash = ?2"
            " ON CONFLICT(photo_id) DO UPDATE SET at = MAX(at, excluded.at)", rows,
        )  # fmt: skip
    return mark(con) != before
