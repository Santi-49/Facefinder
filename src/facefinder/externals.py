"""The disks that come and go: each one is known by itself, and not by the letter it has today.

That one is not plugged in is what usually happens, and not a mistake. What there is in it is still
known, seen in small, and told. To recognise a disk nothing is written in it: Windows gives each
one a number when it is formatted.
"""

import ctypes
import json
import logging
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from . import db, remind
from .backup import find_copy
from .drives import is_external, is_folder, is_left
from .folders import move_folder

log = logging.getLogger(__name__)

KNOWN = "externals"  # in the settings, by its number: {"name", "root", "at", "folders", "copy"}
NAMED = "externals_named"  # those that the user calls in another way
NOTE_EVERY = 3600  # seconds between two notes of when it was seen


@dataclass
class External:
    """A disk that may not be plugged in."""

    id: str
    name: str
    root: str  # where it is now, or where it was the last time
    here: bool
    at: float  # when it was seen for the last time, or 0 if it never was
    folders: list[int] = field(default_factory=list)  # those of the photos in it
    copy: bool = False  # whether it also has a backup of Facefinder
    uid: str = ""  # its id in the house: see disks.py
    where: str = ""  # the computer or the television where it was seen for the last time
    photos: int = 0  # how many it has, as far as it is known
    is_tv: bool = False  # whether it also has photos for the television

    @property
    def place(self) -> str:
        """Its name among the places where a photo can be: see reach.py."""
        return self.uid or f"disk-{self.id}"


def is_in(place: Path | str | None, disk: External) -> bool:
    """Tell whether something is in a disk, by the letter that it has now."""
    return bool(place) and Path(place).anchor.upper() == disk.root.upper()


def list_connected() -> dict[str, tuple[str, str]]:
    """Return the disks that can be unplugged and are here: where each one is and its name."""
    if sys.platform != "win32":
        return {}
    kernel, found = ctypes.windll.kernel32, {}
    drives = kernel.GetLogicalDrives()
    for number in range(26):
        root = f"{chr(65 + number)}:\\"
        if not drives >> number & 1 or is_left(Path(root)) or not is_external(Path(root)):
            continue
        name, serial = ctypes.create_unicode_buffer(261), ctypes.c_uint32()
        known = kernel.GetVolumeInformationW(
            root, name, 261, ctypes.byref(serial), None, None, None, 0
        )
        if known and serial.value:
            found[f"{serial.value:08X}"] = root, name.value
    return found


def _root(path: str) -> str:
    """Return the drive of a folder, in any system, or nothing for those of the network."""
    found = re.match(r"[A-Za-z]:", path)
    return f"{found[0].upper()}\\" if found else ""


def _is_system(root: str) -> bool:
    return root[:2] == os.environ.get("SystemDrive", "C:").upper()


def look(con: sqlite3.Connection, connected: dict[str, tuple[str, str]] | None = None) -> bool:
    """Notice which disks are here, and follow them if they have another letter.

    Return whether something has changed. It asks the disks, so it can take long.
    """
    connected = list_connected() if connected is None else connected
    known = db.read_setting(con, KNOWN, {})
    before = json.dumps(known, sort_keys=True)
    changed = False
    folders = con.execute("SELECT id, path FROM folders WHERE active").fetchall()
    for one, (root, name) in connected.items():
        disk = known.setdefault(one, {"folders": []})
        moved = [i for i, path in folders if i in disk["folders"] and _root(path) != root]
        for folder in moved if disk.get("root") != root else ():
            path = dict(folders)[folder]
            there = Path(root, PureWindowsPath(path).relative_to(PureWindowsPath(path).anchor))
            if not is_folder(Path(path)) and is_folder(there):
                try:
                    move_folder(con, folder, there)
                    log.info("A folder has followed its disk to %s", root)
                    changed = True
                except ValueError as error:
                    log.info("A folder does not follow its disk: %s", error)
        folders = con.execute("SELECT id, path FROM folders WHERE active").fetchall()
        inside = [i for i, path in folders if _root(path) == root and is_folder(Path(path))]
        disk |= {
            "name": name or disk.get("name", ""),
            "root": root,
            "folders": sorted({*inside, *disk["folders"]} & {i for i, _ in folders}),
            "copy": bool(find_copy(Path(root))),
        }
        if time.time() - disk.get("at", 0) > NOTE_EVERY:
            disk["at"] = time.time()
        for other in known:  # each folder is only in one
            if other != one:
                known[other]["folders"] = [i for i in known[other]["folders"] if i not in inside]
        _follow_copy(con, one, root, disk["copy"])
    known = {one: disk for one, disk in known.items() if disk["folders"] or disk.get("copy")}
    if json.dumps(known, sort_keys=True) != before:
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (KNOWN, json.dumps(known)))
        changed = True
    return changed


def _follow_copy(con: sqlite3.Connection, disk: str, root: str, is_there: bool) -> None:
    """Know in which disk the last backup is, whatever letter it has now."""
    last = db.read_setting(con, remind.BACKUP, {})
    place = last.get("place", "")
    if not place or not is_there:
        return
    if last.get("disk") == disk and _root(place) != root:
        last["place"] = str(Path(root, PureWindowsPath(place).relative_to(f"{_root(place)}")))
    elif not last.get("disk") and _root(place) == root:
        last["disk"] = disk
    else:
        return
    with con:
        con.execute(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)", (remind.BACKUP, json.dumps(last))
        )


def list_disks(con: sqlite3.Connection, connected: dict | None = None) -> list[External]:
    """Return the disks with photos or with a backup, first those that are here."""
    connected = list_connected() if connected is None else connected
    known, named = db.read_setting(con, KNOWN, {}), db.read_setting(con, NAMED, {})
    folders = dict(con.execute("SELECT id, path FROM folders WHERE active").fetchall())
    found = [
        External(
            one,
            named.get(one) or disk.get("name") or f"Disco {disk.get('root', '')[:2]}",
            disk.get("root", ""),
            one in connected,
            disk.get("at", 0),
            [folder for folder in disk["folders"] if folder in folders],
            bool(disk.get("copy")),
        )
        for one, disk in known.items()
    ]
    # One that has not been seen since this is noted, but whose letter is not here now
    told = {folder for disk in found for folder in disk.folders}
    lost: dict[str, list[int]] = {}
    for folder, path in folders.items():
        root = _root(path)
        if folder not in told and root and not _is_system(root) and not is_folder(Path(root)):
            lost.setdefault(root, []).append(folder)
    found += [
        External(root, named.get(root) or f"Disco {root[:2]}", root, False, 0, some)
        for root, some in lost.items()
    ]
    found = [disk for disk in found if disk.folders or disk.copy]
    return sorted(found, key=lambda disk: (not disk.here, disk.name.casefold()))


def rename(con: sqlite3.Connection, disk: str, name: str) -> None:
    """Call a disk as the user wants. Nothing changes in it."""
    named = db.read_setting(con, NAMED, {}) | {disk: " ".join(name.split())[:40]}
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (NAMED, json.dumps(named)))


def forget(con: sqlite3.Connection, disk: str) -> None:
    """Know nothing of a disk any more, until it is plugged in again."""
    known = db.read_setting(con, KNOWN, {})
    if known.pop(disk, None):
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (KNOWN, json.dumps(known)))


def find_only_in(con: sqlite3.Connection, folders: set[int]) -> set[int]:
    """Return the photos that are in some folders and in no other one of this computer."""
    if not folders:
        return set()
    marks = ",".join(map(str, map(int, folders)))
    rows = con.execute(
        f"""SELECT f.photo_id FROM files f JOIN folders d ON d.id = f.folder_id AND d.active
            WHERE f.photo_id NOTNULL AND f.state NOT IN ({db.MISSING}, {db.HOUSE})
            GROUP BY f.photo_id HAVING MIN(f.folder_id IN ({marks}))"""
    )
    return {photo for (photo,) in rows}


def count_alone(con: sqlite3.Connection, disk: External, others: set[bytes]) -> tuple[int, int]:
    """Return how many photos there are in a disk, and how many would be lost with it.

    Those that are nowhere else: neither here, in the other computers nor in the last whole backup.
    """
    if not disk.folders:
        return 0, 0
    marks = ",".join(map(str, disk.folders))
    many = con.execute(
        f"SELECT COUNT(DISTINCT COALESCE(photo_id, -id)) FROM files WHERE folder_id IN ({marks})"
        f" AND state != {db.MISSING}"
    ).fetchone()[0]
    last = db.read_setting(con, remind.BACKUP, {})
    copied = last.get("file", 0) if _is_elsewhere(last, disk) else 0
    rows = con.execute(
        f"""SELECT p.id, p.hash, MIN(f.id) FROM photos p JOIN files f ON f.photo_id = p.id
            WHERE f.folder_id IN ({marks}) AND f.state != {db.MISSING} GROUP BY p.id"""
    ).fetchall()
    only = find_only_in(con, set(disk.folders))
    alone = sum(i in only and file > copied and digest not in others for i, digest, file in rows)
    return many, alone


def _is_elsewhere(last: dict, disk: External) -> bool:
    place = last.get("place", "")
    if last.get("disk"):
        return last["disk"] != disk.id
    return bool(place) and _root(place) != disk.root
