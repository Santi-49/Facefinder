"""A video of another computer that is seen while it comes, as it is never waited for whole."""

import contextlib
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

PART = 2 << 20  # bytes of each piece
CALM = 90  # seconds without anybody looking at it, to leave the rest


class Piece(NamedTuple):
    """A part of a file, how long all of it is, and whether the window can play it."""

    data: bytes
    total: int
    plays: bool


class Arriving:
    """Keeps the pieces in their place of a file, that is given its name once it has all of them."""

    def __init__(self, target: Path, first: Piece, ask: Callable[[int], Piece | None]) -> None:
        self.target, self.total, self.plays = target, first.total, first.plays
        self._partial, self._ask = target.with_name(f"{target.name}.part"), ask
        self._have: set[int] = set()
        self._lock, self._turns = threading.Lock(), {}
        self._place = 0
        self._seen = time.monotonic()
        self._stopped = False
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._partial.open("wb") as file:
            file.truncate(self.total)
        self._write(0, first.data)

    @property
    def share(self) -> float:
        """How much of it is here, from 0 to 1."""
        return len(self._have) / self._many

    @property
    def is_whole(self) -> bool:
        """Whether nothing is missing."""
        return len(self._have) == self._many

    @property
    def _many(self) -> int:
        return max(1, -(-self.total // PART))

    def read(self, at: int) -> bytes:
        """Return what goes from a byte to the end of its piece, waiting for it if needed."""
        self._seen, number = time.monotonic(), at // PART
        self._place = number
        if not self._bring(number):
            raise ConnectionError
        with self._lock, (self.target if self.is_whole else self._partial).open("rb") as file:
            file.seek(at)
            return file.read((number + 1) * PART - at)

    def fill(self, goes_on: Callable[[float], bool] = lambda share: True) -> bool:
        """Bring all that is missing, first what comes after what is being seen."""
        while not self.is_whole:
            if self._stopped or not goes_on(self.share):
                return False
            left = [one for one in range(self._many) if one not in self._have]
            if not self._bring(next((one for one in left if one >= self._place), left[0])):
                return False
        return True

    def follow(self) -> None:
        """The same, in a thread of its own, while somebody is looking at it."""
        threading.Thread(
            target=self.fill, daemon=True,
            args=(lambda _: time.monotonic() - self._seen < CALM,),
        ).start()  # fmt: skip

    def look(self) -> None:
        """Say that somebody is still looking at it."""
        self._seen = time.monotonic()

    def forget(self) -> None:
        """Leave it, with what there is of it."""
        self._stopped = True
        with self._lock, contextlib.suppress(OSError):
            self._partial.unlink(missing_ok=True)

    def _bring(self, number: int) -> bool:
        with self._lock:
            turn = self._turns.setdefault(number, threading.Lock())
        with turn:  # two may want the same one
            if number in self._have:
                return True
            piece = self._ask(number * PART)
            if not piece or piece.total != self.total:  # it is not there, or it is another one now
                return False
            self._write(number, piece.data)
        return True

    def _write(self, number: int, data: bytes) -> None:
        with self._lock:
            with self._partial.open("rb+") as file:
                file.seek(number * PART)
                file.write(data)
            self._have.add(number)
            if self.is_whole:
                self._partial.replace(self.target)
