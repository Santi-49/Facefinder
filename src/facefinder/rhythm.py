"""How many files to copy at once, which is different for each disk.

One after another, a good disk spends most of the time waiting to be told that each photo is safe.
Several at once make use of that wait, but in a disk that spins, or through a bad cable, they only
get in the way of each other. So it is measured with the copy itself, from time to time.
"""

import logging
import time
from collections.abc import Callable, Generator

log = logging.getLogger(__name__)

LEVELS = (1, 2, 4, 8)
FIRST = 2
WINDOW = 12  # seconds to measure each level
SETTLE = 3  # seconds after a change that do not count, as some files began before it
HOLD = 300  # seconds with the best one until it looks again: other things use the disks too
BETTER = 1.08  # how much quicker it has to be, for more at once
FEWER = 0.97  # and with fewer it is enough that it is nearly as quick
EACH = 2_000_000  # a file costs about the same as these bytes, whatever its size


def _explore(start: int) -> Generator[int, float, int]:
    """Ask for the score of some levels, one by one, and return the best."""
    best, score = start, (yield start)
    for level in LEVELS[LEVELS.index(start) + 1 :]:
        now = yield level
        if now < score * BETTER:
            break
        best, score = level, now
    if best == start:
        for level in reversed(LEVELS[: LEVELS.index(start)]):
            now = yield level
            if now < score * FEWER:
                break
            best, score = level, now
    return best


class Rhythm:
    """Says how many files to copy at once, by how it goes."""

    def __init__(self, first: int = FIRST, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self.level = first if first in LEVELS else FIRST
        self.best = self.level
        self._search: Generator[int, float, int] | None = None
        self._bytes = self._files = 0
        self._since = self._held = now()
        self._begin()

    def _begin(self) -> None:
        self._search = _explore(self.best)
        self._change(next(self._search))

    def _change(self, level: int) -> None:
        self.level = level
        self._bytes = self._files = 0
        self._since = self._now() + SETTLE

    def note(self, size: int = 0, files: int = 0) -> None:
        """Take note of what has just been copied."""
        if self._now() >= self._since:
            self._bytes += size
            self._files += files

    def look(self) -> None:
        """Change how many go at once, if it is the moment."""
        now = self._now()
        if not self._search:
            if now - self._held > HOLD:
                self._begin()
            return
        took = now - self._since
        if took < WINDOW:
            return
        score = (self._bytes + self._files * EACH) / took
        log.info(
            "%d at once: %.1f MB/s, %.1f files/s", self.level, self._bytes / 1e6 / took,
            self._files / took,
        )  # fmt: skip
        try:
            self._change(self._search.send(score))
        except StopIteration as found:
            self.best, self._search, self._held = found.value, None, now
            self.level = self.best
            log.info("It goes on with %d at once", self.best)
