"""When it is time to bring the backup, or the disk of the television, up to date."""

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import db
from .backup import find_copy
from .drives import is_there

BACKUP, TELEVISION = "backup", "disk_last"  # in the settings: where, when, and the last file then
LEFT = "backup_left"  # what was being copied, if it did not end: see resume.py
LATER = "remind_after"  # and until when not to say it again
DAY = 86400
OLD = {BACKUP: 30 * DAY, TELEVISION: 14 * DAY}  # since the last time, to ask for the disk
MANY = {BACKUP: 300, TELEVISION: 200}  # new photos, for the same
REST = 7 * DAY  # between two times


@dataclass(frozen=True)
class Reminder:
    """What to say in a corner of the program."""

    kind: str
    is_connected: bool
    title: str
    text: str
    address: str  # where it is done


def last_file(con: sqlite3.Connection) -> int:
    """Return the last file that is known now: those after it will be new."""
    return con.execute("SELECT MAX(id) FROM files").fetchone()[0] or 0


def note(con: sqlite3.Connection, kind: str, place: str = "", last: int | None = None) -> None:
    """Remember that a disk has everything that there is now, or that there was until a file."""
    last = last_file(con) if last is None else last
    before = db.read_setting(con, kind, {})
    told = {"place": place or before.get("place", ""), "at": time.time(), "file": last}
    if before.get("disk") and told["place"] == before.get("place"):
        told["disk"] = before["disk"]  # else it is noted when it is seen: see externals.py
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (kind, json.dumps(told)))


def leave_left(con: sqlite3.Connection) -> None:
    """Do not go on with the copy that was left halfway."""
    with con:
        con.execute("DELETE FROM settings WHERE key = ?", (LEFT,))


def note_left(con: sqlite3.Connection, left: dict) -> None:
    """Remember what is being copied, in case that it is cut."""
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (LEFT, json.dumps(left)))


def go_on(con: sqlite3.Connection) -> None:
    """Go on now with the copy that was left halfway, as the user wants."""
    if left := db.read_setting(con, LEFT, {}):
        note_left(con, left | {"stopped": False, "asked": time.time()})


def put_off(con: sqlite3.Connection, reminder: Reminder) -> None:
    """Leave it for another day."""
    after = db.read_setting(con, LATER, {}) | {reminder.kind: time.time() + REST}
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (LATER, json.dumps(after)))


def count_new(con: sqlite3.Connection, last: int) -> int:
    """Return how many photos have come since the last file that a disk had."""
    return con.execute(
        "SELECT COUNT(DISTINCT f.photo_id) FROM files f JOIN folders d ON d.id = f.folder_id"
        " WHERE d.active AND f.id > ?", (last,),
    ).fetchone()[0]  # fmt: skip


def look(con: sqlite3.Connection) -> Reminder | None:
    """Return what there is to say now. It looks at the disks, so it can take long."""
    after = db.read_setting(con, LATER, {})
    for kind in (BACKUP, TELEVISION):
        last = db.read_setting(con, kind, {})
        if kind == BACKUP and db.read_setting(con, LEFT, {}):  # it goes on by itself
            continue
        # Before version 1.36 it was not known which photos were new
        if not last.get("file") or after.get(kind, 0) > time.time():
            continue
        new = count_new(con, last["file"])
        place = last.get("place", "")
        # Another disk may have the same letter now
        find = find_copy if kind == BACKUP else is_there
        there = bool(new and place and is_there(Path(place)) and find(Path(place)))
        waited = time.time() - last.get("at", 0)
        if there or new >= MANY[kind] and waited > OLD[kind]:
            return _write(kind, there, new, int(waited // DAY), place)
    return None


def _write(kind: str, there: bool, new: int, days: int, place: str) -> Reminder:
    photos = f"{new:,}".replace(",", ".") + (" foto nueva" if new == 1 else " fotos nuevas")
    if kind == BACKUP:
        title = "El disco de la copia está conectado" if there else f"Hay {photos} sin copia"
        text = f"Hay {photos} por guardar." if there else (
            f"La última copia es de hace {days} días. Conecta el disco y ponla al día."
        )  # fmt: skip
        return Reminder(kind, there, title, text, "/disco?ahora=1" if there else "/copia")
    title = "El disco de la tele está conectado" if there else f"A la tele le faltan {photos}"
    text = f"Hay {photos} que no tiene." if there else (
        "Pon las fotos en la tele con el ordenador encendido, y se copian solas a su disco."
    )  # fmt: skip
    return Reminder(
        kind, there, title, text, "/dispositivos#disco-tele" if there else "/salvapantallas"
    )
