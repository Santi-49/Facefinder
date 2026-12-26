"""Two computers of the house that share everything they know of their photos.

They are paired once. From then on, what one of them processed is not processed again in the other,
and whatever the user changes in one reaches the other. The photos themselves never travel: each
computer shows those that it can open. What is only in a folder that the user keeps for this
computer is never told to the others.

One of them calls and the other answers, so that only one has to be found in the network. A file is
known by its name and size, as reading all of them through the network would take hours. See sync.py
for how the names and the corrections are merged.
"""

import json
import logging
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from base64 import b64decode, b64encode
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path
from typing import Annotated

import numpy as np
from fastapi import APIRouter, Body, Depends, HTTPException

from . import db, sync
from .engine import Face
from .index import Loaded, Seen, link_file, store_photo
from .media import Media

log = logging.getLogger(__name__)

PAIRS = "pairs"  # in the settings
AT_ONCE = 1000  # files in each request
WHOLE = 100  # the same, with their pictures
AHEAD = 3  # requests that are answered while others are being kept
EVERY = 15  # seconds between two rounds
SEARCH = 180  # seconds between two searches of a computer that does not answer
PATIENCE = 120  # seconds that an answer may take
FRESH = 60  # seconds that the list of our files is good for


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
    known = con.execute("SELECT id FROM photos WHERE hash = ?", (digest,)).fetchone()
    if known:
        link_file(con, file, known[0])
        return []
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


class Known:
    """The files that were processed here and are shared, by their names and sizes."""

    def __init__(self, con: sqlite3.Connection) -> None:
        private, _ = sync.find_private(con)
        self._files: dict[tuple[str, int], list[tuple[list[str], int]]] = {}
        for path, size, photo, digest in con.execute(
            "SELECT f.path, f.size, p.id, p.hash FROM files f JOIN photos p ON p.id = f.photo_id"
            " WHERE f.state IN (?, ?) AND p.hash NOTNULL AND f.size > 0",
            (db.DONE, db.MISSING),
        ):
            if digest.hex() not in private:
                parts = path.casefold().split("/")
                self._files.setdefault((parts[-1], size), []).append((parts, photo))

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
        " WHERE f.state = ? AND f.size > 0 ORDER BY f.video, d.id, f.path",
        (db.PENDING,),
    ).fetchall()


class Sharing:
    """The computers that this one is paired with, and what goes from one to another."""

    def __init__(
        self, database: Path, media: Media, look: Callable[[], dict[str, tuple[str, int]]] = dict
    ) -> None:
        self._database, self._media = database, media
        self._look = look  # finds the computers of the network: where each one is
        self._looked = -SEARCH
        self._known: tuple[float, Known] | None = None
        self._writers = ThreadPoolExecutor(8)  # thousands of small files
        self._names = threading.Lock()  # only one exchange at a time
        self._last: dict[str, tuple[str, str]] = {}
        self._tried: dict[str, tuple] = {}
        self._pictured = 0  # the last photo whose small copy was looked for
        self.busy = lambda: False  # whether the photos are being processed here
        self.share: Callable[[], None] = lambda: None  # brings what is processed there
        self.recognise: Callable[[], None] = lambda: None
        self.said: dict[str, str] = {}  # how it goes with each one
        self.going: tuple[int, int] | None = None  # while it brings what is processed

    # Who

    def _open(self) -> sqlite3.Connection:
        con = db.connect(self._database)
        con.execute("PRAGMA synchronous = NORMAL")
        return con

    def pairs(self) -> dict[str, dict]:
        """Return the computers this one is paired with: name, key, where, and who calls."""
        con = self._open()
        try:
            return db.read_setting(con, PAIRS, {})
        finally:
            con.close()

    def _change(self, change: Callable[[dict], None]) -> None:
        con = self._open()
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                pairs = db.read_setting(con, PAIRS, {})
                change(pairs)
                con.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)", (PAIRS, json.dumps(pairs))
                )
            if pairs:
                sync.turn_on(con)
        finally:
            con.close()

    def let(self, computer: str, name: str) -> str:
        """Pair with a computer that has asked for it. Return its key."""
        key = secrets.token_urlsafe(24)
        self._change(lambda p: p.update({computer: {"name": name, "key": key, "calls": False}}))
        self.said[computer] = "Emparejado"
        return key

    def keep(self, computer: str, name: str, ip: str, key: str, port: int = 8123) -> None:
        """Remember a computer that has accepted, which this one will call."""
        pair = {"name": name, "key": key, "ip": ip, "port": port, "calls": True}
        self._change(lambda pairs: pairs.update({computer: pair}))
        self._last.pop(computer, None)
        self._tried.pop(computer, None)
        self.said[computer] = "Empezando…"

    def part(self, computer: str) -> None:
        """Stop sharing with a computer. What it told stays."""
        self._change(lambda pairs: pairs.pop(computer, None))
        self.said.pop(computer, None)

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
        self._known = None

    def private(self) -> set[int]:
        """Return the folders that are only for this computer."""
        con = self._open()
        try:
            return set(db.read_setting(con, sync.PRIVATE, []))
        finally:
            con.close()

    # What we tell

    def _ours(self, con: sqlite3.Connection) -> Known:
        if not self._known or time.monotonic() - self._known[0] > FRESH:
            self._known = time.monotonic(), Known(con)
        return self._known[1]

    def _pack(
        self, con: sqlite3.Connection, files: list, media: Media | None = None
    ) -> list[dict | None]:
        ours = self._ours(con)
        photos = [ours.find(str(path), int(size)) for path, size in files]
        return [photo and pack(con, photo, media) for photo in photos]

    def _take(self, con: sqlite3.Connection, files: list[tuple[int, dict | None]]) -> int:
        """Keep what another computer knows of some files. Return of how many."""
        taken, pictures = 0, []
        with con:  # all at once: each time that it is written to the disk takes long
            for file, told in files:
                row = con.execute("SELECT state FROM files WHERE id = ?", (file,)).fetchone()
                if not told or not row or row[0] != db.PENDING:
                    continue
                con.execute("SAVEPOINT one")
                try:
                    pictures += unpack(con, file, told)
                    taken += 1
                except (KeyError, TypeError, ValueError, IndexError) as error:
                    con.execute("ROLLBACK TO one")
                    log.warning("What was told of a photo cannot be used: %s", error)
                con.execute("RELEASE one")
        list(self._writers.map(lambda one: self._media.save(*one), pictures))
        self._known = None if taken else self._known
        return taken

    def door(self) -> APIRouter:
        """Return what the computers paired with this one use."""

        def check(key: str) -> str:
            for computer, pair in self.pairs().items():
                if secrets.compare_digest(pair["key"].encode(), key.encode()):
                    return computer
            raise HTTPException(404)

        router = APIRouter(prefix="/compartir/{key}")

        @router.get("/mark")
        def look(computer: str = Depends(check)) -> dict:
            con = self._open()
            try:
                self.said[computer] = "Al día"
                done = con.execute("SELECT COUNT(*) FROM photos WHERE hash NOTNULL").fetchone()[0]
                return {"mark": sync.mark(con), "done": done, "light": True}
            finally:
                con.close()

        @router.post("/photos")
        def photos(
            files: Annotated[list, Body(embed=True, max_length=AT_ONCE)], _: str = Depends(check)
        ) -> dict:
            con = self._open()
            try:
                return {"photos": self._pack(con, files[:WHOLE], self._media)}
            finally:
                con.close()

        @router.post("/known")
        def known(
            files: Annotated[list, Body(embed=True, max_length=AT_ONCE)], _: str = Depends(check)
        ) -> dict:
            con = self._open()
            try:
                return {"photos": self._pack(con, files)}
            finally:
                con.close()

        @router.post("/pictures")
        def pictures(
            hashes: Annotated[list, Body(embed=True, max_length=WHOLE)], _: str = Depends(check)
        ) -> dict:
            con = self._open()
            try:
                private, _uids = sync.find_private(con)
                found = [self._thumb(con, one) if one not in private else None for one in hashes]
                return {"pictures": found}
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
        def given(files: Annotated[list, Body(embed=True)], _: str = Depends(check)) -> dict:
            if self.busy():
                raise HTTPException(409)
            con = self._open()
            try:
                return {"taken": self._take(con, files)}
            finally:
                con.close()

        @router.post("/names")
        def names(message: Annotated[dict, Body(embed=True)], _: str = Depends(check)) -> dict:
            con = self._open()
            try:
                with self._names:
                    changes = sync.read_message(con, message)
                    answer = sync.write_message(con)
            except sync.SyncError as error:
                raise HTTPException(400, str(error)) from None
            finally:
                con.close()
            if changes:
                self.recognise()
            return {"message": answer}

        return router

    def _thumb(self, con: sqlite3.Connection, digest: str) -> str | None:
        row = con.execute("SELECT id FROM photos WHERE hash = ?", (bytes.fromhex(digest),))
        photo = row.fetchone()
        return photo and _text(_read(self._media.path("thumb", photo[0])))

    # What we ask

    def _ask(self, pair: dict, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        url = f"http://{pair['ip']}:{pair.get('port', 8123)}/compartir/{pair['key']}/{path}"
        request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
        try:
            with _DIRECT.open(request, timeout=PATIENCE if data else 10) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise ShareError("Ese ordenador ya no comparte con este") from None
            try:
                said = json.load(error)["detail"]
            except (ValueError, KeyError, TypeError):
                said = ""
            raise ShareError(str(said) or "Ahora está ocupado") from None
        except (OSError, ValueError):
            raise ConnectionError from None

    def _reach(self, computer: str, pair: dict) -> bool:
        """Tell whether a computer answers, looking for it if it has another address."""
        for again in (False, True):
            if again:
                if time.monotonic() - self._looked < SEARCH:
                    return False
                self._looked = time.monotonic()
                found = self._look().get(computer)
                if not found or found == (pair.get("ip"), pair.get("port")):
                    return False
                place = dict(zip(("ip", "port"), found, strict=True))
                pair |= place
                self._change(lambda pairs, p=place: pairs.get(computer, {}).update(p))
            try:
                pair |= self._ask(pair, "mark")
                return True
            except ConnectionError:
                continue
        return False

    def bring(self, con: sqlite3.Connection, stop: threading.Event, step: Callable) -> int:
        """Bring what the others already processed of our pending files. Return how many."""
        brought = 0
        try:
            for computer, pair in self.pairs().items():
                if not pair["calls"]:
                    continue
                try:
                    if self._reach(computer, pair):
                        brought += self._bring(con, computer, pair, stop, step)
                except (ShareError, ConnectionError) as error:
                    self.said[computer] = str(error) or "Se ha cortado. Lo vuelve a intentar solo"
        finally:
            self.going = None
        return brought

    def _bring(self, con, computer: str, pair: dict, stop: threading.Event, step: Callable) -> int:
        pending = list_pending(con)
        brought = done = 0
        size, path = (AT_ONCE, "known") if pair.get("light") else (WHOLE, "photos")
        batches = [pending[i : i + size] for i in range(0, len(pending), size)]

        def ask(some: list) -> list:
            return self._ask(pair, path, {"files": [file[1:] for file in some]})["photos"]

        with ThreadPoolExecutor(AHEAD) as pool:
            asked = deque()
            left = iter(batches)
            asked.extend((some, pool.submit(ask, some)) for some in islice(left, AHEAD))
            while asked and not stop.is_set():
                some, answer = asked.popleft()
                self.going = done, len(pending)
                told = answer.result()
                asked.extend((some, pool.submit(ask, some)) for some in islice(left, 1))
                brought += self._take(con, [(f[0], one) for f, one in zip(some, told, strict=True)])
                done += len(some)
                step(con)
            for _, answer in asked:
                answer.cancel()
        self._exchange(con, computer, pair)
        self._tried[computer] = len(list_pending(con)), pair["done"]
        return brought

    def _give(self, con: sqlite3.Connection, pair: dict) -> None:
        """Tell the other one what it has not processed yet."""
        ours = self._ours(con)
        wanted = [
            (file, photo)
            for file, path, size in self._ask(pair, "wanted")["files"]
            if (photo := ours.find(path, size))
        ]
        for first in range(0, len(wanted), WHOLE):
            some = wanted[first : first + WHOLE]
            media = None if pair.get("light") else self._media
            told = [[file, pack(con, photo, media)] for file, photo in some]
            self._ask(pair, "given", {"files": told})

    def _fetch_pictures(self, con: sqlite3.Connection, computer: str, pair: dict) -> None:
        """Bring the small copies of the photos, so that they need not be made one by one.

        Without them everything works, but each photo has to be opened the first time it is seen.
        """
        done = con.execute("SELECT MAX(id) FROM photos WHERE hash NOTNULL").fetchone()[0] or 0
        if done <= self._pictured:
            return
        rows = con.execute(
            "SELECT id, hash FROM photos WHERE hash NOTNULL AND id > ? ORDER BY year DESC, id",
            (self._pictured,),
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
        """Tell each other the names and the corrections, if there is anything new."""
        with self._names:
            marks = sync.mark(con), pair["mark"]
            if self._last.get(computer) == marks:
                return False
            answer = self._ask(pair, "names", {"message": sync.write_message(con)})
            changes = sync.read_message(con, answer["message"])
            pair["mark"] = self._ask(pair, "mark")["mark"]
            self._last[computer] = sync.mark(con), pair["mark"]
        return bool(changes)

    def round(self) -> None:
        """Bring everybody up to date once."""
        for computer, pair in self.pairs().items():
            if not pair["calls"]:
                continue
            con = self._open()
            try:
                if not self._reach(computer, pair):
                    self.said[computer] = "Apagado o en otra red"
                    continue
                pending = len(list_pending(con))
                if (
                    pending
                    and not self.busy()
                    and self._tried.get(computer) != (pending, pair["done"])
                ):
                    self.share()  # it is long, so it goes with the rest of the work
                    continue
                if self._exchange(con, computer, pair):
                    self.recognise()
                self._give(con, pair)
                self.said[computer] = "Al día"
                if pair.get("light") and not self.busy():
                    self._fetch_pictures(con, computer, pair)
            except (ShareError, sync.SyncError) as error:
                self.said[computer] = str(error)
            except ConnectionError:
                self.said[computer] = "Se ha cortado. Lo vuelve a intentar solo"
            except Exception:
                log.exception("It could not be shared")
                self.said[computer] = "No se ha podido. Lo vuelve a intentar solo"
            finally:
                con.close()

    def start(self) -> None:
        """Go on by itself while the program is open."""

        def work() -> None:
            while True:
                self.round()
                time.sleep(EVERY)

        threading.Thread(target=work, daemon=True).start()


_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
