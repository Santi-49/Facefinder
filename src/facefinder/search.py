"""Find photos with words: by the place, by the name of the file, and by what is seen."""

import logging
import sqlite3
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .db import Photo, compare
from .look import Words
from .places import fold, matches, words_of

log = logging.getLogger(__name__)

RETRY = 60  # seconds until trying again to download the model

MOST = 300
UNUSED = 600  # seconds until what is only for searching leaves the memory
JOINING = ("y", "e", "con", "en", "la", "el", "de")


@dataclass
class Found:
    """Photos found for one reason. For videos, the moment that fits best."""

    reason: str
    photos: list[Photo]
    moments: dict[int, float] = field(default_factory=dict)


class TextSearch:
    """Searches with words, keeping in memory what it needs to be quick."""

    def __init__(self, models: Path) -> None:
        self._models = models
        self._words: Words | None = None
        self._version: tuple = ()
        self._again = 0.0  # when to try to prepare it, if it was not possible
        self._used = 0.0  # when somebody searched for the last time
        self._loading = threading.Lock()  # the other screens also search

    @property
    def ready(self) -> bool:
        """Whether the model is loaded."""
        return self._words is not None

    def prepare(self) -> None:
        """Load the model, downloading it the first time."""
        self._words = self._words or Words(self._models)

    def rest_if_unused(self) -> None:
        """Give back the memory when nobody has searched for a while."""
        if self._version and time.monotonic() - self._used > UNUSED:
            self.rest()

    def rest(self) -> None:
        """Give back the memory until somebody searches again."""
        with self._loading:
            self._words, self._version, self._looks = None, (), None

    def _load(self, con: sqlite3.Connection) -> tuple[np.ndarray, list[float | None], np.ndarray]:
        """Return the photo, the second and the vector of everything that has been looked at."""
        version = con.execute("SELECT COUNT(*), MAX(rowid) FROM looks").fetchone()
        with self._loading:
            if version != self._version:
                self._looks = (np.empty(0, int), [], np.empty((0, 768), np.float16))
                ids, seconds, vectors = [], [], np.empty((version[0], 768), np.float16)
                rows = con.execute(
                    "SELECT photo_id, second, vector FROM looks LIMIT ?", version[:1]
                )
                for photo, second, vector in rows:  # never all of them twice in the memory
                    vectors[len(ids)] = np.frombuffer(vector, np.float16)
                    ids.append(photo)
                    seconds.append(second)
                self._looks = np.array(ids, int), seconds, vectors[: len(ids)]
                self._version = version
            return self._looks

    def find(self, con: sqlite3.Connection, text: str, photos: Sequence[Photo]) -> list[Found]:
        """Search among some photos. Each one appears only once, for its best reason."""
        words = words_of(text)
        by_place = [p for p in photos if p.place and matches(p.place, words)]
        taken = {p.id for p in by_place}
        by_name = [p for p in photos if p.id not in taken and matches(p.path, words)]
        taken |= {p.id for p in by_name}
        found = [Found("Por el lugar", by_place), Found("Por el nombre", by_name)]
        if not by_place:  # a place is not something that can be seen
            others = {p.id: p for p in photos if p.id not in taken}
            found.append(self._by_look(con, text, others))
        return [group for group in found if group.photos]

    def _by_look(self, con: sqlite3.Connection, text: str, photos: dict[int, Photo]) -> Found:
        self._used = time.monotonic()
        ids, seconds, vectors = self._load(con)
        rows = np.flatnonzero(np.isin(ids, list(photos)))
        if not len(rows):
            return Found("Por lo que se ve", [])
        if not self.ready:
            if time.monotonic() < self._again:
                return Found("Por lo que se ve", [])
            try:
                self.prepare()
            except OSError as error:  # without internet, at least the places and the names
                log.warning("The search with words could not be prepared: %s", error)
                self._again = time.monotonic() + RETRY
                return Found("Por lo que se ve", [])
        likeness = compare(vectors, self._words.describe(text))
        # What fits is closer to the best photo than to an ordinary one of the collection
        least = (likeness.max() + np.median(likeness)) / 2
        found, moments = [], {}
        for row in rows[np.argsort(-likeness[rows])]:
            photo = photos[int(ids[row])]
            if likeness[row] < least or len(found) >= MOST:
                break
            if photo.id not in moments:
                found.append(photo)
                moments[photo.id] = seconds[row]
        return Found("Por lo que se ve", found, {i: s for i, s in moments.items() if s is not None})


def split_people(text: str, names: dict[int, str]) -> tuple[list[int], str]:
    """Take the names of people out of a search. Return who they are, and the other words.

    The first name is enough when there is nothing else, for the one who comes first in 'names'.
    Among other words it is not, as in 'flor rosa' or 'nieve blanca'.
    """
    words = text.split()
    folded = [fold(word.strip(",.")) for word in words]
    people = []
    for person, name in sorted(names.items(), key=lambda item: -len(item[1])):
        parts = fold(name).split()
        for start in range(len(folded) - len(parts) + 1):
            if folded[start : start + len(parts)] == parts:
                people.append(person)
                del words[start : start + len(parts)], folded[start : start + len(parts)]
                break
    first = {fold(name).split()[0]: person for person, name in reversed(names.items())}
    if folded and all(word in first or word in JOINING for word in folded):
        people += [first[word] for word in folded if word in first and first[word] not in people]
        return people, ""
    if people:  # what joined the names means nothing now: 'Ana y Ben en la playa'
        while folded and folded[0] in JOINING:
            del words[0], folded[0]
        while folded and folded[-1] in ("y", "e", "con", "en", "de"):
            del words[-1], folded[-1]
    return people, " ".join(words)
