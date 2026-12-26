"""What is sent by hand to the television of the house, whichever computer has it.

It can wait its turn in the queue or, while somebody is live, be seen as soon as it is opened.
"""

import base64
import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from . import db
from .media import Media
from .saver import Photo, Saver, short_place
from .share import OLD, ShareError, Sharing

HERE = "here"  # who is live, if it is somebody in the same computer that has the television


class Live:
    """Sends photos to the television from this computer."""

    def __init__(
        self, saver: Saver, sharing: Sharing, media: Media, name: Callable[[], str],
        wake: Callable[[], str],
    ) -> None:  # fmt: skip
        self._saver, self._sharing, self._media = saver, sharing, media
        self._name = name  # of this computer
        self._wake = wake  # puts the photos of this one on the television, or says why it cannot
        self.on = False
        self._sent = False  # whether something has been seen since it is live
        self._wanted = 0  # the last photo opened
        self._one = threading.Lock()  # they are sent one by one

    def _driver(self) -> tuple[str, str] | None:
        """Return the other computer that has the television now, if it is not this one."""
        return None if self._saver.is_watched else self._sharing.elsewhere()

    def _tell(self, driver: tuple[str, str], path: str, message: dict) -> dict:
        try:
            return self._sharing.tell(driver[0], path, message)
        except ConnectionError:
            raise ValueError(f"{driver[1]} no contesta.") from None
        except ShareError as error:
            old = str(error) == OLD
            raise ValueError(
                f"Actualiza Facefinder en {driver[1]}." if old else f"{error}."
            ) from None

    def open(self, photo: int) -> str:
        """Show what was opened, unless another one was opened meanwhile."""
        self._wanted = photo
        with self._one:
            return self.show(photo) if self.on and self._wanted == photo else ""

    def show(self, photo: int) -> str:
        """Show a photo on the television now. Return what went wrong, if anything."""
        driver = self._driver()
        try:
            if driver:
                self._tell(driver, "live", self._pack(photo))
            else:
                self._saver.show_live(HERE, self._name(), photo)
                if not self._saver.is_watched and (problem := self._wake()):
                    self.stop()
                    return problem
        except ValueError as error:
            self.on = False
            return str(error)
        self._sent = True
        return ""

    def beat(self) -> None:
        """Say that it is still live. If not, the television goes on by itself."""
        if not (self.on and self._sent):
            return
        driver = self._driver()
        try:
            if driver:
                self._tell(driver, "live", {"beat": True})
            else:
                self._saver.keep_live(HERE)
        except ValueError:
            self.on = self._sent = False  # somebody took the remote, or it is off

    def stop(self) -> None:
        """Leave the television, which goes on with its photos."""
        was, self.on, self._sent = self._sent, False, False
        driver = self._driver()
        if was and driver:
            try:
                self._tell(driver, "live", {"off": True})
            except ValueError:
                pass  # it goes on by itself in a while
        elif was:
            self._saver.end_live(HERE)

    def queue(self, photos: list[int]) -> tuple[str, int]:
        """Put some photos in the queue. Return what went wrong, and how many could not go."""
        driver = self._driver()
        try:
            if driver:
                con = sqlite3.connect(self._saver.database, timeout=30)
                try:
                    rows = dict(con.execute(
                        "SELECT id, hash FROM photos WHERE hash NOTNULL"
                        " AND id IN (SELECT value FROM json_each(?))", (json.dumps(photos),)
                    ))  # fmt: skip
                finally:
                    con.close()
                hashes = [rows[photo].hex() for photo in photos if photo in rows]
                had = self._tell(driver, "queue", {"photos": hashes})["had"]
                return "", len(photos) - had
            self._saver.queue(photos)
            return "" if self._saver.is_watched else self._wake(), 0
        except ValueError as error:
            return str(error), len(photos)

    def _pack(self, photo: int) -> dict:
        """Return a photo for a computer that may not have it."""
        con = sqlite3.connect(self._saver.database, timeout=30)
        try:
            digest, year, taken, place = con.execute(
                "SELECT hash, year, taken, place FROM photos WHERE id = ?", (photo,)
            ).fetchone()
        finally:
            con.close()
        copy = self._media.get("preview", photo)
        if not copy:
            raise ValueError("Esta foto no se puede leer.")
        return {
            "hash": digest.hex() if digest else "",
            "year": year or 0,
            "taken": taken or "",
            "place": short_place(place),
            "picture": base64.b64encode(copy.read_bytes()).decode(),
        }

    # What the others ask for, when this computer has the television

    def hear(self, computer: str, name: str, message: dict) -> None:
        """Show what somebody opens in another computer of the house."""
        who = f"other {computer}"
        if message.get("off"):
            self._saver.end_live(who)
        elif message.get("beat"):
            self._saver.keep_live(who)
        else:
            if not self._saver.is_watched:
                raise ValueError("La tele ya no está con este ordenador")
            photo = self._find(str(message.get("hash", "")))
            if photo is None:
                picture = base64.b64decode(message["picture"], validate=True)
                if not picture.startswith(b"\xff\xd8"):
                    raise ValueError("No es una foto")
                told = Photo(
                    0, frozenset(), int(message["year"]), str(message["taken"])[:10],
                    str(message["place"])[:200], "",
                )  # fmt: skip
                self._saver.show_live(who, name, told, picture)
            else:
                self._saver.show_live(who, name, photo)

    def hear_queue(self, hashes: list[str]) -> int:
        """Put in the queue the photos that this computer also has. Return how many."""
        found = [photo for one in hashes if (photo := self._find(one)) is not None]
        self._saver.queue(found)
        return len(found)

    def _find(self, digest: str) -> int | None:
        """Return the photo with those contents, if its file is here."""
        con = sqlite3.connect(self._saver.database, timeout=30)
        try:
            row = con.execute(
                "SELECT id FROM photos WHERE hash = ?", (bytes.fromhex(digest) or None,)
            ).fetchone()
            files: list[Path] = db.files_of(con, row[0]) if row else []
            return row[0] if any(file.exists() for file in files) else None
        finally:
            con.close()
