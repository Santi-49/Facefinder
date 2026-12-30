"""The hidden folder of each disk of the house, equal in all of them.

    disk.json        its id, and which house it is of. It is the only part that anybody can read
    photos.bin       what photos it has: see register.py
    known/           what is known of the photos of the house, so that nobody processes them again
    news/            what each computer last told the others: a disk that goes from one to another
                     brings them up to date although they are never on at the same time

All but the first is closed with the key of the house: see vault.py. Nothing from the folders that
the user does not share is written here. The television has a folder of its own, as Android only
lets it write there: see disk.py.
"""

import json
import logging
import os
import shutil
import sqlite3
import uuid
import zlib
from collections.abc import Callable, Iterable
from pathlib import Path

from . import db, register, stock, sync, vault
from .drives import hide
from .stock import Stock

log = logging.getLogger(__name__)

FOLDER = ".facefinder"
DISK, PHOTOS, KNOWN, INDEX, NEWS = "disk.json", "photos.bin", "known", "index.bin", "news"
PACK = 500  # photos in each file of what is known
INDEX_EVERY = 10  # files between two times that it is noted, for when it is cut
ROOM = 10_000  # bytes for each one that has to be free, and as many again
FREE = 2_000_000_000  # and besides, so that what is known never fills a disk

Goes = Callable[[], bool]


class StrangerError(Exception):
    """The disk is of a house whose key is not here."""


def read_info(root: Path) -> dict | None:
    """Return what a disk says of itself, if it is of some house."""
    try:
        info = json.loads((root / FOLDER / DISK).read_text("utf-8"))
        return info if str(info["id"]).startswith(register.PREFIX) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def new_id() -> str:
    """Return an id that no other disk has."""
    return register.PREFIX + uuid.uuid4().hex[:12]


def begin(con: sqlite3.Connection, root: Path, disk: str, serial: str) -> None:
    """Make the folder, or note in it that the house has another key."""
    folder = root / FOLDER
    info = {"facefinder": 1, "id": disk, "serial": serial, "house": vault.current(con)[0]}
    if read_info(root) == info:
        return
    folder.mkdir(exist_ok=True)
    _replace(folder / DISK, json.dumps(info).encode())
    hide(folder)


def _replace(path: Path, data: bytes) -> None:
    """Write a file, never half of it."""
    path.parent.mkdir(exist_ok=True)
    partial = path.with_name(f"{path.name}.part")
    with partial.open("wb") as new:
        new.write(data)
        new.flush()
        os.fsync(new.fileno())
    partial.replace(path)


def write(con: sqlite3.Connection, path: Path, told: object) -> None:
    """Write something closed."""
    _replace(path, vault.seal(con, zlib.compress(json.dumps(told).encode(), 1)))


def read(con: sqlite3.Connection, path: Path) -> object:
    """Read it. Return nothing if it is not there, or if it is damaged."""
    try:
        return json.loads(zlib.decompress(vault.unseal(con, path.read_bytes())))
    except (OSError, ValueError, zlib.error, vault.VaultError) as error:
        if not isinstance(error, FileNotFoundError):
            log.warning("Not read in the disk: %s, %s", path.name, error)
        return None


# What is known of the photos, in files that are never written again: only new ones are added


def _read_index(con: sqlite3.Connection, root: Path) -> dict[str, int]:
    """Return in which file each photo is."""
    index = read(con, root / FOLDER / KNOWN / INDEX)
    return index if isinstance(index, dict) else {}


def _is_current(con: sqlite3.Connection, path: Path) -> bool:
    """Tell whether something is closed with the key that is used now."""
    with path.open("rb") as file:
        return file.read(12)[4:].decode("ascii", "replace") == vault.current(con)[0]


def learn(con: sqlite3.Connection, root: Path, kept: Stock, goes_on: Goes) -> int:
    """Keep here what the disk knows and this computer does not. Return how many photos."""
    index = _read_index(con, root)
    here = {digest.hex() for (digest,) in con.execute(
        "SELECT hash FROM photos p WHERE hash NOTNULL AND EXISTS (SELECT 1 FROM files"
        " WHERE photo_id = p.id AND state = ?)", (db.DONE,))}  # fmt: skip
    if not index:
        return 0

    def ask(hashes: list[str]) -> list[dict | None]:
        found = []
        for number in sorted({index[one] for one in hashes}):
            if number not in packs:
                packs.clear()  # they come in order, so one at a time is enough
                told = read(con, root / FOLDER / KNOWN / f"{number}.bin")
                packs[number] = {one["hash"]: one for one in told or ()}
            found += [packs[number].get(one) for one in hashes if index[one] == number]
        return found

    packs: dict[int, dict] = {}
    return kept.fill(here, sorted(index, key=lambda one: index[one]), ask, goes_on)


def teach(
    con: sqlite3.Connection, root: Path, kept: Stock, first: Iterable[str],
    pack: Callable[[sqlite3.Connection, int], dict | None], goes_on: Goes,
) -> int:  # fmt: skip
    """Add to the disk what this computer knows, first of its own photos. Return how many."""
    private = sync.find_private(con)[0] if sync.is_on(con) else set()
    index = _read_index(con, root)
    ours = stock.list_shared(con, private)
    theirs = kept.list_known() if kept.exists else []
    first, known = set(first), {*ours, *theirs}
    path = root / FOLDER / KNOWN
    if index and index.keys() <= known and not _is_current(con, path / INDEX):
        shutil.rmtree(path)  # somebody left the house: it is written again with the new key
        index = {}
    missing = [one for one in known if one not in index and one not in private]
    missing.sort(key=lambda one: one not in first)
    added, own, noted = 0, set(ours), len(index)
    for at in range(0, len(missing), PACK):
        some = missing[at : at + PACK]
        if not goes_on() or shutil.disk_usage(root).free < FREE + len(missing) * ROOM:
            break
        told, heard = [], []
        for number, one in enumerate(some):
            if number % 20 == 0:
                db.give_turn()
            found = stock.list_files(con, one) if one in own else None
            packed = pack(con, found[0]) if found else None
            if packed:
                told.append(packed | {"files": found[1]})
            elif one in theirs:
                heard.append(bytes.fromhex(one))
        told += kept.read_whole(heard) if heard else []
        if not told:
            continue
        number = max(index.values(), default=0) + 1
        write(con, root / FOLDER / KNOWN / f"{number}.bin", told)
        index |= {one["hash"]: number for one in told}
        if at // PACK % INDEX_EVERY == INDEX_EVERY - 1:
            write(con, path / INDEX, index)
            noted = len(index)
        added += len(told)
    if len(index) != noted:
        write(con, path / INDEX, index)
    return added


def list_news(con: sqlite3.Connection, root: Path, me: str) -> list[dict]:
    """Return what the other computers left in a disk."""
    found = []
    for path in sorted((root / FOLDER / NEWS).glob("*.bin")):
        message = read(con, path) if path.stem != me else None
        if isinstance(message, dict) and message.get("from") == path.stem:
            found.append(message)
    return found
