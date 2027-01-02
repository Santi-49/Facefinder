"""The settings of the house, left in the televisions for the computers that are never on together.

Each computer leaves there one small file with what was decided: the televisions, the guests, the
groups, the trips and how the people are called. Nothing of the photos nor of the faces. It is
closed with the key of the house, so neither the television nor anybody else can read it.

It needs nothing of the app of the television: the computers that a television has let in can write
in it, whatever it is showing. See sync.py for who wins when two of them say something else.
"""

import logging
import sqlite3
import tempfile
import time
from collections.abc import Callable, Container
from pathlib import Path

from . import db, hidden, sync, vault
from .television import Television

log = logging.getLogger(__name__)

AGAIN = 600  # seconds until what the others left is read again, if nothing changes here


class Letters:
    """Takes what the others left in each television, and leaves there what is known here."""

    def __init__(self, pairs: Callable[[], Container[str]]) -> None:
        self._pairs = pairs  # only those of the house are heard
        self._left: dict[str, tuple[str, str]] = {}  # in each television, and with which key
        self._at: dict[str, float] = {}

    def is_due(self, con: sqlite3.Connection, ip: str) -> bool:
        """Tell whether there is something to tell a television, or to ask it."""
        if not self._pairs() or not sync.is_on(con):
            return False
        since = time.monotonic() - self._at.get(ip, -AGAIN)
        return since >= AGAIN or ip in self._left and self._mark(con) != self._left[ip]

    def exchange(self, con: sqlite3.Connection, ip: str, television: Television) -> int:
        """Read what there is, and write what is new. Return how many things changed here."""
        self._at[ip] = time.monotonic()  # also if it fails: it is not asked all the time
        self._left.pop(ip, None)
        me, changes = db.library(con) or "first", 0
        with tempfile.TemporaryDirectory() as place:
            for path in television.read_letters(Path(place)):
                if path.stem != me:
                    changes += self._hear(con, path)
            told = {"from": me, "names": sync.write_message(con, decided=True)}
            mark = self._mark(con)
            mine = Path(place) / f"{me}.bin"
            hidden.write(con, mine, told)
            television.leave_letter(mine)
        self._left[ip] = mark
        return changes

    def _hear(self, con: sqlite3.Connection, path: Path) -> int:
        # Who has left the house knows the older keys
        if path.stem not in self._pairs() or not hidden.is_current(con, path):
            return 0
        told = hidden.read(con, path)
        if not isinstance(told, dict) or told.get("from") != path.stem:
            return 0
        try:
            return sync.read_message(con, told["names"], computer=path.stem)
        except sync.SyncError as error:
            log.info("What a computer left in a television was not taken: %s", error)
            return 0

    @staticmethod
    def _mark(con: sqlite3.Connection) -> tuple[str, str]:
        return sync.mark_settings(con), vault.current(con)[0]
