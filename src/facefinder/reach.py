"""Where the photos that are not in this computer are, and whether they can be opened now.

A place is another computer of the house or a disk, and a photo can be in several. It can be
opened as long as one of them is connected.
"""

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable

from . import db
from .cloud import computer_of
from .externals import External, find_only_in

DISK = "disk-"  # how the ids of the disks begin, to tell them from those of the computers

Held = Callable[[], Iterable[tuple[bytes, str]]]


class Reach:
    """Remembers in which places each photo is. Those of this computer are not in it."""

    def __init__(self) -> None:
        self._of: dict[int, int] = {}  # for each photo, the number of its set of places
        self._sets: list[tuple[str, ...]] = []
        self._numbers: dict[tuple[str, ...], int] = {}
        self._mark: object = None

    def _number(self, places: Iterable[str]) -> int:
        """Return the number of a set of places, always the same while the program is open."""
        key = tuple(sorted(set(places)))
        if key not in self._numbers:
            self._sets.append(key)
            self._numbers[key] = len(self._sets) - 1
        return self._numbers[key]

    def look(
        self, con: sqlite3.Connection, disks: Iterable[External], held: Held, mark: object = None,
        place_of: Callable[[str], str] = computer_of,
    ) -> None:  # fmt: skip
        """Find out where they are. It is not done again if nothing has changed, as told by mark."""
        disks = [disk for disk in disks if not disk.here and disk.folders]
        files = con.execute(
            f"SELECT COUNT(*), MAX(id), TOTAL(id) FROM files WHERE state = {db.HOUSE}"
        ).fetchone()
        mark = mark, files, [(disk.place, disk.folders) for disk in disks]
        if mark == self._mark:
            return
        places: dict[int, set[str]] = defaultdict(set)
        for disk in disks:
            for photo in find_only_in(con, set(disk.folders)):
                places[photo].add(disk.place)
        rows = con.execute(
            "SELECT f.photo_id, d.path FROM files f JOIN folders d ON d.id = f.folder_id"
            f" WHERE f.state = {db.HOUSE} AND NOT EXISTS (SELECT 1 FROM files g JOIN folders e"
            " ON e.id = g.folder_id AND e.active WHERE g.photo_id = f.photo_id"
            f" AND g.state NOT IN ({db.MISSING}, {db.HOUSE}))"
        )
        for photo, path in rows:
            places[photo].add(place_of(path))
        if places:
            ids = {digest: photo for photo, digest in con.execute(
                "SELECT id, hash FROM photos WHERE hash NOTNULL") if photo in places}  # fmt: skip
            for digest, place in held():
                if digest in ids:
                    places[ids[digest]].add(place)
        self._of = {photo: self._number(some) for photo, some in places.items()}
        self._mark = mark

    def number_of(self, photo: db.Photo) -> int | None:
        """Return the number of the set of places of a photo, or nothing if it is here."""
        found = self._of.get(photo.id)
        if found is None and photo.is_away:  # it has just come
            return self._number([computer_of(photo.folder)])
        return found

    def places_of(self, photo: int) -> tuple[str, ...]:
        """Return the places of a photo, or none if it is here."""
        number = self._of.get(photo)
        return () if number is None else self._sets[number]

    def list_closed(self, is_on: Callable[[str], bool]) -> list[int]:
        """Return the numbers of the sets without any place that is connected."""
        on = {place: is_on(place) for some in self._sets for place in some}
        return [i for i, some in enumerate(self._sets) if not any(on[place] for place in some)]


def join_names(names: Iterable[str]) -> str:
    """Write some names one after the other: 'A, B y C'."""
    names = list(names)
    return " y ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
