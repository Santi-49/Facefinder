"""The computers of a house, which share everything they know of their photos.

They are paired once, and whoever is let in by one of them is with all the others too. From then on,
what one of them processed is not processed again in the other, and whatever the user changes in one
reaches the other. The photos stay where they are: the others only ask for those that are opened, as
cloud.py says.
What is only in a folder that the user keeps for this computer is never told to the others.

One of them calls and the other answers, so that only one has to be found in the network. A file is
known by its name and size, as reading all of them would take hours. Only those left that somebody
may have with another name or in another folder are read, to compare what is inside: see content.py.
See sync.py for how the names and the corrections are merged.
"""

import asyncio
import contextlib
import json
import logging
import re
import secrets
import shutil
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64decode, b64encode
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
from itertools import islice
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from PIL import Image

from . import cloud, db, guard, register, safe, seen, stock, sync, vault
from .arriving import PART, Piece
from .content import hash_file
from .drives import is_left
from .engine import Face
from .index import Loaded, Seen, link_file, progress, store_photo
from .media import Media
from .nearby import house_name
from .news import News
from .video import is_video, plays_anywhere

log = logging.getLogger(__name__)

FAR = "No está conectado"  # it may be off, closed or in another network: nobody knows which

PAIRS = "pairs"  # in the settings
FRESH = 1.0  # seconds that what was read of them is used again
MET = "introduced"  # the same: the keys given to each two that met through this one
HOUSE_DISKS = "house_disks"  # which folders of each computer are in a disk of the house
LEFT = "disks_left"  # the folders of each disk that the user does not use in this computer
PARTED = "parted"  # who was taken out of the house, and when
AT_ONCE = 1000  # files in each request
WHOLE = 100  # the same, with their pictures
READ = 40  # the same, when they have to be read
AHEAD = 3  # requests that are answered while others are being kept
ERRANDS = 8  # seconds that a computer waits to know whether something is wanted of it
COMES = 40  # the same, since it came for the last time, to count on it
BROUGHT = 25  # and until it brings the next part
EVERY = 15  # seconds between two rounds
SENDING = 10  # seconds since the last thing that was given, to say that it goes on
LOOK = 5  # seconds between two looks at who has the television
OVERLAP = 3600  # seconds that are told twice, of what has been seen
CALM = 300  # the same, to tell only what the program has recognised, which nobody waits for
HOUSE_PHOTOS = "house_photos"  # in the settings, whether those of the others are seen here
HOUSE_THUMBS = "house_thumbs"  # and whether their small copies come before they are needed
SEARCH = 180  # seconds between two searches of a computer that does not answer
PATIENCE = 120  # seconds that an answer may take
AGAIN = 600  # seconds until the same computer is asked again for all that is pending
STOCK_EVERY = 1800  # seconds between two looks at what another one has processed since then
FRESH = 600  # seconds that the list of our files is good for, as it takes several to make it
# Between two copies of a photo, when some program has written its labels inside one of them
LABELS = 70_000  # bytes
SHARE = 0.05  # of its size, for the small ones
NUMBERED = re.compile(r"-wa\d+")  # WhatsApp gives the same names to other photos


class ShareError(Exception):
    """What went wrong, told to the user."""


def _text(data: bytes | None) -> str | None:
    return b64encode(data).decode() if data else None


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def pack(con: sqlite3.Connection, photo: int, media: Media | None = None) -> dict | None:
    """Return everything that is known of a photo, except who is in it.

    The pictures only go to versions before 1.14: with the boxes, each computer takes them out of
    its own photo.
    """
    row = con.execute(
        "SELECT hash, year, taken, duration, lat, lon, place, fingerprint FROM photos WHERE id = ?",
        (photo,),
    ).fetchone()
    thumb = media and _read(media.path("thumb", photo))
    if not row or not row[0] or media and not thumb:
        return None
    digest, year, taken, duration, lat, lon, place, fingerprint = row
    looks = con.execute("SELECT second, vector FROM looks WHERE photo_id = ?", (photo,))
    faces = con.execute(
        "SELECT id, x, y, w, h, embedding, quality, second, seconds FROM faces"
        " WHERE photo_id = ? AND w > 0 AND embedding NOTNULL",
        (photo,),
    )
    return {
        "hash": digest.hex(), "year": year, "taken": taken, "duration": duration,
        "lat": lat, "lon": lon, "place": place, "fingerprint": _text(fingerprint),
        "thumb": _text(thumb),
        "looks": [[second, _text(vector)] for second, vector in looks],
        "faces": [
            [*box, _text(vector), quality, second, seconds,
             media and _text(_read(media.path("face", face)))]
            for face, *box, vector, quality, second, seconds in faces
        ],
    }  # fmt: skip


def unpack(con: sqlite3.Connection, file: int, told: dict) -> list[tuple[str, int, bytes]]:
    """Keep what another computer knows of a file, as if it had been processed here.

    It is inside the caller's transaction. Return the small pictures to save.
    """
    digest = bytes.fromhex(told["hash"])
    known = con.execute(
        "SELECT id FROM photos WHERE hash = ? AND id NOT IN ("
        " SELECT photo_id FROM files WHERE state = ?)", (digest, db.KNOWN)
    ).fetchone()  # fmt: skip
    if known:
        link_file(con, file, known[0])
        return []
    if "shape" in told:  # its file has other labels, and it was already known what is inside
        own = con.execute(
            "SELECT p.hash FROM files f JOIN photos p ON p.id = f.photo_id"
            " WHERE f.id = ? AND f.state = ? AND p.hash NOTNULL", (file, db.KNOWN),
        ).fetchone()  # fmt: skip
        digest = own[0] if own else digest
    position = (told["lat"], told["lon"]) if told["lat"] is not None else None
    faces = [Face(tuple(face[:4]), None, face[6]) for face in told["faces"]]
    portraits = [b64decode(face[8] or "") for face in told["faces"]]
    vectors = db.from_blobs([b64decode(face[4]) for face in told["faces"]])
    looks = [(second, db.from_blobs([b64decode(v)], 768)[0]) for second, v in told["looks"]]
    item = Loaded(digest, told["taken"], position, told["duration"], b64decode(told["thumb"] or ""))
    seen = Seen(
        faces, portraits, vectors, np.array([face[5] or 0 for face in told["faces"]]),
        [json.loads(face[7] or "[]") for face in told["faces"]], looks,
    )  # fmt: skip
    photo, ids = store_photo(con, file, item, seen)
    con.execute(  # it may have been corrected there
        "UPDATE photos SET year = ?, taken = ?, place = ?, fingerprint = ? WHERE id = ?",
        (told["year"], told["taken"], told["place"],
         told["fingerprint"] and b64decode(told["fingerprint"]), photo),
    )  # fmt: skip
    pictures = [("face", face, one) for face, one in zip(ids, portraits, strict=True) if one]
    return [("thumb", photo, item.thumb), *pictures] if item.thumb else pictures


def _shape(path: Path) -> float | None:
    """Return the width of a photo for each unit of height, as it is meant to be seen."""
    try:
        with Image.open(path) as image:  # it only reads the beginning
            wide, high = image.size
            return high / wide if image.getexif().get(274, 1) >= 5 else wide / high
    except (OSError, ValueError, SyntaxError):
        return None


class Known:
    """The files that were processed here and are shared, by their names and sizes."""

    def __init__(
        self, con: sqlite3.Connection, files: list | None = None, computer: str | None = None
    ) -> None:
        """Read those for a computer, unless they are given: those that others of the house told."""
        private = sync.find_private(con, computer)[0] if files is None else set()
        self._files: dict[tuple[str, int], list[tuple[list[str], int]]] = {}
        self._named: dict[tuple[str, ...], list[tuple[int, int]]] = {}  # with their folder
        self._called: dict[str, list[tuple[int, int, int]]] = {}  # in any folder
        self._sizes: set[int] = set()
        rows = files if files is not None else con.execute(
            "SELECT f.id, f.path, f.size, p.id, p.hash"
            " FROM files f JOIN photos p ON p.id = f.photo_id"
            " WHERE f.state IN (?, ?) AND p.hash NOTNULL AND f.size > 0",
            (db.DONE, db.MISSING),
        )  # fmt: skip
        for file, path, size, photo, digest in rows:
            if digest.hex() not in private:
                parts = path.casefold().split("/")
                self._files.setdefault((parts[-1], size), []).append((parts, photo))
                self._named.setdefault(tuple(parts[-2:]), []).append((size, photo))
                self._called.setdefault(parts[-1], []).append((size, photo, file))
                self._sizes.add(size)

    def find(self, path: str, size: int) -> int | None:
        """Return the photo of a file of another computer, unless there is any doubt."""
        parts = path.casefold().split("/")
        same = self._files.get((parts[-1], size), [])
        if len({photo for _, photo in same}) < 2:
            return same[0][1] if same else None
        # Several with that name and size: the one in the same folder
        alike = [(self._alike(parts, other), photo) for other, photo in same]
        best = max(alike)[0]
        found = {photo for points, photo in alike if points == best}
        return found.pop() if best > 1 and len(found) == 1 else None

    def find_alike(self, path: str, size: int) -> int | None:
        """Return the photo with the same name in the same folder, and nearly the same size.

        Windows and others write labels inside the files, so two copies are not always equal.
        Whoever has the file still has to look at its shape: it may have been turned.
        """
        parts = path.casefold().split("/")
        if is_video(path) or NUMBERED.search(parts[-1]):
            return None
        most = min(LABELS, SHARE * size)
        named = self._named.get(tuple(parts[-2:]), [])
        found = {photo for other, photo in named if abs(other - size) <= most}
        return found.pop() if len(found) == 1 else None

    def list_called(self, path: str, size: int) -> list[tuple[int, int]]:
        """Return the files, with their photos, that may be that one with other labels inside."""
        most = max(LABELS, SHARE * size)
        named = self._called.get(path.casefold().rsplit("/", 1)[-1], [])
        near = sorted((abs(other - size), file, photo) for other, photo, file in named)
        return [(file, photo) for apart, file, photo in near if apart <= most][:5]

    def has_size(self, size: int) -> bool:
        return size in self._sizes

    def may_have(self, path: str, size: int) -> bool:
        """Tell whether it is worth reading a file of another computer to know if it is here."""
        return size in self._sizes or bool(self.list_called(path, size))

    @staticmethod
    def _alike(one: list[str], other: list[str]) -> int:
        points = 0
        for a, b in zip(reversed(one), reversed(other), strict=False):
            if a != b:
                break
            points += 1
        return points


def list_pending(con: sqlite3.Connection) -> list[tuple[int, str, int]]:
    """Return the files that nobody has processed here."""
    return con.execute(
        "SELECT f.id, f.path, f.size FROM files f JOIN folders d ON d.id = f.folder_id AND d.active"
        " WHERE f.state IN (?, ?) AND f.size > 0 ORDER BY f.video, d.id, f.path",
        (db.PENDING, db.KNOWN),
    ).fetchall()


class Progress:
    """How much is left to bring from another computer."""

    def __init__(self, name: str, reads: bool = False, whole: bool = False) -> None:
        self.name = name
        # What takes to ask by the names, then to open some of the photos and then to read others
        self._names, self._opens = (1, 0) if whole else (0.4, 0.3) if reads else (0.7, 0.3)
        self.share = 0.0

    def step(self, done: int, total: int, reading: bool = False, opening: bool = False) -> None:
        part = done / total if total else 1.0
        if reading:
            before = self._names + self._opens
            share = before + (1 - before) * part
        elif opening:
            share = self._names + self._opens * part
        else:
            share = self._names * part
        self.share = max(self.share, share)


@dataclass
class Errand:
    """Something that a computer that cannot be asked has to bring."""

    path: str
    to: Path | None = None  # else it stays in the memory
    data: bytearray = field(default_factory=bytearray)
    total: int = 0  # bytes of all of it
    plays: bool = False
    news: threading.Event = field(default_factory=threading.Event)
    is_asked: bool = False
    is_whole: bool = False
    is_missing: bool = False


class Sharing:
    """The computers that this one is paired with, and what goes from one to another."""

    def __init__(
        self, database: Path, media: Media, look: Callable[[], dict[str, tuple[str, int]]] = dict
    ) -> None:
        self._database, self._media = database, media
        self._look = look  # finds the computers of the network: where each one is
        self._looked = -SEARCH
        self._found: dict[str, tuple[str, int]] = {}  # what was found then, for all of them
        self._known: dict[str | None, tuple[float, Known]] = {}  # what each one may know
        self._keeps: set[str] = set()  # those whose version does not pass on what is only for it
        self._writers = ThreadPoolExecutor(8)  # thousands of small files
        # Only one writes or reads what is told at a time. It is not kept while another one answers,
        # as three that asked each other in a ring would all wait
        self._names = threading.Lock()
        self._last: dict[str, tuple[str, str]] = {}
        self._news = News()  # what each one already has
        self._decided: dict[str, tuple[float, tuple[str, str]]] = {}  # the same, only of people
        self._tried: dict[str, tuple] = {}
        self._meets: set[str] = set()  # those whose version knows what a house is
        self._told: dict[str, set[int]] = {}  # files of each one that were told by their names
        self._looked_for: dict[str, int] = {}  # how many were left after asking each one
        self._off: set[str] = set()  # those that do not answer
        self.versions: dict[str, str] = {}  # of the program in each one
        self._pictured = 0  # the last photo whose small copy was looked for
        self.busy = lambda: False  # whether the photos are being processed here
        self.waits = lambda: False  # whether it is only recognising, and may bring more after it
        self.share: Callable[[], None] = lambda: None  # brings what is processed there
        self.recognise: Callable[[], None] = lambda: None
        self.showing: Callable[[], bool] = lambda: False  # whether a television shows our photos
        self.hand: Callable[[str], dict] = lambda address: {}  # sends the television there
        self.saw: Callable[[], None] = lambda: None  # something was seen in another television
        self._seen: dict[str, tuple[list, list, float]] = {}  # what each one knew the last time
        self.hear_live: Callable[[str, str, dict], None] = lambda *_: None  # see live.py
        self.hear_queue: Callable[[list[str]], int] = lambda _: 0
        self.screen: Callable[[], str] = lambda: ""  # the key to see here what is on its television
        self._screens: dict[str, str] = {}  # that of each one
        self.page: Callable[[], str] = lambda: ""  # what a television opens here
        self.lost: Callable[[], None] = lambda: None  # what is done when one leaves the house
        self._folders: dict[str, list] = {}  # what each one shares: their ids and names
        self._pages: dict[str, str] = {}  # the same of each one, for the disk of the television
        self._me: str | None = None
        self._safe: tuple[float, set[str]] = (-FRESH, set())  # who can give photos, and since when
        self._old: dict[tuple[str, int], float] = {}  # those with an older version, until when
        self.port = 0  # where this one answers the others
        self._places: dict[str, tuple[str, int]] = {}  # from where the others call
        self._errands: dict[str, dict[str, Errand]] = {}  # what is wanted of each one
        self.coming: dict[str, tuple[int, int]] = {}  # what is being told of the photos of each one
        self.agreed: dict[str, float] = {}  # when the names and the settings were the same
        self.arrived: dict[str, float] = {}  # how much has come of what is being brought
        self._came: dict[str, float] = {}  # when each one came to see it
        self._deaf: set[str] = set()  # those that cannot be asked, although they come
        self._leads: set[str] = set()  # those that cannot ask this one: it does it for both
        self._runners: set[str] = set()  # those that somebody is seeing what they want
        self._shown: dict[str, float] = {}  # when each one last had the television
        self.said: dict[str, str] = {}  # how it goes with each one
        self._told_at: dict[str, float] = {}  # when something of the photos was given to each one
        self.going: Progress | None = None  # while it brings what is processed
        self.stock = stock.Stock(database)
        self.register = register.Register(database)  # what each disk of the house has
        self.plugged: dict[str, Path] = {}  # the disks of the house that are here: see disks.py
        self.in_disks: dict[int, str] = {}  # in which one each of our folders is
        self._disks_at: dict[str, tuple[float, str]] = {}  # which other computer has each one
        self._disks_shown: object = None
        self._stocked: dict[str, tuple[int, float]] = {}  # how many each one had, and when
        self._chosen: dict[str, str] = {}  # what each one had chosen to share
        self._gave: dict[str, tuple[str, str, float]] = {}  # the same of this one, told to each one
        self._waited = 0  # how many were pending the last time that nobody answered
        self.is_alone = False  # whether nobody answered the last time that it asked for that

    # Who

    def _open(self) -> sqlite3.Connection:
        con = db.connect(self._database)
        con.execute("PRAGMA synchronous = NORMAL")
        return con

    def pairs(self) -> dict[str, dict]:
        """Return the computers this one is paired with: name, key, where, and who calls."""
        con = self._open()
        try:
            found = db.read_setting(con, PAIRS, {})
        finally:
            con.close()
        self._safe = time.monotonic(), {one for one, pair in found.items() if pair.get("safe")}
        return found

    def _change(self, change: Callable[[dict], None]) -> None:
        con = self._open()
        try:
            with con:
                pairs = db.read_setting(con, PAIRS, {})
                change(pairs)
                con.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)", (PAIRS, json.dumps(pairs))
                )
            if pairs:
                sync.turn_on(con)
        finally:
            con.close()
            self._safe = -FRESH, set()

    def let(self, computer: str, name: str) -> str:
        """Pair with a computer that has asked for it. Return its key."""
        key = secrets.token_urlsafe(24)
        pair = {"name": name, "key": key, "calls": False, "since": time.time()}
        self._change(lambda p: p.update({computer: pair}))
        self.said[computer] = "Emparejado"
        return key

    def keep(self, computer: str, name: str, ip: str, key: str, port: int = 8123) -> None:
        """Remember a computer that has accepted, which this one will call."""
        pair = {"name": name, "key": key, "ip": ip, "port": port, "calls": True}
        pair["since"] = time.time()
        self._change(lambda pairs: pairs.update({computer: pair}))
        self._last.pop(computer, None)
        self._news.forget(computer)
        self._tried.pop(computer, None)
        self.said[computer] = "Empezando…"

    def part(self, computer: str) -> None:
        """Take a computer out of the house. What it told stays."""
        con = self._open()
        try:
            self._note_parted(con, {computer: time.time()})
            if vault.read(con):  # what is written from now on in the disks is not for it
                vault.renew(con)
        finally:
            con.close()
        self._change(lambda pairs: pairs.pop(computer, None))
        self.said.pop(computer, None)
        self.lost()

    def leave_house(self) -> None:
        """Stop sharing with everybody, telling those that can be reached."""
        con = self._open()
        try:
            me = db.library(con) or "first"
        finally:
            con.close()
        for computer, pair in self.pairs().items():
            place = self._places.get(computer, (pair.get("ip"), pair.get("port")))
            if place[0] and computer in self._meets:
                body = {"members": [], "parted": {me: time.time()}}
                with contextlib.suppress(ShareError, ConnectionError):
                    self._ask(pair | {"ip": place[0], "port": place[1]}, "house", body)
        self._change(lambda pairs: pairs.clear())
        self.said.clear()
        self.lost()

    # The house: whoever is let in by one is with all of them

    def house_name(self) -> str:
        """Return how the user calls all of them together."""
        con = self._open()
        try:
            return house_name(con)
        finally:
            con.close()

    def name_house(self, name: str) -> None:
        """Change it, for everybody: see sync.py."""
        con = self._open()
        try:
            with con:
                name = " ".join(name.split())[:40] or "Casa"
                con.execute("INSERT OR REPLACE INTO settings VALUES ('house', ?)", (name,))
        finally:
            con.close()

    def _note_parted(self, con: sqlite3.Connection, news: dict[str, float]) -> dict[str, float]:
        parted = db.read_setting(con, PARTED, {})
        parted |= {one: at for one, at in news.items() if at > parted.get(one, 0)}
        with con:
            con.execute(
                "INSERT OR REPLACE INTO settings VALUES (?, ?)", (PARTED, json.dumps(parted))
            )
        return parted

    def _tell_house(self, computer: str) -> dict:
        """Return who else is in the house, with a key for each two, and who has left it."""
        con = self._open()
        try:
            pairs, met = db.read_setting(con, PAIRS, {}), db.read_setting(con, MET, {})
            known, members = len(met), []
            for other, pair in pairs.items():
                if other == computer or other not in self._meets:
                    continue  # or it has a version that would not understand it
                place = self._places.get(other, (pair.get("ip", ""), pair.get("port", 0)))
                key = met.setdefault("|".join(sorted((computer, other))), secrets.token_urlsafe(24))
                members.append({
                    "id": other, "name": pair["name"], "key": key, "calls": computer < other,
                    "ip": place[0], "port": place[1], "since": pair.get("since", 1),
                })  # fmt: skip
            if len(met) > known:
                with con:
                    con.execute(
                        "INSERT OR REPLACE INTO settings VALUES (?, ?)", (MET, json.dumps(met))
                    )
            parted = db.read_setting(con, PARTED, {})
            return {
                "members": members, "parted": parted, "page": self.page(),
                "folders": self._list_folders(con),
                "keys": vault.read(con) if pairs.get(computer, {}).get("safe") else {},
                "disks": self.register.marks(), "here": list(self.plugged),
            }  # fmt: skip
        finally:
            con.close()

    def _hear_house(self, members: list[dict], news: dict[str, float]) -> None:
        """Pair with those that another one has let in, and leave those that were taken out."""
        con = self._open()
        try:
            me = db.library(con) or "first"
            now = time.time()  # nobody leaves tomorrow: it could not come back
            parted = self._note_parted(
                con, {str(k): min(float(v), now) for k, v in news.items() if k != me}
            )
            now = db.read_setting(con, PAIRS, {})
        finally:
            con.close()
        new = {
            str(one["id"]): {k: one[k] for k in ("name", "key", "calls", "ip", "port", "since")}
            for one in members
            if one["id"] != me and one["id"] not in now
            and (not one["ip"] or safe.is_in_house(str(one["ip"])))
            and one["since"] > parted.get(one["id"], 0)
        }  # fmt: skip
        gone = [one for one, pair in now.items() if parted.get(one, 0) > pair.get("since", 1)]
        if new or gone:

            def change(pairs: dict) -> None:
                pairs.update({one: pair for one, pair in new.items() if one not in pairs})
                for one in gone:
                    pairs.pop(one, None)

            self._change(change)
            log.info("In the house: %d more, %d less", len(new), len(gone))
        for one in gone:
            self.said.pop(one, None)
        if gone:
            self.lost()

    def set_private(self, folder: int, private: bool) -> None:
        """Keep a folder only for this computer, or share it."""
        con = self._open()
        try:
            folders = set(db.read_setting(con, sync.PRIVATE, [])) - {folder}
            text = json.dumps(sorted(folders | {folder} if private else folders))
            with con:
                con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (sync.PRIVATE, text))
        finally:
            con.close()
        self._known = {}

    def share_with(self, folder: int, computers: list[str] | None) -> None:
        """Share a folder only with some computers of the house, or with all of them (None)."""
        self.set_private(folder, computers is not None)
        con = self._open()
        try:
            some = db.read_setting(con, sync.SOME, {})
            some.pop(str(folder), None)
            if computers:
                some[str(folder)] = sorted(computers)
            with con:
                con.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)", (sync.SOME, json.dumps(some))
                )
        finally:
            con.close()
        self._known = {}

    def shared_with(self, folder: int) -> list[str] | None:
        """Return the computers of the house that know of a folder, or None if all do."""
        con = self._open()
        try:
            if folder not in db.read_setting(con, sync.PRIVATE, []):
                return None
            some = db.read_setting(con, sync.SOME, {}).get(str(folder), [])
        finally:
            con.close()
        pairs = self.pairs()
        return [computer for computer in some if computer in pairs]

    def keeps(self, computer: str) -> bool:
        """Tell whether a computer can be told something only for it. The older ones pass it on."""
        return computer in self._keeps

    def private(self) -> set[int]:
        """Return the folders that are only for this computer."""
        con = self._open()
        try:
            return set(db.read_setting(con, sync.PRIVATE, []))
        finally:
            con.close()

    # What we tell

    def _who(self, computer: str) -> str | None:
        """Return who to tell things to, or nobody in particular if it would pass them on."""
        return computer if computer in self._keeps else None

    def _ours(self, con: sqlite3.Connection, computer: str) -> Known:
        who = self._who(computer)
        at, known = self._known.get(who, (0.0, None))
        if known is None or time.monotonic() - at > FRESH:
            known = Known(con, computer=who)
            self._known[who] = time.monotonic(), known
        return known

    def _private(self, con: sqlite3.Connection, computer: str) -> tuple[set[str], set[str]]:
        """Return the photos that a computer must not know of, and those that only it may know.

        It is looked at each time, as some may have just been processed.
        """
        private = sync.find_private(con, self._who(computer))[0]
        return private, sync.find_private(con)[0] - private

    @staticmethod
    def _label(told: dict | None, private: set[str], only: set[str]) -> dict | None:
        """Say in what is told of a photo whether it is only for that computer."""
        if not told or told["hash"] in private:
            return None
        return told | {"only": True} if told["hash"] in only else told

    def _pack(
        self,
        con: sqlite3.Connection,
        computer: str,
        files: list,
        media: Media | None = None,
        alike: bool = False,
    ) -> list[dict | None]:
        ours, told, hidden = self._ours(con, computer), [], self._private(con, computer)
        for path, size in files:
            photo = ours.find(str(path), int(size))
            other = None if photo or not alike else ours.find_alike(str(path), int(size))
            one = pack(con, photo, media) if photo else self._pack_alike(con, other)
            told.append(self._label(one, *hidden))
        return told

    def _find_content(
        self,
        con: sqlite3.Connection,
        ours: Known,
        private: set[str],
        path: str,
        size: int,
        digest: str,
        picture: str,
    ) -> int | None:
        """Return the photo that has the same inside, whatever its name or its labels are."""
        row = con.execute("SELECT id FROM photos WHERE hash = ?", (bytes.fromhex(digest),))
        if (found := row.fetchone()) and digest not in private:
            return found[0]
        for file, photo in ours.list_called(path, size) if picture else ():
            root, inside = con.execute(
                "SELECT d.path, f.path FROM files f JOIN folders d ON d.id = f.folder_id"
                " WHERE f.id = ?", (file,),
            ).fetchone()  # fmt: skip
            known = self._read_content(Path(root, inside))
            if known and known[2] == picture:
                return photo
        return None

    def _read_content(self, path: Path) -> tuple[int, str, str] | None:
        """Return the size of a file and what identifies it and its picture. Read it only once."""
        if is_left(path):
            return None
        try:
            size = path.stat().st_size
            if (known := self.stock.find_read(path)) and known[0] == size:
                return known
            digest, picture = hash_file(path)
        except OSError:
            return None
        self.stock.note_read(path, size, digest.hex(), picture)
        return size, digest.hex(), picture

    def _pack_alike(self, con: sqlite3.Connection, photo: int | None) -> dict | None:
        """Return what is known of a photo with the shape that it has to have."""
        shape = photo and _shape(self._media.path("thumb", photo))
        told = pack(con, photo) if shape else None
        return told and told | {"shape": shape}

    def _check(
        self, con: sqlite3.Connection, files: list[tuple[int, dict | None]], later: list | None
    ) -> list:
        """Leave out what is of a photo that here is turned, or is another one.

        To open a photo takes long in a hard disk, so those without a small copy are only noted if
        there is a list for them. If not, they are opened one by one, which is the fastest there.
        """
        checked = []
        for file, told in files:
            if told and "shape" in told:
                root, path, photo = con.execute(
                    "SELECT d.path, f.path, f.photo_id FROM files f"
                    " JOIN folders d ON d.id = f.folder_id WHERE f.id = ?", (file,),
                ).fetchone()  # fmt: skip
                here = _shape(self._media.path("thumb", photo))
                if here is None and later is not None:
                    later.append(file)
                elif here is None:
                    here = _shape(Path(root, path))
                told = told if here and abs(here / told["shape"] - 1) < 0.02 else None
            checked.append((file, told))
        return checked

    def _take(
        self,
        con: sqlite3.Connection,
        files: list[tuple[int, dict | None]],
        origin: str,
        later: list | None = None,
    ) -> int:
        """Keep what another computer knows of some files. Return of how many."""
        taken, pictures = 0, []
        files = self._check(con, files, later)
        with con:  # all at once: each time that it is written to the disk takes long
            for file, told in files:
                row = con.execute("SELECT state FROM files WHERE id = ?", (file,)).fetchone()
                if not told or not row or row[0] not in (db.PENDING, db.KNOWN):
                    continue
                con.execute("SAVEPOINT one")
                try:
                    if told.get("only"):  # before, as then it would already be known here
                        self._keep_only(con, file, told, str(told.get("from") or origin))
                    pictures += unpack(con, file, told)
                    taken += 1
                except (KeyError, TypeError, ValueError, IndexError) as error:
                    con.execute("ROLLBACK TO one")
                    log.warning("What was told of a photo cannot be used: %s", error)
                con.execute("RELEASE one")
        list(self._writers.map(lambda one: self._media.save(*one), pictures))
        self._known = {} if taken else self._known
        return taken

    @staticmethod
    def _keep_only(con: sqlite3.Connection, file: int, told: dict, origin: str) -> None:
        hashes = [told["hash"]]
        own = con.execute(  # with other labels inside, the file is known here by its own contents
            "SELECT p.id, p.hash FROM files f JOIN photos p ON p.id = f.photo_id"
            " WHERE f.id = ? AND f.state = ? AND p.hash NOTNULL", (file, db.KNOWN),
        ).fetchone()  # fmt: skip
        sync.keep_here(con, origin, hashes)
        if own:
            con.execute(
                "INSERT OR IGNORE INTO kept_here VALUES ('photo', ?, ?)", (own[1].hex(), origin)
            )

    def sending(self) -> list[str]:
        """Return the computers that are bringing now what this one processed."""
        now, pairs = time.monotonic(), self.pairs()
        some = dict(self._told_at)
        return [one for one, at in some.items() if now - at < SENDING and one in pairs]

    def _note_sent(self, computer: str) -> None:
        self._told_at[computer] = time.monotonic()

    def _find_picture(self, computer: str, kind: str, digest: str, box: str = "") -> Path:
        """Return a photo that another computer may see, or a small copy of it."""
        con = self._open()
        try:
            hidden = self._private(con, computer)[0]
            found = None if digest in hidden else self._find_ours(con, digest)
            face = kind == "face" and found and _find_face(con, found[0], box)
        except ValueError:
            raise HTTPException(400) from None
        finally:
            con.close()
        if not found or kind == "face" and not face:
            raise HTTPException(404)
        if kind == "file":
            path = self._media.original(found[0])
        else:
            path = self._media.get(kind, face or found[0], hurry=True)
        if not path:
            raise HTTPException(404)
        return path

    def _find_ours(self, con: sqlite3.Connection, digest: str) -> tuple[int, list] | None:
        """Return a photo of this computer, or one of a disk that is here."""
        if found := stock.list_files(con, digest):
            return found
        some = self.register.find(bytes.fromhex(digest)) if self.plugged else ()
        if any(disk in self.plugged for disk, _ in some):
            row = con.execute("SELECT id FROM photos WHERE hash = ?", (bytes.fromhex(digest),))
            if found := row.fetchone():
                return found[0], []
        return None

    def key_of(self, computer: str) -> str | None:
        """Return the key of a paired computer."""
        return self.pairs().get(computer, {}).get("key")

    def knows(self, path: str) -> bool:
        """Tell whether something is asked with the key of a paired computer."""
        key = path.removeprefix("/compartir/").split("/")[0].encode()
        return any(
            secrets.compare_digest(pair["key"].encode(), key) for pair in self.pairs().values()
        )

    def door(self) -> APIRouter:
        """Return what the computers paired with this one use."""

        def check(key: str, request: Request) -> str:
            for computer, pair in self.pairs().items():
                if secrets.compare_digest(pair["key"].encode(), key.encode()):
                    if request.url.scheme == "https":
                        self._note_safe(key)
                    elif pair.get("safe"):
                        break  # it never asks like this: it is somebody who heard the key
                    return computer
            raise HTTPException(404)

        def gives(computer: str = Depends(check)) -> str:
            self._note_sent(computer)
            return computer

        router = APIRouter(prefix="/compartir/{key}")

        @router.get("/mark")
        def look(
            request: Request,
            watching: bool = False,
            version_: str = "",
            port: int = 0,
            meets: bool = False,
            keeps: bool = False,
            computer: str = Depends(check),
        ) -> dict:
            if meets:
                self._meets.add(computer)
            if keeps:
                self._keeps.add(computer)
            if version_:  # else it only asks for the mark
                self._hear(computer, watching)
                self.versions[computer] = version_[:20]
            if port:
                self._places[computer] = request.client.host, port
            con = self._open()
            try:
                self.said[computer] = "Al día"
                done = con.execute(
                    "SELECT COUNT(DISTINCT photo_id) FROM files WHERE state = ?", (db.DONE,)
                ).fetchone()[0]
                return {
                    "mark": sync.mark(con),
                    "decided": sync.mark(con, decided=True),
                    "done": done,
                    "light": True,
                    "alike": True,
                    "contents": True,
                    "seen": seen.mark(con),
                    "stock": True,
                    # If it changes, there may be others to see, although there are as many
                    "shares": self._mark_shares(con, done),
                    "chosen": self._mark_chosen(con),
                    "hears_stock": True,
                    "meets": True,
                    "keeps": True,
                    "session": self._news.session + sync.identity(con),
                    "deaf": computer in self._deaf,
                    "version": version("facefinder"),
                    "watching": self.showing(),
                    # Only so that nobody hears it
                    "screen": self.screen() if request.url.scheme == "https" else "",
                }
            finally:
                con.close()

        @router.get("/showing")
        def showing(watching: bool, computer: str = Depends(check)) -> bool:
            self._hear(computer, watching)
            return self.showing()

        @router.post("/house")
        def house(
            request: Request,
            members: Annotated[list[dict], Body(max_length=50)],
            parted: Annotated[dict[str, float], Body()],
            page: Annotated[str, Body(max_length=200)] = "",
            folders: Annotated[list | None, Body()] = None,
            keys: Annotated[dict | None, Body()] = None,
            disks: Annotated[dict | None, Body()] = None,
            here: Annotated[list | None, Body(max_length=100)] = None,
            computer: str = Depends(check),
        ) -> dict:
            self._hear_page(computer, page, request.client.host)
            self._hear_folders(computer, folders or [])
            told = self._tell_house(computer)
            is_safe = request.url.scheme == "https"
            self._hear_disks(computer, keys if is_safe else {}, disks or {}, here or [])
            self._hear_house(members, parted)
            return told if is_safe else told | {"keys": {}}

        @router.get("/disk/{disk}")
        def tell_disk(disk: str, _: str = Depends(gives)) -> dict:
            told = self.register.tell(disk)
            if not told:
                raise HTTPException(404)
            return told

        @router.post("/disk")
        def hear_disk(told: Annotated[dict, Body(embed=True)], _: str = Depends(gives)) -> dict:
            try:
                self._hear_disk(told)
            except (KeyError, TypeError, ValueError) as error:
                raise HTTPException(400) from error
            return {}

        @router.post("/hand")
        def hand(
            request: Request,
            address: Annotated[str, Body(embed=True, max_length=200)],
            _: str = Depends(check),
        ) -> dict:
            there = _seen_from_here(address, request.client.host)
            if not there:
                raise HTTPException(400)
            return self.hand(there)

        @router.post("/live")
        def live(
            message: Annotated[dict, Body(embed=True)],
            computer: str = Depends(check),
        ) -> dict:
            name = self.pairs().get(computer, {}).get("name", "Otro ordenador")
            try:
                self.hear_live(computer, name, message)
            except (KeyError, TypeError) as error:
                raise HTTPException(400) from error
            except ValueError as error:
                raise HTTPException(409, str(error)) from None
            return {}

        @router.post("/queue")
        def queue(message: Annotated[dict, Body(embed=True)], _: str = Depends(check)) -> dict:
            try:
                return {"had": self.hear_queue([str(one) for one in message["photos"][:MOST_SENT]])}
            except (KeyError, TypeError, ValueError):
                raise HTTPException(400) from None

        @router.post("/photos")
        def photos(
            files: Annotated[list, Body(embed=True, max_length=AT_ONCE)],
            computer: str = Depends(gives),
        ) -> dict:
            con = self._open()
            try:
                return {"photos": self._pack(con, computer, files[:WHOLE], self._media)}
            finally:
                con.close()

        @router.post("/known")
        def known(
            files: Annotated[list, Body(max_length=AT_ONCE)],
            alike: Annotated[bool, Body()] = False,
            computer: str = Depends(gives),
        ) -> dict:
            con = self._open()
            try:
                return {"photos": self._pack(con, computer, files, alike=alike)}
            finally:
                con.close()

        @router.post("/seen")
        def look_at_seen(
            message: Annotated[dict, Body(embed=True)],
            since: Annotated[float, Body()] = 0,
            computer: str = Depends(check),
        ) -> dict:
            con = self._open()
            try:
                told = seen.write(con, since, self._private(con, computer)[0])
                if seen.read(con, message):
                    self.saw()
                return {"message": told}
            except (KeyError, TypeError, ValueError):
                raise HTTPException(400) from None
            finally:
                con.close()

        @router.post("/may")
        def may(
            files: Annotated[list, Body(embed=True, max_length=AT_ONCE)],
            computer: str = Depends(check),
        ) -> dict:
            con = self._open()
            try:
                ours = self._ours(con, computer)
                return {"may": [ours.may_have(str(path), int(size)) for path, size in files]}
            finally:
                con.close()

        @router.post("/contents")
        def contents(
            files: Annotated[list, Body(embed=True, max_length=READ)],
            computer: str = Depends(gives),
        ) -> dict:
            con = self._open()
            try:
                ours, hidden = self._ours(con, computer), self._private(con, computer)
                found = [
                    self._find_content(
                        con, ours, hidden[0], str(path), int(size), str(digest), str(picture)
                    )
                    for path, size, digest, picture in files
                ]
                return {
                    "photos": [photo and self._label(pack(con, photo), *hidden) for photo in found]
                }
            finally:
                con.close()

        @router.post("/pictures")
        def pictures(
            hashes: Annotated[list, Body(embed=True, max_length=WHOLE)],
            computer: str = Depends(gives),
        ) -> dict:
            con = self._open()
            try:
                private, _uids = sync.find_private(con, self._who(computer))
                found = [self._thumb(con, one) if one not in private else None for one in hashes]
                return {"pictures": found}
            finally:
                con.close()

        @router.get("/picture/{kind}/{digest}")
        def picture(
            kind: Literal["thumb", "preview", "face", "file"],
            digest: str,
            box: str = "",
            computer: str = Depends(check),
        ) -> FileResponse:
            """Give a photo that somebody opens in another computer."""
            return FileResponse(self._find_picture(computer, kind, digest, box))

        @router.get("/piece/{digest}")
        def piece(digest: str, at: int = 0, computer: str = Depends(check)) -> Response:
            """Give a part of a video, to see it there while it goes."""
            path = self._find_picture(computer, "file", digest)
            with path.open("rb") as file:
                file.seek(max(0, at))
                data = file.read(PART)
            said = {"X-Total": str(path.stat().st_size), "X-Plays": str(int(_plays(path)))}
            return Response(data, media_type="application/octet-stream", headers=said)

        @router.get("/errands")
        async def errands(computer: str = Depends(check)) -> dict:
            """Say what is wanted of a computer that cannot be asked, as soon as it is."""
            for _ in range(ERRANDS * 5):
                self._came[computer] = time.monotonic()
                some = self._errands.get(computer, {})
                if wanted := [(t, one.path) for t, one in list(some.items()) if not one.is_asked]:
                    for ticket, _ in wanted:
                        some[ticket].is_asked = True
                    return {"wanted": wanted}
                await asyncio.sleep(0.2)
            return {"wanted": []}

        @router.post("/errand/{ticket}")
        async def errand(
            ticket: str,
            request: Request,
            last: bool = True,
            missing: bool = False,
            total: int = 0,
            plays: bool = False,
            computer: str = Depends(check),
        ) -> None:
            """Take a part of what was wanted."""
            one = self._errands.get(computer, {}).get(ticket)
            if not one:
                raise HTTPException(404)  # nobody waits for it any more
            piece = await request.body()
            if one.to:
                with one.to.open("ab") as target:
                    target.write(piece)
            elif len(one.data) + len(piece) > guard.MOST_KNOWN:
                raise HTTPException(413)
            else:
                one.data += piece
            one.total, one.plays = total, plays
            one.is_missing, one.is_whole = missing, last
            one.news.set()

        @router.get("/stock")
        def list_stock(computer: str = Depends(check)) -> dict:
            con = self._open()
            try:
                shared = stock.list_shared(con, self._private(con, computer)[0])
                return self._tell_folders(con, computer, shared)
            finally:
                con.close()

        @router.post("/stock")
        def hear_stock(
            listed: Annotated[dict, Body(embed=True)], computer: str = Depends(check)
        ) -> dict:
            """Know what a computer that cannot be asked has now."""
            con = self._open()
            try:
                self._take_stock(con, computer, self.pairs()[computer]["name"], listed)
                return {}
            except (KeyError, TypeError, ValueError):
                raise HTTPException(400) from None
            finally:
                con.close()

        @router.post("/stocked")
        def give_stock(
            hashes: Annotated[list, Body(embed=True, max_length=stock.AT_ONCE)],
            computer: str = Depends(gives),
        ) -> dict:
            con = self._open()
            try:
                hidden, told = self._private(con, computer), []
                for digest in map(str, hashes):
                    found = None if digest in hidden[0] else stock.list_files(con, digest)
                    packed = found and self._label(pack(con, found[0]), *hidden)
                    told.append(packed and packed | {"files": found[1]})
                return {"photos": told}
            except ValueError:
                raise HTTPException(400) from None
            finally:
                con.close()

        @router.get("/wanted")
        def wanted(_: str = Depends(check)) -> dict:
            con = self._open()
            try:
                return {"files": [] if self.busy() else list_pending(con)}
            finally:
                con.close()

        @router.post("/given")
        def given(files: Annotated[list, Body(embed=True)], computer: str = Depends(check)) -> dict:
            if self.busy():
                raise HTTPException(409)
            con = self._open()
            try:
                return {"taken": self._take(con, files, computer)}
            finally:
                con.close()

        @router.post("/names")
        def names(
            message: Annotated[dict, Body(embed=True)],
            computer: str = Depends(check),
        ) -> dict:
            con = self._open()
            try:
                with self._names:
                    changes = sync.read_message(con, message, computer=computer)
                    self._news.heard(computer, message)
                    answer = sync.write_message(con, self._who(computer))
                    marks = {"mark": sync.mark(con), "decided": sync.mark(con, decided=True)}
                    answer = self._news.reply(computer, message, answer) | marks
            except sync.SyncError as error:
                raise HTTPException(400, str(error)) from None
            finally:
                con.close()
            self.agreed[computer] = time.time()
            if changes.decided:  # else it already says who each one is
                self.recognise()
            return {"message": answer}

        return router

    def _tell_folders(self, con: sqlite3.Connection, computer: str, shared: list[str]) -> dict:
        """Return some photos with the folder of each one, for those that can choose them."""
        private = db.read_setting(con, sync.PRIVATE, [])
        some = db.read_setting(con, sync.SOME, {})
        used = [
            (one, Path(path).name or path, one in private)
            for one, path in con.execute("SELECT id, path FROM folders WHERE active ORDER BY id")
            if one not in private or computer in some.get(str(one), [])
        ]
        ids = [one for one, *_ in used]
        fixed = stock.find_folders(con, shared, [one for one in ids if one not in self.in_disks])
        every = stock.find_folders(con, shared, ids)
        return {
            "photos": shared,
            "in": [one or other for one, other in zip(fixed, every, strict=True)],
            "folders": used,
            "disks": {one: self.in_disks[one] for one in ids if one in self.in_disks},
        }

    # The disks of the house: see disks.py

    def _hear_disks(self, computer: str, keys: dict, disks: dict, here: list) -> None:
        """Take the keys of the house, and where the disks are, from another computer."""
        con = self._open()
        try:
            vault.add(con, keys or {})
        finally:
            con.close()
        for disk, (_, seen_at, place) in disks.items():
            self.register.saw(disk, str(place)[:60], float(seen_at))
        now = time.time()
        for disk in [one for one, (_, at) in self._disks_at.items() if at == computer]:
            if disk not in here:
                self._disks_at.pop(disk, None)
        for disk in map(str, here):
            self._disks_at[disk] = now, computer
            self.register.saw(disk, computer)

    def _hear_disk(self, told: dict) -> None:
        """Take what another computer knows of a disk."""
        is_new = str(told["id"]) not in self.register.marks()
        self.register.hear(told)
        if is_new:  # what they have in it is asked again, to know that it is there
            self._stocked.clear()

    def _exchange_disks(self, pair: dict, theirs: dict) -> None:
        """Know the same of the disks as another computer."""
        ours = self.register.marks()
        for disk, (told, *_) in theirs.items():
            if told > ours.get(disk, [0])[0]:
                self._hear_disk(self._ask(pair, f"disk/{disk}"))
        for disk, (known, *_) in ours.items():
            if known > theirs.get(disk, [0])[0]:
                self._ask(pair, "disk", {"told": self.register.tell(disk)})

    def computer_with(self, disk: str) -> str:
        """Return the other computer that has a disk now, if it is on."""
        at, computer = self._disks_at.get(disk, (0.0, ""))
        is_there = time.time() - at < register.CONNECTED and self.is_on(computer)
        return computer if is_there else ""

    def _moved(self, con: sqlite3.Connection) -> dict[tuple[str, int], str]:
        """Return the folders of the others that are in a disk: they are there and not in them."""
        return {
            (computer, int(folder)): disk
            for computer, some in db.read_setting(con, HOUSE_DISKS, {}).items()
            for folder, disk in some.items()
        }

    def _is_place_on(self, place: str) -> bool:
        if place.startswith(register.PREFIX):
            return place in self.plugged or bool(self.computer_with(place))
        return self.is_on(place)

    def tell_stock(self, con: sqlite3.Connection) -> dict:
        """Return what is told of our photos when it may be read by the whole house."""
        shared = stock.list_shared(con, sync.find_private(con)[0])
        return self._tell_folders(con, "", shared)

    def keep_stock(self, con: sqlite3.Connection, computer: str, name: str, listed: dict) -> None:
        """Remember what a computer has, and see here what this one has not."""
        theirs = listed["photos"]
        where = listed.get("in") or [0] * len(theirs)
        self.stock.note_held(
            computer, {bytes.fromhex(one): int(i) for one, i in zip(theirs, where, strict=True)}
        )
        names = {
            int(folder): {"name": str(called)[:100], "only": bool(only)}
            for folder, called, only in listed.get("folders", [])
        }
        disks = db.read_setting(con, HOUSE_DISKS, {})
        now = {str(int(one)): str(disk) for one, disk in listed.get("disks", {}).items()}
        if disks.get(computer, {}) != now:
            with con:
                con.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)",
                    (HOUSE_DISKS, json.dumps(disks | {computer: now})),
                )
        cloud.note_names(con, computer, names or {0: {"name": name, "only": False}})
        self._show_house(con, computer)

    def mark_disks(self, con: sqlite3.Connection) -> tuple:
        """Return something that changes when there is anything new to write in the disks."""
        done = con.execute("SELECT COUNT(*) FROM files WHERE state = ?", (db.DONE,)).fetchone()[0]
        names = sync.mark(con) if sync.is_on(con) else ""
        changes = self.register.changes, self.stock.held_at
        return names, self._mark_shares(con, done), changes

    def show_disks(self, con: sqlite3.Connection) -> None:
        """See here the photos of the disks that no computer has, although it was never plugged."""
        pairs = self.pairs()
        mark = self.register.changes, self.shows_house(con), sorted(pairs), register.names(con)
        if mark == self._disks_shown:
            return
        known, whole = register.names(con), True
        left = db.read_setting(con, LEFT, {})
        held = self.list_held()
        for disk in self.register.every():
            is_gone = known.get(disk.id, {}).get("gone", 0) > disk.seen
            there = () if is_gone else self.register.files_of(disk.id)
            some = [one for one in disk.folders if one not in left.get(disk.id, [])]
            theirs = {
                digest: 0 for digest, path, _ in there
                if digest not in held and any(register.is_under(path, one) for one in some)
            }  # fmt: skip
            self.stock.note_held(disk.id, theirs)
            name = known.get(disk.id, {}).get("name") or disk.label or "Disco"
            cloud.note_names(con, disk.id, {0: {"name": name, "only": False}})
            self._show_house(con, disk.id)
            whole = whole and not self.busy()
        self._disks_shown = mark if whole else None

    def _mark_chosen(self, con: sqlite3.Connection) -> str:
        """Return something that changes when the user shares other folders, or uses others."""
        private, some = db.read_setting(con, sync.PRIVATE, []), db.read_setting(con, sync.SOME, {})
        used = con.execute("SELECT id FROM folders WHERE active ORDER BY id").fetchall()
        return sha256(repr((private, some, used)).encode()).hexdigest()[:16]

    def _mark_shares(self, con: sqlite3.Connection, done: int) -> str:
        some = [str(db.read_setting(con, name, usual)) for name, usual in
                ((sync.PRIVATE, []), (sync.SOME, {}))]  # fmt: skip
        out = con.execute("SELECT COUNT(*), TOTAL(LENGTH(path)) FROM ignored").fetchone()
        used = con.execute("SELECT TOTAL(id) FROM folders WHERE active").fetchone()
        used = (*used, sorted(self.in_disks.items())) if self.in_disks else used
        return sha256(repr((done, some, out, used)).encode()).hexdigest()[:16]

    # The photos that only the others have: see cloud.py

    def shows_house(self, con: sqlite3.Connection) -> bool:
        """Tell whether the photos of the other computers are seen here."""
        return db.read_setting(con, HOUSE_PHOTOS, True)

    def look_again(self) -> None:
        """Ask all of them again, as what the user wants to see here has changed."""
        self._stocked.clear()
        self._pictured = 0

    def is_on(self, computer: str) -> bool:
        """Tell whether a computer of the house answers now, and gives its photos."""
        # It is asked for each photo of a page, which may be 50,000: it is not read for each one
        if time.monotonic() - self._safe[0] > FRESH:
            self.pairs()
        return (computer not in self._off or self._comes(computer)) and computer in self._safe[1]

    def find_holders(self, photo: int) -> list[tuple[str, dict]]:
        """Return the computers of the house that have a photo, first those that answer now."""
        con = self._open()
        try:
            row = con.execute("SELECT hash FROM photos WHERE id = ?", (photo,)).fetchone()
        finally:
            con.close()
        pairs = self.pairs()
        some = self._find_places(row[0]) if row and row[0] and pairs else []
        # What is in a disk is asked to whoever has it now
        some = {self.computer_with(one) if one.startswith(register.PREFIX) else one for one in some}
        found = [(one, pairs[one]) for one in some if one in pairs]
        return sorted(found, key=lambda one: not self.is_on(one[0]))

    def _find_places(self, digest: bytes) -> set[str]:
        """Return the computers and the disks where a photo is."""
        con = self._open()
        try:
            moved = self._moved(con)
        finally:
            con.close()
        places = {moved.get(one, one[0]) for one in self.stock.find_held(digest)}
        return places | {disk for disk, _ in self.register.find(digest)}

    def count_known(self, computer: str) -> int:
        """Return how many of the photos of a computer are known here."""
        return self.stock.count_held(computer)

    def is_asking(self) -> bool:
        """Tell whether it is not known yet what some computer that is on has."""
        return any(
            self.is_on(one) and one not in self._stocked and not self.stock.count_held(one)
            for one in self.pairs()
        )  # fmt: skip

    def list_held(self) -> set[bytes]:
        """Return all the photos that the other computers have, by their contents."""
        if not self.stock.exists:
            return set()
        return {digest for one in self.pairs() for digest in self.stock.held_by(one)}

    def count_missing(self) -> dict[str, tuple[int, int]]:
        """Return how many photos each computer has that are not here, and how many only it has.

        Those of a disk of this one that is not plugged in are here.
        """
        if not self.stock.exists:
            return {}
        con = self._open()
        try:
            rows = con.execute("SELECT DISTINCT p.hash FROM album p WHERE p.hash NOTNULL")
            here = {digest for (digest,) in rows}
        finally:
            con.close()
        theirs = {one: self.stock.held_by(one).keys() - here for one in self.pairs()}
        times = Counter(digest for some in theirs.values() for digest in some)
        return {
            one: (len(some), sum(times[digest] == 1 for digest in some))
            for one, some in theirs.items()
        }

    def list_places(self) -> tuple[Callable[[], list[tuple[bytes, str]]], object]:
        """Return how to ask in which places each photo is, and what changes with it."""
        if not self.stock.exists:
            return list, None
        pairs = set(self.pairs())
        mark = sorted(pairs), self.stock.held_at, self.register.changes
        return lambda: self._list_every_place(pairs), mark

    def _list_every_place(self, pairs: set[str]) -> list[tuple[bytes, str]]:
        con = self._open()
        try:
            moved = self._moved(con)
        finally:
            con.close()
        held = [
            (digest, moved.get((one, folder), one))
            for digest, one, folder in self.stock.list_held(pairs)
        ]
        return held + self.register.list_held()

    def place_of(self, con: sqlite3.Connection) -> Callable[[str], str]:
        """Return how to know the place of a folder of the house: a computer, or a disk."""
        moved = self._moved(con)

        def find(path: str) -> str:
            computer, _, number = path.removeprefix(db.HOUSE_FOLDER).partition("/")
            return moved.get((computer, int(number) if number.isdecimal() else 0), computer)

        return find

    def is_near(self, photo: int) -> bool:
        """Tell whether a photo can be brought now, from a computer or from a disk."""
        return any(self.is_on(one) for one, _ in self.find_holders(photo))

    def list_near(self) -> set[str]:
        """Return all the photos that can be brought now, by their contents."""
        if not self.stock.exists:
            return set()
        places = self._list_every_place(set(self.pairs()))
        on = {one: self._is_place_on(one) for one in {place for _, place in places}}
        return {digest.hex() for digest, place in places if on[place]}

    def _near(self, photo: int) -> list[tuple[str, dict]]:
        near = []
        for one, pair in self.find_holders(photo):
            place = self._places.get(one)
            if not pair.get("ip") and place:
                pair |= {"ip": place[0], "port": place[1]}
            if self.is_on(one) and pair.get("ip"):
                near.append((one, pair))
        return near

    def bring_picture(self, kind: str, item: int, to: Path | None = None) -> bytes | None:
        """Bring a copy of a photo or a face, or its own file to a place, if somebody has it."""
        con = self._open()
        try:
            photo, box = item, ""
            if kind == "face":
                row = con.execute(
                    "SELECT photo_id, x, y, w, h FROM faces WHERE id = ?", (item,)
                ).fetchone()
                if not row:
                    return None
                photo, box = row[0], "?box=" + ",".join(map(str, row[1:]))
            row = con.execute("SELECT hash FROM photos WHERE id = ?", (photo,)).fetchone()
        finally:
            con.close()
        for computer, pair in self._near(photo):
            try:
                return self._bring_file(computer, pair, f"picture/{kind}/{row[0].hex()}{box}", to)
            except (ShareError, ConnectionError):
                continue
        return None

    def _show_house(self, con: sqlite3.Connection, computer: str) -> None:
        """Leave here what another one has, to find it and see it from this one."""

        def keep(con: sqlite3.Connection, file: int, told: dict) -> None:
            if told.get("only"):  # before, as then it would already be known here
                self._keep_only(con, file, told, str(told.get("from") or computer))
            unpack(con, file, told)

        if self.shows_house(con):
            new = cloud.update(con, self.stock, computer, keep, lambda: not self.busy())
            if new:
                log.info("%d photos of another computer can be seen here", new)
                if sync.is_on(con):
                    sync.name_faces(con)
                self.recognise()

    def _thumb(self, con: sqlite3.Connection, digest: str) -> str | None:
        row = con.execute("SELECT id FROM photos WHERE hash = ?", (bytes.fromhex(digest),))
        photo = row.fetchone()
        return photo and _text(_read(self._media.path("thumb", photo[0])))

    # The television, which only one of them has at a time

    def _list_folders(self, con: sqlite3.Connection) -> list:
        """Return the folders that are shared, to choose them from any computer."""
        private = db.read_setting(con, sync.PRIVATE, [])
        rows = con.execute("SELECT id, path FROM folders WHERE active ORDER BY id")
        return [[one, Path(path).name or path] for one, path in rows if one not in private]

    def folders(self) -> dict[str, tuple[str, list]]:
        """Return the name of each of the other computers, and the folders that it shares."""
        pairs = self.pairs()
        return {
            computer: (pairs[computer]["name"], some)
            for computer, some in list(self._folders.items())
            if computer in pairs and some
        }

    def _hear_folders(self, computer: str, told: list) -> None:
        self._folders[computer] = [[int(one), str(name)[:100]] for one, name in told[:50]]

    def _hear_page(self, computer: str, page: str, ip: str) -> None:
        if there := _seen_from_here(page, ip):
            self._pages[computer] = there

    def televisions(self) -> list[str]:
        """Return the pages for the television of the others, which can have photos for its disk."""
        return [page for computer, page in list(self._pages.items()) if computer in self.pairs()]

    def _hear(self, computer: str, watching: bool) -> None:
        if watching:
            self._shown[computer] = time.monotonic()
        else:
            self._shown.pop(computer, None)

    def elsewhere(self) -> tuple[str, str] | None:
        """Return the id and the name of the computer whose photos a television is showing."""
        now = time.monotonic()
        some = [one for one, at in list(self._shown.items()) if now - at < 3 * EVERY]
        if not some or self.showing():
            return None
        pair = self.pairs().get(some[0])
        return (some[0], pair["name"]) if pair else None

    def find_screen(self, computer: str) -> tuple[str, str] | None:
        """Return where a paired computer is and the key to see what is on its television."""
        pair, key = self.pairs().get(computer), self._screens.get(computer)
        if not pair or not key:
            return None
        place = self._places.get(computer, (pair.get("ip", ""), 0))
        return (pair.get("ip") or place[0], key) if pair.get("ip") or place[0] else None

    def tell(self, computer: str, path: str, message: dict) -> dict:
        """Tell something to the computer that has the television."""
        pair = self.pairs().get(computer)
        if not pair:
            raise ConnectionError
        if not pair.get("ip"):  # it is the other one that calls
            place = self._places.get(computer)
            if not place:
                raise ConnectionError
            pair |= dict(zip(("ip", "port"), place, strict=True))
        return self._ask(pair, path, {"message": message})

    def take(self, address: str) -> dict:
        """Have the television show the photos of this computer, and not those of the others.

        Return what was told by the one that had it.
        """
        now = self.elsewhere()
        told = {}
        for computer, pair in self.pairs().items():
            if not pair.get("ip"):  # it is the other one that calls
                place = self._places.get(computer, ("", 0))
                pair |= dict(zip(("ip", "port"), place, strict=True))
            try:
                if not pair["ip"]:
                    raise ConnectionError
                said = self._ask(pair, "hand", {"address": address})
            except (ConnectionError, ShareError) as error:
                if now and now[0] == computer:
                    raise ShareError(str(error) or f"{pair['name']} no contesta") from None
                continue
            if now and now[0] == computer:
                told = said
        self._shown.clear()
        return told

    # What we ask

    def _ask(self, pair: dict, path: str, body: dict | None = None) -> dict:
        """Ask a paired computer, that has to prove that it is the one: see safe.py."""
        key, port = pair["key"], pair.get("port", 8123)
        if not pair.get("safe") and self._is_old(pair["ip"], port):
            return self._send(_DIRECT, f"http://{pair['ip']}:{port}/compartir/{key}/{path}", body)
        if self._me is None:
            con = self._open()
            self._me = db.library(con) or "first"
            con.close()
        way = safe.opener(self._me, key)
        url = f"https://{pair['ip']}:{port + 1}/compartir/{key}/{path}"
        answer = self._send(way, url, body)
        self._note_safe(key)
        return answer

    def _is_old(self, ip: str, port: int) -> bool:
        """Tell whether a computer has a version that cannot talk without being heard."""
        until = self._old.get((ip, port), 0)
        if until < time.monotonic():
            try:
                socket.create_connection((ip, port + 1), timeout=3).close()
                self._old.pop((ip, port), None)
                return False
            except OSError:
                self._old[ip, port] = time.monotonic() + SEARCH
        return True

    def _note_safe(self, key: str) -> None:
        """From the first time on, that computer is never told anything in another way."""
        some = [one for one, pair in self.pairs().items() if pair["key"] == key]
        if some and not self.pairs()[some[0]].get("safe"):
            self._change(lambda pairs: pairs.get(some[0], {}).update(safe=True))

    def _send(self, way: urllib.request.OpenerDirector, url: str, body: dict | None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
        try:
            with way.open(request, timeout=PATIENCE if data else 10) as answer:
                said = answer.read(guard.MOST_KNOWN + 1)
            if len(said) > guard.MOST_KNOWN:
                raise ConnectionError
            return json.loads(said)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise ShareError(OLD) from None
            try:
                said = json.load(error)["detail"]
            except (ValueError, KeyError, TypeError):
                said = ""
            raise ShareError(str(said) or "Ahora está ocupado") from None
        except (OSError, ValueError) as error:
            raise ConnectionError(str(error)) from None

    # Some computers can ask others and not be asked, as Windows closes the door to what comes from
    # outside. Then what is wanted of them is left written, and they come for it and bring it

    def _bring_file(
        self, computer: str, pair: dict, path: str, to: Path | None = None
    ) -> bytes | None:
        """Ask for a file or, if there is no way to get there, have that computer bring it."""
        found = self._bring_with_size(computer, pair, path, to)
        return found.data

    def bring_piece(self, photo: int, at: int) -> Piece | None:
        """Bring a part of the file of a photo or video, if somebody has it."""
        con = self._open()
        try:
            row = con.execute("SELECT hash FROM photos WHERE id = ?", (photo,)).fetchone()
        finally:
            con.close()
        for computer, pair in self._near(photo) if row and row[0] else ():
            with contextlib.suppress(ShareError, ConnectionError):
                return self._bring_with_size(computer, pair, f"piece/{row[0].hex()}?at={at}")
        return None

    def _bring_with_size(
        self, computer: str, pair: dict, path: str, to: Path | None = None
    ) -> Piece:
        if computer not in self._deaf or not self._comes(computer):
            try:
                socket.create_connection((pair["ip"], pair.get("port", 8123) + 1), 3).close()
                return self._get(pair, path, to)
            except OSError as error:
                log.info("%s has to bring it: %s", pair["name"], error)
                self._deaf.add(computer)
        if not self._comes(computer):
            raise ConnectionError
        if to:
            to.unlink(missing_ok=True)  # half of it, if it was cut
        ticket, errand = secrets.token_urlsafe(12), Errand(path, to)
        self._errands.setdefault(computer, {})[ticket] = errand
        try:
            while errand.news.wait(BROUGHT):  # each time that a part comes
                errand.news.clear()
                if errand.is_missing:
                    raise ShareError(OLD)
                if errand.is_whole:
                    return Piece(b"" if to else bytes(errand.data), errand.total, errand.plays)
                self._note_arrived(path, len(errand.data), errand.total)
        finally:
            self._errands[computer].pop(ticket, None)
            self.arrived.pop(path, None)
        raise ConnectionError

    def _note_arrived(self, path: str, done: int, total: int) -> None:
        self.arrived[path] = done / total if total else 0.0

    def share_of(self, kind: str, photo: int) -> float:
        """Return how much has come of a picture that is being brought now."""
        con = self._open()
        try:
            row = con.execute("SELECT hash FROM photos WHERE id = ?", (photo,)).fetchone()
        finally:
            con.close()
        return self.arrived.get(f"picture/{kind}/{row[0].hex()}", 0.0) if row and row[0] else 0.0

    def _comes(self, computer: str) -> bool:
        """Tell whether a computer is coming to see what is wanted of it."""
        return time.monotonic() - self._came.get(computer, -COMES) < COMES

    def _run_errands(self, computer: str) -> None:
        """See all the time what another computer wants from this one, and take it there."""
        while pair := self.pairs().get(computer):
            if place := self._places.get(computer):
                pair |= dict(zip(("ip", "port"), place, strict=True))
            if computer in self._off or not pair.get("safe") or not pair.get("ip"):
                time.sleep(LOOK)
                continue
            try:
                for ticket, path in self._ask(pair, "errands")["wanted"]:
                    self._take_to(computer, pair, ticket, path)
            except ShareError:  # its version does not know this
                time.sleep(SEARCH)
            except (ConnectionError, OSError, KeyError, TypeError, ValueError):
                time.sleep(LOOK)
        self._runners.discard(computer)

    def _take_to(self, computer: str, pair: dict, ticket: str, path: str) -> None:
        """Take a photo to who has asked for it, in parts, as a video may be very long."""
        part = re.fullmatch(r"piece/([0-9a-f]{64})\?at=(\d{1,15})", str(path))
        asked = re.fullmatch(
            r"picture/(thumb|preview|face|file)/([0-9a-f]{64})(?:\?box=([\d.,-]{1,80}))?", str(path)
        )
        found = None
        if asked:
            with contextlib.suppress(HTTPException):
                found = self._find_picture(computer, asked[1], asked[2], asked[3] or "")
        if part:
            with contextlib.suppress(HTTPException):
                found = self._find_picture(computer, "file", part[1])
        way = safe.opener(self._me, pair["key"])
        url = f"https://{pair['ip']}:{pair.get('port', 8123) + 1}/compartir/{pair['key']}/errand/"
        url += urllib.parse.quote(str(ticket), "")
        size = found.stat().st_size if found else 0
        total, plays = size, bool(part and found) and _plays(found)
        with found.open("rb") if found else contextlib.nullcontext() as file:
            sent, more = 0, True
            if part and file:
                file.seek(int(part[2]))
                size = 0  # only one part of it
            while more:
                piece = file.read(PART) if file else b""
                sent += len(piece)
                more = bool(piece) and sent < size
                how = f"?last={int(not more)}&missing={int(not found)}&total={total}"
                how += f"&plays={int(plays)}"
                kind = {"Content-Type": "application/octet-stream"}
                request = urllib.request.Request(url + how, piece, kind)
                way.open(request, timeout=60).close()

    def _get(self, pair: dict, path: str, to: Path | None = None) -> Piece:
        """Ask for a file. It only goes to who can talk without being heard."""
        if not pair.get("safe"):
            raise ConnectionError
        if self._me is None:
            self._ask(pair, "mark")
        url = f"https://{pair['ip']}:{pair.get('port', 8123) + 1}/compartir/{pair['key']}/{path}"
        try:
            with safe.opener(self._me, pair["key"]).open(url, timeout=30) as answer:
                plays = answer.headers.get("X-Plays") == "1"
                long = int(answer.headers.get("Content-Length") or 0)
                total = int(answer.headers.get("X-Total") or long)
                if to:
                    with to.open("wb") as target:
                        shutil.copyfileobj(answer, target, 1 << 20)
                    return Piece(b"", total, plays)
                data = bytearray()
                while (piece := answer.read(1 << 16)) and len(data) < guard.MOST_KNOWN:
                    data += piece
                    self._note_arrived(path, len(data), long)
                return Piece(bytes(data), total, plays)
        except urllib.error.HTTPError as error:
            raise ShareError(OLD) from error
        except OSError as error:
            raise ConnectionError(str(error)) from None
        finally:
            self.arrived.pop(path, None)

    def _reach(self, computer: str, pair: dict) -> bool:
        """Tell whether a computer answers, looking for it if it has another address."""
        tried = {(pair.get("ip"), pair.get("port"))}
        for find in (None, self._places.get, self._search):  # where it was, or called from, or is
            if find:
                found = find(computer)
                if not found or found in tried:
                    continue
                tried.add(found)
                place = dict(zip(("ip", "port"), found, strict=True))
                pair |= place
            try:
                here = f"watching={int(self.showing())}&version_={version('facefinder')}"
                pair |= self._ask(pair, f"mark?{here}&port={self.port}&meets=1&keeps=1")
                if pair.get("keeps"):
                    self._keeps.add(computer)
                self.versions[computer] = str(pair.get("version", ""))[:20]
                self._hear(computer, bool(pair.get("watching")))
                self._screens[computer] = str(pair.get("screen", ""))[:40]
                if find:
                    self._change(lambda pairs, p=place: pairs.get(computer, {}).update(p))
                self._deaf.discard(computer)
                self._note_leads(computer, pair)
                return True
            except ConnectionError as error:
                if computer not in self._off:  # it is said once
                    log.warning("%s does not answer in %s: %s", pair["name"], pair.get("ip"), error)
        if self._comes(computer) or computer in self._places:
            self._deaf.add(computer)
        return False

    def _note_leads(self, computer: str, pair: dict) -> None:
        """Remember whether another computer said that it cannot ask this one."""
        (self._leads.add if pair.get("deaf") else self._leads.discard)(computer)

    def _search(self, computer: str) -> tuple[str, int] | None:
        """Return where a computer is in the network. One search is for all of them."""
        if time.monotonic() - self._looked >= SEARCH:
            self._looked = time.monotonic()
            self._found = self._look()
        return self._found.get(computer)

    def bring(self, con: sqlite3.Connection, stop: threading.Event, step: Callable) -> int:
        """Bring what the others already processed of our pending files. Return how many."""
        brought = self._bring_stock(con, stop, step)
        self.is_alone = bool(self.pairs())
        try:
            for computer, pair in self.pairs().items():
                try:
                    if self._reach(computer, pair) if pair["calls"] else self._call(computer, pair):
                        self.is_alone = False
                        brought += self._bring(con, computer, pair, stop, step)
                except (ShareError, ConnectionError) as error:
                    self.said[computer] = str(error) or "Se ha cortado. Vuelve a probar solo"
        finally:
            self.going = None
        return brought

    def _bring_stock(self, con: sqlite3.Connection, stop: threading.Event, step: Callable) -> int:
        """Use what was told before of the photos that have come. Return of how many."""
        if not self.stock.exists:
            return 0
        known = Known(con, self.stock.list_files())
        pending = list_pending(con)
        self.going = Progress("los otros", True)
        brought = 0
        for first in range(0, len(pending), WHOLE):  # by their names and sizes, which is at once
            if stop.is_set():
                return brought
            some = pending[first : first + WHOLE]
            found = [(file, photo) for file, *what in some if (photo := known.find(*what))]
            told = self.stock.read([photo for _, photo in found])
            brought += self._take(
                con, [(f, one) for (f, _), one in zip(found, told, strict=True)], ""
            )
            self.going.step(first + len(some), len(pending))
            step(con)
        roots = dict(con.execute("SELECT f.id, d.path FROM files f JOIN folders d"
                                 " ON d.id = f.folder_id WHERE f.state IN (?, ?)",
                                 (db.PENDING, db.KNOWN)))  # fmt: skip
        left = [file for file in list_pending(con) if known.has_size(file[2])]
        for first in range(0, len(left), READ):  # with another name, they have to be read
            if stop.is_set():
                break
            some = left[first : first + READ]
            read = [self._read_content(Path(roots[file], path)) for file, path, _ in some]
            told = self.stock.read([bytes.fromhex(one[1]) if one else None for one in read])
            brought += self._take(con, [(f[0], one) for f, one in zip(some, told, strict=True)], "")
            self.going.step(first + len(some), len(left), reading=True)
            step(con)
        return brought

    def _hide_unshared(self, con: sqlite3.Connection, computer: str, pair: dict) -> None:
        """Stop seeing here what another one does not share any more.

        It does not wait for its turn nor for the work of this computer, as what is new does.
        """
        chosen = pair.get("chosen")
        if not chosen or chosen == self._chosen.get(computer) or not pair.get("stock"):
            return
        pair["listed"] = listed = self._ask(pair, "stock")
        self._take_stock(con, computer, pair["name"], listed)
        self._chosen[computer] = chosen
        self._stocked.pop(computer, None)  # there may be new ones too

    def _take_stock(self, con: sqlite3.Connection, computer: str, name: str, listed: dict) -> None:
        """See here only what another one says that it has, of what is already known of it."""
        theirs = {bytes.fromhex(one) for one in listed["photos"]}
        if self.stock.exists and self.stock.held_by(computer).keys() != theirs:
            self.keep_stock(con, computer, name, listed)
            self._disks_shown = None  # some may be in a disk of the house too
            self.show_disks(con)

    def _give_stock(self, con: sqlite3.Connection, computer: str, pair: dict) -> None:
        """Say what is shared now to a computer that cannot ask for it."""
        if not pair.get("deaf") or not pair.get("hears_stock"):
            return
        done = con.execute(
            "SELECT COUNT(DISTINCT photo_id) FROM files WHERE state = ?", (db.DONE,)
        ).fetchone()[0]
        chosen, shares = self._mark_chosen(con), self._mark_shares(con, done)
        *before, at = self._gave.get(computer, ("", "", 0.0))
        is_recent = time.monotonic() - at < STOCK_EVERY
        if before == [chosen, shares] or before[0] == chosen and is_recent:
            return
        shared = stock.list_shared(con, self._private(con, computer)[0])
        self._ask(pair, "stock", {"listed": self._tell_folders(con, computer, shared)})
        self._gave[computer] = chosen, shares, time.monotonic()

    def _stock_up(self, con: sqlite3.Connection, computer: str, pair: dict) -> None:
        """Keep what another one has processed, for when its photos come here."""
        before, at = self._stocked.get(computer, (-1, 0.0))
        now = pair.get("shares", pair["done"])
        if not pair.get("stock") or now == before or self.busy():
            return
        if at and time.monotonic() - at < STOCK_EVERY:
            return
        listed = pair.pop("listed", None) or self._ask(pair, "stock")
        theirs = listed["photos"]
        here = [row[0].hex() for row in con.execute(
            "SELECT p.hash FROM photos p WHERE p.hash NOTNULL AND EXISTS ("
            "SELECT 1 FROM files WHERE photo_id = p.id AND state = ?)", (db.DONE,))]  # fmt: skip

        def ask(hashes: list[str]) -> list[dict | None]:
            told = self._ask(pair, "stocked", {"hashes": hashes})["photos"]
            return [one | {"from": computer} if one and one.get("only") else one for one in told]

        self.said[computer] = "Guardando lo que ha procesado"

        def going(done: int, total: int) -> None:
            self.coming[computer] = done, total

        try:
            self.stock.fill(here, theirs, ask, lambda: not self.busy(), going)
        finally:
            self.coming.pop(computer, None)
        self.keep_stock(con, computer, pair["name"], listed)
        self.register.note_heard(computer, time.time())
        if not self.busy():  # else it goes on the next time
            self._stocked[computer] = now, time.monotonic()
        self.said[computer] = "Al día"

    def _bring(self, con, computer: str, pair: dict, stop: threading.Event, step: Callable) -> int:
        pending = list_pending(con)
        brought = done = 0
        calls = pair["calls"]
        self.going = Progress(pair["name"], bool(pair.get("contents")))
        path = "known" if pair.get("light") else "photos"
        batches = [pending[i : i + WHOLE] for i in range(0, len(pending), WHOLE)]
        later: list[int] = []  # what has to be opened, which is left for the end

        def ask(some: list) -> list:
            body = {"files": [file[1:] for file in some], "alike": True}
            return self._ask(pair, path, body)["photos"]

        with ThreadPoolExecutor(AHEAD) as pool:
            asked = deque()
            left = iter(batches)
            asked.extend((some, pool.submit(ask, some)) for some in islice(left, AHEAD))
            while asked and not stop.is_set():
                some, answer = asked.popleft()
                self.going.step(done, len(pending))
                told = answer.result()
                asked.extend((some, pool.submit(ask, some)) for some in islice(left, 1))
                brought += self._take(
                    con, [(f[0], one) for f, one in zip(some, told, strict=True)], computer, later
                )
                done += len(some)
                step(con)
            for _, answer in asked:
                answer.cancel()
        opened = set(later)
        left = [file for file in pending if file[0] in opened]
        for first in range(0, len(left), WHOLE):
            if stop.is_set():
                break
            some = left[first : first + WHOLE]
            told = ask(some)
            brought += self._take(
                con, [(f[0], one) for f, one in zip(some, told, strict=True)], computer
            )
            self.going.step(first + len(some), len(left), opening=True)
            step(con)
        if pair.get("contents"):
            brought += self._bring_contents(con, computer, pair, stop, step)
        if calls:
            self._exchange(con, computer, pair)
        if not stop.is_set():  # else what is left was never asked for
            self._tried[computer] = len(list_pending(con)), pair["done"], time.monotonic()
            self._looked_for[computer] = progress(con)[db.PENDING]
        return brought

    def _bring_contents(
        self,
        con: sqlite3.Connection,
        computer: str,
        pair: dict,
        stop: threading.Event,
        step: Callable,
    ) -> int:
        """Bring also what the other one has with another name, in another folder or labelled."""
        left = []
        pending = list_pending(con)
        for first in range(0, len(pending), AT_ONCE):
            some = pending[first : first + AT_ONCE]
            may = self._ask(pair, "may", {"files": [file[1:] for file in some]})["may"]
            left += [file for file, one in zip(some, may, strict=True) if one]
        roots = {
            file: Path(root)
            for file, root in con.execute(
                "SELECT f.id, d.path FROM files f JOIN folders d ON d.id = f.folder_id"
                " WHERE f.state IN (?, ?)", (db.PENDING, db.KNOWN),
            )
        }  # fmt: skip
        brought = 0
        with ThreadPoolExecutor(2) as pool:  # more only make a hard disk slower
            for first in range(0, len(left), READ):
                if stop.is_set():
                    break
                self.going.step(first, len(left), reading=True)
                some = [file for file in left[first : first + READ] if file[0] in roots]
                read = list(pool.map(lambda f: self._read_content(roots[f[0]] / f[1]), some))
                there = [(file, one) for file, one in zip(some, read, strict=True) if one]
                files = [[file[1], *one] for file, one in there]
                told = self._ask(pair, "contents", {"files": files})["photos"]
                brought += self._take(
                    con,
                    [(file[0], one) for (file, _), one in zip(there, told, strict=True)],
                    computer,
                )
                step(con)
        return brought

    def _call(self, computer: str, pair: dict) -> bool:
        """Tell whether a computer that usually is the one that calls answers now."""
        if place := self._places.get(computer):
            pair |= dict(zip(("ip", "port"), place, strict=True))
            with contextlib.suppress(ConnectionError, ShareError):
                pair |= self._ask(pair, "mark?keeps=1")
                if pair.get("keeps"):
                    self._keeps.add(computer)
                self._screens[computer] = str(pair.get("screen", ""))[:40]
                self._note_leads(computer, pair)
                return True
        return False

    def has_looked(self, pending: int) -> bool:
        """Tell whether all those that answer were already asked for what is not processed."""
        return all(
            computer in self._off or self._looked_for.get(computer) == pending
            for computer in self.pairs()
        )

    def is_off(self, computer: str) -> bool:
        """Tell whether it did not answer the last time."""
        return computer in self._off

    def count_off(self) -> int:
        """Return how many did not answer the last time, without asking anybody."""
        return len(self._off)

    def list_off(self) -> list[str]:
        """Return the names of the computers of the house that do not answer now."""
        return [pair["name"] for computer, pair in self.pairs().items() if computer in self._off]

    def _has_news(self, con: sqlite3.Connection, computer: str, pair: dict) -> bool:
        """Tell whether the other one may have processed something of what is pending here."""
        pending = len(list_pending(con))
        before, done, at = self._tried.get(computer, (0, -1, 0.0))
        # While the other one processes there is always something new, and all is asked again
        news = pending > before or done != pair["done"] and time.monotonic() - at > AGAIN
        return bool(pending and news) and (not self.busy() or self.waits())

    def _tell_seen(self, con: sqlite3.Connection, computer: str, pair: dict) -> None:
        """Have the same photos as seen in both."""
        if "seen" not in pair:
            return  # an older version
        ours, theirs, at = self._seen.get(computer, ([], [], 0.0))
        if [seen.mark(con), pair["seen"]] == [ours, theirs]:
            return
        now = time.time()
        message = seen.write(con, at, self._private(con, computer)[0])
        answer = self._ask(pair, "seen", {"message": message, "since": at})["message"]
        if seen.read(con, answer):
            self.saw()
        # A bit before, as their clocks may differ. It is known again how they are the next time
        there = self._ask(pair, "mark")["seen"]
        self._seen[computer] = seen.mark(con), there, now - OVERLAP

    def _give(self, con: sqlite3.Connection, computer: str, pair: dict) -> None:
        """Tell the other one what it has not processed yet."""
        key = pair["key"]
        ours, asked = self._ours(con, computer), self._ask(pair, "wanted")["files"]
        hidden = self._private(con, computer)
        wanted = [(file, photo) for file, path, size in asked if (photo := ours.find(path, size))]
        labelled = [
            (file, photo)
            for file, path, size in asked
            if pair.get("alike") and not ours.find(path, size)
            and (photo := ours.find_alike(path, size))
        ]  # fmt: skip
        for first in range(0, len(wanted), WHOLE):
            some = wanted[first : first + WHOLE]
            media = None if pair.get("light") else self._media
            told = [[file, self._label(pack(con, photo, media), *hidden)] for file, photo in some]
            self._note_sent(computer)
            self._ask(pair, "given", {"files": told})
        # What does not fit there would be told again and again
        labelled = [one for one in labelled if one[0] not in self._told.setdefault(key, set())]
        for first in range(0, len(labelled), WHOLE):
            some = labelled[first : first + WHOLE]
            told = [
                [file, self._label(self._pack_alike(con, photo), *hidden)] for file, photo in some
            ]
            self._ask(pair, "given", {"files": told})
            self._told[key].update(file for file, _ in some)

    def _fetch_pictures(self, con: sqlite3.Connection, computer: str, pair: dict) -> None:
        """Bring the small copies of the photos, so that they need not be made one by one.

        Without them everything works, but each photo has to be opened the first time it is seen.
        """
        done = con.execute("SELECT MAX(id) FROM photos WHERE hash NOTNULL").fetchone()[0] or 0
        if done <= self._pictured:
            return
        rows = con.execute(
            "SELECT id, hash FROM photos p WHERE hash NOTNULL AND id > ?1 AND (?2 OR EXISTS ("
            " SELECT 1 FROM files WHERE photo_id = p.id AND state != ?3))"
            " ORDER BY year DESC, id",
            (self._pictured, db.read_setting(con, HOUSE_THUMBS, False), db.HOUSE),
        ).fetchall()
        missing = [row for row in rows if not self._media.path("thumb", row[0]).exists()]
        for first in range(0, len(missing), WHOLE):
            if self.busy():
                return  # it goes on later
            some = missing[first : first + WHOLE]
            told = self._ask(pair, "pictures", {"hashes": [digest.hex() for _, digest in some]})
            pictures = [
                ("thumb", photo, b64decode(one))
                for (photo, _), one in zip(some, told["pictures"], strict=True)
                if one
            ]
            list(self._writers.map(lambda one: self._media.save(*one), pictures))
            left = len(missing) - first - len(some)
            self.said[computer] = f"Al día. Faltan {left} miniaturas" if left else "Al día"
        self._pictured = done

    def _exchange(self, con: sqlite3.Connection, computer: str, pair: dict) -> bool:
        """Tell each other the names and the corrections, if there is anything new.

        If something else came meanwhile, from the user or from a third computer, what is noted is
        how it was before. So it is seen as different, and it is told in the next round.
        """
        with self._names:
            marks = sync.mark(con), pair["mark"]
            if self._last.get(computer) == marks:
                self.agreed[computer] = time.time()
                return False
            decided = sync.mark(con, decided=True), pair.get("decided", pair["mark"])
            at, before = self._decided.get(computer, (-CALM, None))
            if before == decided and time.monotonic() - at < CALM:
                return False
            message = sync.write_message(con, self._who(computer))
            ours, decided_here = sync.mark(con), sync.mark(con, decided=True)
            message, asked = self._news.ask(computer, str(pair.get("session", "")), message)
        answer = self._ask(pair, "names", {"message": message})["message"]
        now = answer if "mark" in answer else self._ask(pair, "mark")  # an older version
        with self._names:
            alone = sync.mark(con) == ours
            changes = sync.read_message(con, answer, computer=computer)
            self._news.answered(asked, answer)
            pair["mark"] = now["mark"]
            if alone and not sync.is_behind(con):  # all that there is of new came from there
                ours, decided_here = sync.mark(con), sync.mark(con, decided=True)
            self._last[computer] = ours, pair["mark"]
            self.agreed[computer] = time.time()
            decided = decided_here, now.get("decided", now["mark"])
            self._decided[computer] = time.monotonic(), decided
        return changes.decided

    def round(self) -> None:
        """Bring everybody up to date once."""
        con = self._open()
        try:
            others = [*self.pairs(), *self.register.marks()]
            cloud.leave(con, others if self.shows_house(con) else [])
        finally:
            con.close()
        for computer, pair in self.pairs().items():
            con = self._open()
            try:
                # It only looks for what the other one may have, unless that one cannot ask
                if not pair["calls"] and computer not in self._leads:
                    # The other one may not find this one: then it is told where it is
                    if not self._call(computer, pair) and not self._reach(computer, pair):
                        if self._comes(computer):  # it does its part from there
                            self._off.discard(computer)
                            continue
                        self._off.add(computer)
                        self.said[computer] = FAR
                        continue
                    self._off.discard(computer)
                    self.said[computer] = "Al día"
                    self._hide_unshared(con, computer, pair)
                    if list_pending(con) and self._has_news(con, computer, pair):
                        self.share()
                    else:
                        self._stock_up(con, computer, pair)
                    continue
                if not self._reach(computer, pair):
                    if self._comes(computer):
                        self._off.discard(computer)
                        continue
                    self._off.add(computer)
                    self.said[computer] = FAR
                    continue
                self._off.discard(computer)
                self._hide_unshared(con, computer, pair)
                self._give_stock(con, computer, pair)
                if pair.get("meets"):
                    self._meets.add(computer)
                    told = self._ask(pair, "house", self._tell_house(computer))
                    self._hear_house(told["members"], told["parted"])
                    self._hear_page(computer, str(told.get("page", "")), pair["ip"])
                    self._hear_folders(computer, told.get("folders", []))
                    if "disks" in told:
                        self._hear_disks(computer, told["keys"], told["disks"], told["here"])
                        self._exchange_disks(pair, told["disks"])
                if self._has_news(con, computer, pair):
                    self.share()  # it is long, so it goes with the rest of the work
                    continue
                if self._exchange(con, computer, pair):
                    self.recognise()
                self._tell_seen(con, computer, pair)
                self._give(con, computer, pair)
                self.said[computer] = "Al día"
                if pair.get("light") and not self.busy():
                    self._fetch_pictures(con, computer, pair)
                self._stock_up(con, computer, pair)
            except (ShareError, sync.SyncError) as error:
                self.said[computer] = str(error)
            except ConnectionError:
                self.said[computer] = "Se ha cortado. Vuelve a probar solo"
            except Exception:
                log.exception("It could not be shared")
                self.said[computer] = "No se ha podido. Vuelve a probar solo"
            finally:
                con.close()
        self._go_alone()

    def _go_alone(self) -> None:
        """If nobody answers, use what they had told of the photos that have come: see recall.py."""
        pairs = self.pairs()
        if not pairs or not set(pairs) <= self._off:
            return
        con = self._open()
        try:
            pending = progress(con)[db.PENDING]
        finally:
            con.close()
        if pending > self._waited:  # only once for the same ones, as the user may have paused it
            self.share()
        self._waited = pending

    def start(self) -> None:
        """Go on by itself while the program is open."""

        def work() -> None:
            while True:
                self.round()
                time.sleep(EVERY)

        def watch() -> None:
            while True:
                for computer in self.pairs().keys() - self._runners:
                    self._runners.add(computer)
                    threading.Thread(
                        target=self._run_errands, args=(computer,), daemon=True
                    ).start()
                self.look_at_televisions()
                time.sleep(LOOK)

        threading.Thread(target=work, daemon=True).start()
        threading.Thread(target=watch, daemon=True).start()

    def look_at_televisions(self) -> None:
        """Ask who has the television. It cannot wait for a round, that may take many minutes."""
        for computer, pair in self.pairs().items():
            if pair["calls"] and computer not in self._off:
                with contextlib.suppress(ShareError, ConnectionError):  # an older one: in its round
                    here = f"showing?watching={int(self.showing())}"
                    self._hear(computer, bool(self._ask(pair, here)))


@lru_cache(64)
def _plays(path: Path) -> bool:
    try:
        return plays_anywhere(path)
    except (OSError, ValueError, LookupError):  # it is damaged, or has no picture
        return False


def _seen_from_here(page: str, ip: str) -> str:
    """Return the page for the television of a computer, only if it is really of that one."""
    found = re.fullmatch(r"http://[\w.-]+(:\d+/[\w-]+/tv)", page)
    return f"http://{ip}{found[1]}" if found else ""


def _find_face(con: sqlite3.Connection, photo: int, box: str) -> int | None:
    """Return the face that is in a place of a photo."""
    x, y, w, h = map(int, box.split(","))
    row = con.execute(
        "SELECT id FROM faces WHERE photo_id = ? AND w > 0"
        " ORDER BY ABS(x - ?) + ABS(y - ?) + ABS(w - ?) + ABS(h - ?) LIMIT 1", (photo, x, y, w, h),
    ).fetchone()  # fmt: skip
    return row and row[0]


MOST_SENT = 500  # photos put in the queue of another computer at once
OLD = "Ese ordenador ya no comparte con este"  # or its version does not know it yet
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
