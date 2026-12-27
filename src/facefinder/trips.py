"""Find the trips and the days out, by when and where the photos were taken.

Nobody has to say where the house is: it is where there are photos in most months of a year. What
is far from there is a trip. The old cameras do not know where they are, but the names of their
folders often do: '1405 MARRAKECH'.
"""

import json
import logging
import secrets
import sqlite3
import threading
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from functools import cache
from itertools import groupby, pairwise

import numpy as np

from . import db
from .dates import MONTHS, without_impossible_day
from .db import copies, read_setting
from .families import list_families
from .names import event_name, is_screenshot, was_sent
from .places import fold, locate, town_names

log = logging.getLogger(__name__)

CELL = 0.2  # degrees, some 20 km: places so close are the same one
FAR = 30  # kilometres from the house
HOME_MONTHS = 3  # with photos in a place, at least, for someone to live there
USUAL = 0.25  # of all the months: another house, or the one of the grandparents
HERE = "España"  # where most of the trips are
AROUND = 250  # kilometres from the house: a weekend, but not the same trip as one to
ABROAD = 700  # somewhere further than this
QUIET = 3  # days without photos that do not end a trip
LEAST = 4  # photos of a trip
MADE = "hecho|"  # how the keys of the trips that the user makes begin
NEAR = 15  # days. A photo from further away does not change the dates of the trip it is put in
LEAST_DAY = 6  # the same, of only one day
LEAST_NAMED = 5  # photos in a folder with the name of a place
PRESENT = 0.12  # of the photos with somebody, to say that they went
ENOUGH = 8  # photos with somebody, to say who went
GATHERED = 5  # relatives who do not live here that make a family gathering, if it is short
SHORT = 3  # days
WORLD = 6000  # cities abroad that a folder may be about: the smaller ones are called anything
# Places that are not in the list of towns, or are called otherwise
OTHERS = {
    "laponia", "pirineos", "pirineo", "picos de europa", "costa brava", "alpes", "canarias",
    "baleares", "disneyland", "disney", "eurodisney", "port aventura", "portaventura", "dolomitas",
    "toscana", "bretana", "normandia", "provenza", "escocia", "selva negra", "euskadi", "caribe",
    "patagonia", "nueva york", "new york", "costa rica", "holanda", "inglaterra", "estados unidos",
}  # fmt: skip
# Towns with the name of something else
WORDS = {
    "navidad", "reyes", "campo", "feria", "verano", "primavera", "otono", "invierno", "boda",
    "piscina", "pueblo", "flores", "barca", "montana", "carmen", "rosa", "victoria", "santiago",
    "granja", "playa", "puerto", "isla", "rio", "torre", "castillo", "fiesta", "cruz", "san juan",
    "colegio", "bautizo", "comunion", "familia", "amigos", "casa", "parque", "nieve", "fuentes",
    "belen", "paz", "pilar", "mercedes", "dolores", "lourdes", "consuelo", "angeles", "trinidad",
    "palmas", "reunion", "monas",
}  # fmt: skip


@dataclass(frozen=True)
class Trip:
    """Some days away from home."""

    title: str
    place: str  # the region or the country, if the title does not say it
    first: str  # '2018-12-26' or, if the day is not known, '2018-12'
    last: str
    photos: tuple[int, ...]  # in order
    found: str = ""  # its title before the user changed it, if so
    origin: str = (
        ""  # its key before the user put photos in it or took them out, or if they made it
    )
    plain: bool = False  # whether its title is only where, and with whom
    family: bool = False  # whether it was to be with the family

    @property
    def key(self) -> str:
        """Identify it, also when there are more photos of it: see find_again."""
        return self.origin or f"{self.first}|{self.last}|{self.found or self.title}"

    @property
    def is_day(self) -> bool:
        """Whether it was only one day."""
        return self.first == self.last and len(self.first) == 10

    @property
    def kind(self) -> str:
        """Say what it was, in a word."""
        return "Quedada familiar" if self.family else "Escapada" if self.is_day else "Viaje"

    @property
    def name(self) -> str:
        """Write its title as it is said: 'Viaje a Madeira con Elena'."""
        if not self.plain:
            return self.title
        return f"{self.kind} {'en' if self.family else 'a'} {self.title}"

    @property
    def where(self) -> str:
        """Write only where it was, to be seen over its photos."""
        return self.found if self.plain and self.found else self.title

    @property
    def year(self) -> int:
        """Return the one when it began, or 0 if nothing says it."""
        return int(self.first[:4] or 0)

    @property
    def when(self) -> str:
        """Write its dates: 'del 3 al 9 de agosto de 2018'."""
        if len(self.first) < 7:  # made by the user, with photos that hardly say when
            return self.first or "Sin fecha"
        (year, month, *day), (other_year, other_month, *other_day) = (
            [int(part) for part in value.split("-")] for value in (self.first, self.last)
        )
        start, end = MONTHS[month - 1], f"{MONTHS[other_month - 1]} de {other_year}"
        if self.first == self.last:
            return f"{day[0]} de {end}" if day else end
        start = f"{start} de {year}" if year != other_year else start
        if not day or not other_day:
            return end if start == end else f"{start} a {end}"
        if (year, month) == (other_year, other_month):
            return f"{day[0]} al {other_day[0]} de {end}"
        return f"{day[0]} de {start} al {other_day[0]} de {end}"


@dataclass(frozen=True)
class _Shot:
    id: int
    taken: str
    lat: float | None
    lon: float | None
    place: str
    name: str  # what its folder says
    sent: bool = False  # whether somebody sent it, from wherever they were

    @property
    def day(self) -> int:
        return date.fromisoformat(self.taken).toordinal()

    @property
    def cell(self) -> tuple[int, int]:
        return round(self.lat / CELL), round(self.lon / CELL)


def find_trips(con: sqlite3.Connection) -> list[Trip]:
    """Return all the trips and days out, the latest first."""
    rows = con.execute(
        "SELECT id, taken, lat, lon, place, path FROM house"
        " WHERE taken IS NOT NULL AND LENGTH(taken) >= 7 AND hash IS NOT NULL"
    )
    shots = [
        _Shot(
            photo,
            without_impossible_day(taken[:10]),
            lat,
            lon,
            place or "",
            name := event_name(path),
            not name and lat is None and was_sent(path),
        )
        for photo, taken, lat, lon, place, path in rows
        if not is_screenshot(path)
    ]
    names = con.execute("SELECT name FROM people WHERE name NOT GLOB 'Grupo [0-9]*'")
    people = {word for (name,) in names for word in fold(name).split()}
    found = _by_position(shots)
    taken = {shot.id for some in found for shot in some}
    left = [shot for shot in shots if shot.id not in taken]
    found = _join_folders(found, left)
    taken = {shot.id for some in found for shot in some}
    folders = _by_folder([shot for shot in left if shot.id not in taken], people)
    found += _far_ones(folders, shots)
    found = _join_halves(found)
    trips = [_describe(some) for some in found]
    return sorted(trips, key=lambda trip: (trip.first, trip.last), reverse=True)


def _distance(shot: _Shot, cell: tuple[int, int]) -> float:
    """Return the kilometres to the middle of a cell."""
    lat, lon = cell[0] * CELL, cell[1] * CELL
    across = ((shot.lon - lon + 180) % 360 - 180) * np.cos(np.radians(shot.lat))
    return float(np.hypot(shot.lat - lat, across) * 111)


def _homes(shots: list[_Shot]) -> dict[int, set[tuple[int, int]]]:
    """Return where they lived each year. There may be several places."""
    months: dict[tuple[int, int], set[str]] = defaultdict(set)
    for shot in shots:
        months[shot.cell].add(shot.taken[:7])
    every = set().union(*months.values()) if months else set()
    usual = {
        cell for cell, some in months.items() if len(some) >= max(HOME_MONTHS, USUAL * len(every))
    }
    homes = {}
    for year in {int(month[:4]) for month in every}:
        near = {
            cell: sum(abs(int(month[:4]) - year) <= 1 for month in some)
            for cell, some in months.items()
        }
        most = max(near, key=near.get)
        homes[year] = usual | ({most} if near[most] >= HOME_MONTHS else set())
    return homes


def _by_position(shots: list[_Shot]) -> list[list[_Shot]]:
    """Group the photos of the days in a row that were spent far from home."""
    placed = [shot for shot in shots if shot.lat is not None and len(shot.taken) == 10]
    homes = _homes(placed)
    away = {
        shot.id: bool(homes[int(shot.taken[:4])])
        and all(_distance(shot, home) > FAR for home in homes[int(shot.taken[:4])])
        for shot in placed
    }
    days: dict[int, list[_Shot]] = defaultdict(list)
    for shot in shots:
        if len(shot.taken) == 10 and not shot.sent:
            days[shot.day].append(shot)

    def is_back(trip: list[_Shot], today: list[_Shot]) -> bool:
        """Tell whether they came back from far to around the house, although not to it."""
        near = homes[int(today[0].taken[:4])]
        apart = [
            min((_distance(shot, home) for home in near), default=0)
            for shot in (*trip, *today)
            if shot.lat is not None
        ]
        now = sum(shot.lat is not None for shot in today)
        return bool(now) and max(apart[-now:]) < AROUND and max(apart[:-now], default=0) > ABROAD

    trips: list[list[_Shot]] = []
    trip: list[_Shot] = []
    last = 0
    for day in sorted(days):
        known = [away[shot.id] for shot in days[day] if shot.id in away]
        out = sum(known) * 2 >= len(known) if known else None  # or it is not known
        if trip and (out is False or day - last > QUIET + 1 or is_back(trip, days[day])):
            trips.append(trip)
            trip = []
        if out:
            # Someone may have stayed at home meanwhile
            trip += [shot for shot in days[day] if away.get(shot.id, True)]
            last = day
        elif out is None and trip and day - last <= QUIET:
            trip += days[day]
    trips.append(trip)
    return [
        some
        for some in map(_until_the_last_place, trips)
        if len(some) >= (LEAST if len({shot.taken for shot in some}) > 1 else LEAST_DAY)
    ]


def _until_the_last_place(trip: list[_Shot]) -> list[_Shot]:
    """Leave out the days at the end that may have been at home."""
    last = max((shot.taken for shot in trip if shot.lat is not None), default="")
    return [shot for shot in trip if shot.taken <= last]


def _join_folders(trips: list[list[_Shot]], left: list[_Shot]) -> list[list[_Shot]]:
    """Add to each trip what is in its folder, although it does not say where, or which day."""
    by_name: dict[tuple[str, str], list[_Shot]] = defaultdict(list)
    for shot in left:
        if shot.name and shot.lat is None:
            by_name[shot.name, shot.taken[:7]].append(shot)
    joined = []
    for trip in trips:
        name = _common([shot.name for shot in trip], 0.5)
        months = sorted({shot.taken[:7] for shot in trip})
        more = [shot for month in months for shot in by_name.pop((name, month), [])]
        joined.append(trip + more)
    return joined


def _words(trip: list[_Shot]) -> set[str]:
    """Return the towns and the countries it is about. Not ours, where all the others are too."""
    known = _known_places() - {fold(HERE)}
    words = set()
    for name in {shot.name for shot in trip}:
        some = fold(name).split()
        words |= {word for word in some if word in known}
        words |= {two for two in map(" ".join, pairwise(some)) if two in known}
    for place in {shot.place for shot in trip if shot.place}:
        town, *_, land = place.split(", ")
        words |= {fold(town)} | ({fold(land)} if land != HERE else set())
    return words


def _span(trip: list[_Shot]) -> tuple[str, str]:
    """Return its first and last day or, if they are hardly known, month."""
    days = [shot.taken for shot in trip if len(shot.taken) == 10]
    some = days if len(days) * 2 >= len(trip) else [shot.taken[:7] for shot in trip]
    return min(some), max(some)


def _join_halves(trips: list[list[_Shot]]) -> list[list[_Shot]]:
    """Join what is the same trip: the same place, with hardly any days between them.

    The last day may have no photo that says where it was, or a folder have its name in two ways.
    """
    joined: list[list[_Shot]] = []
    for trip in sorted(trips, key=_span):
        first, last = _span(trip)
        for other in reversed(joined[-8:]):
            begins, ends = _span(other)
            if len(first) == len(ends) == 10:
                near = date.fromisoformat(first) - date.fromisoformat(ends)
                near = near.days <= QUIET + 1
            else:  # some of them only have the month
                near = first[:7] <= ends[:7] and begins[:7] <= last[:7]
            if near and _words(trip) & _words(other):
                other += trip
                break
        else:
            joined.append(list(trip))
    return joined


def _by_folder(shots: list[_Shot], people: set[str]) -> list[list[_Shot]]:
    """Group the photos of the folders with the name of a place."""
    named = [s for s in shots if s.name and s.lat is None and is_about_a_place(s.name, people)]
    named.sort(key=lambda shot: (shot.name, shot.taken))
    found = []
    for _, some in groupby(named, key=lambda shot: shot.name):
        trip: list[_Shot] = []
        for shot in some:
            if trip and _months(shot.taken) - _months(trip[-1].taken) > 1:
                found.append(trip)
                trip = []
            trip.append(shot)
        found.append(trip)
    return [trip for trip in found if len(trip) >= LEAST_NAMED]


def _far_ones(trips: list[list[_Shot]], shots: list[_Shot]) -> list[list[_Shot]]:
    """Leave out what the folders say that was in the towns around the house."""
    homes = _homes([shot for shot in shots if shot.lat is not None and len(shot.taken) == 10])
    if not trips or not any(homes.values()):  # to look for no town takes as long as for many
        return trips
    about = [{word for word in _words(trip) if word in _town_words()} for trip in trips]
    where = locate(set().union(*about))

    def is_far(trip: list[_Shot], towns: set[str]) -> bool:
        year = int(trip[0].taken[:4])
        near = homes[min((other for other in homes if homes[other]), key=lambda o: abs(o - year))]
        known = [_Shot(0, "", *where[town], "", "") for town in towns if town in where]
        others = _words(trip) - towns  # a country, or a region
        return others or not known or any(
            all(_distance(town, home) > FAR for home in near) for town in known
        )  # fmt: skip

    return [trip for trip, towns in zip(trips, about, strict=True) if is_far(trip, towns)]


@cache
def _town_words() -> frozenset[str]:
    """Return the names that are of a town and not of something larger."""
    larger = {name for _, region, country in town_names() for name in (region, country)}
    larger = {fold(name) for name in larger}
    return frozenset(fold(town) for town, *_ in town_names()) - larger - OTHERS


def _months(taken: str) -> int:
    return int(taken[:4]) * 12 + int(taken[5:7])


@cache
def _known_places() -> frozenset[str]:
    names = set(OTHERS)
    for order, (town, region, country) in enumerate(town_names()):
        if country == "España" or order < WORLD:
            names |= {town, region}
        names.add(country)
    return frozenset(name for name in {fold(name) for name in names} - WORDS if len(name) > 3)


def is_about_a_place(name: str, people: Iterable[str] = ()) -> bool:
    """Tell whether the name of a folder has that of a place, and not only that of a person."""
    words = fold(name).split()
    known = _known_places()
    for size in range(min(4, len(words)), 0, -1):
        for start in range(len(words) - size + 1):
            some = words[start : start + size]
            if " ".join(some) in known and not set(some) <= set(people):
                return True
    return False


def _common(values: list[str], share: float) -> str:
    """Return the value that most of them have, or nothing."""
    if not values:
        return ""
    value, times = Counter(values).most_common(1)[0]
    return value if times >= share * len(values) else ""


@cache
def _spelling() -> dict[str, str]:
    """Return how each place is written, as the folders have no accents."""
    known, written = _known_places(), {}
    for names in town_names():
        for name in names:
            if (plain := fold(name)) in known:
                written.setdefault(plain, name)
    return written


def _subject(shots: list[_Shot]) -> str:
    """Return the place that is in most of the names of its folders, whatever else they say."""
    times = Counter(word for shot in shots for word in _words([shot]))
    word, most = max(times.items(), key=lambda one: (one[1], len(one[0])), default=("", 0))
    return _spelling().get(word, word.capitalize()) if most >= 0.5 * len(shots) else ""


def _describe(shots: list[_Shot]) -> Trip:
    shots = sorted(shots, key=lambda shot: (shot.taken, shot.id))
    places = [shot.place.split(", ") for shot in shots if shot.place]
    town = _common([place[0] for place in places], 0.6)
    region = _common([place[1] for place in places if len(place) > 2], 0.6)
    lands = Counter(place[-1] for place in places).most_common()
    lands = [land for land, times in lands if times >= 0.15 * len(places)]
    where = town or region or " y ".join(lands[:2])
    title = _common([shot.name for shot in shots], 0.5) or where or _subject(shots)
    title = _spelling().get(fold(title), title) or "Lugar sin nombre"
    abroad = len(lands) == 1 and lands != [HERE]
    place = "" if not lands else lands[0] if abroad else region or where
    known = fold(title)
    place = "" if fold(place) in known else place
    # A folder may only say the month
    days = [shot.taken for shot in shots if len(shot.taken) == 10]
    months = [shot.taken[:7] for shot in shots]
    dated = len(days) * 2 >= len(shots)
    first, last = (min(days), max(days)) if dated else (min(months), max(months))
    return Trip(title, place, first, last, tuple(shot.id for shot in shots))


def find_again(key: str, trips: Iterable[Trip]) -> Trip | None:
    """Return the trip with a key, or what it is now if more photos have been found since."""
    first, last, title = key.split("|", 2) if key.count("|") > 1 else (key, "", "")
    best, most = None, 0.0
    for trip in trips:
        if trip.key == key:
            return trip
        if trip.key.startswith(MADE) or key.startswith(MADE):
            continue
        begins, ends, called = trip.key.split("|", 2)
        # The dates may lack the day: '2018-12~' goes after every day of December
        if begins <= last + "~" and first <= ends + "~":
            worth = 1 + (begins == first) + (ends == last) + 2 * (called == title)
            if worth > most:
                best, most = trip, worth
    return best


def _who_is_seen(con: sqlite3.Connection) -> dict[int, set[int]]:
    """Return the people with a name in each photo."""
    seen: dict[int, set[int]] = defaultdict(set)
    for photo, person in con.execute(
        "SELECT DISTINCT f.photo_id, f.person_id FROM faces f JOIN people n ON n.id = f.person_id"
        " WHERE n.name NOT GLOB 'Grupo [0-9]*'"
    ):
        seen[photo].add(person)
    return seen


def _times(trip: Trip, seen: dict[int, set[int]]) -> tuple[Counter, int]:
    """Return in how many photos each one is, and in how many there is somebody."""
    photos = [seen[photo] for photo in trip.photos if photo in seen]
    return Counter(person for some in photos for person in some), len(photos)


def _present(times: Counter, photos: int) -> list[int]:
    """Return who went, first those in more photos, and not who is just in some of them."""
    least = max(3 if photos >= ENOUGH else 2, PRESENT * photos)
    return [person for person, many in times.most_common() if many >= least]


def who_went(con: sqlite3.Connection, trips: Iterable[Trip]) -> dict[str, list[int]]:
    """Return who went to each trip, first those in more photos."""
    seen = _who_is_seen(con)
    found = {}
    for trip in trips:
        times, _ = _times(trip, seen)
        # In a single photo is enough: it may be who was taking all the others
        found[trip.key] = [person for person, _ in times.most_common()]
    return found


def with_whom(con: sqlite3.Connection, trips: list[Trip]) -> list[Trip]:
    """Add who went to the trips that are only called as a place: 'Madeira con Elena'.

    Only what says something: a couple of people, or a group that is most of those who went.
    """
    names = dict(con.execute("SELECT id, name FROM people WHERE name NOT GLOB 'Grupo [0-9]*'"))
    seen = _who_is_seen(con)
    families = list_families(con)
    home = {person for family in families if family.home for person in family.people}
    places = _known_places()

    def company(trip: Trip) -> str:
        times, many = _times(trip, seen)
        there = {p for p in _present(times, many) if p not in home}
        if many < ENOUGH or not there:
            return ""
        if len(there) <= 2:
            some = sorted(there, key=lambda person: -times[person])
            return " y ".join(names[person].split()[0] for person in some)
        best = max(
            (family for family in families if not family.home),
            key=lambda family: len(there & set(family.people)), default=None,
        )  # fmt: skip
        if not best or len(there & set(best.people)) < 0.6 * len(there):
            return ""
        first, _, rest = best.name.partition(" ")
        if fold(first) == "familia" and rest:
            return f"la familia {rest}"
        if fold(first) in ("amigos", "amigas", "primos", "primas") and rest:
            return f"{first.lower()} {rest if rest.startswith('de ') else 'de ' + rest}"
        return best.name

    relatives = {
        person
        for family in families
        if not family.home and fold(family.name).split()[:1] in (["familia"], ["primos"])
        for person in family.people
    }

    def describe(trip: Trip) -> Trip:
        there = _present(*_times(trip, seen))
        family = len(relatives & set(there)) >= GATHERED and _count_days(trip) <= SHORT
        trip = replace(trip, family=family)
        if not all(fold(part) in places for part in trip.title.split(" y ")):
            return trip
        who = company(trip)
        if not who:
            return replace(trip, plain=True)
        return replace(trip, title=f"{trip.title} con {who}", found=trip.title, plain=True)

    return [describe(trip) for trip in trips]


def _count_days(trip: Trip) -> int:
    if len(trip.first) < 10 or len(trip.last) < 10:
        return 99  # nobody knows
    return (date.fromisoformat(trip.last) - date.fromisoformat(trip.first)).days + 1


def weigh(trip: Trip) -> int:
    """Say how much a trip matters: the more days and photos, the more.

    Months with a photo now and then are not a long trip.
    """
    days, photos = _count_days(trip), len(trip.photos)
    return photos * max(1, min(SHORT if days == 99 else days, photos // LEAST))


def choose_covers(con: sqlite3.Connection, trips: Iterable[Trip]) -> dict[str, int]:
    """Return a photo for each trip, by its key: the one that the user chose, if it is there."""
    trips = list(trips)
    chosen = {
        (trip.key, photo)
        for key, digest in read_setting(con, "trip_covers", {}).items()
        if (trip := find_again(key, trips))
        for (photo,) in con.execute(
            "SELECT id FROM photos WHERE hash = ?", (bytes.fromhex(digest),)
        )
    }
    known = dict(
        con.execute(
            """SELECT f.photo_id, COUNT(DISTINCT f.person_id) FROM faces f
               JOIN people n ON n.id = f.person_id
               WHERE n.name NOT GLOB 'Grupo [0-9]*' AND NOT n.hidden GROUP BY f.photo_id"""
        )
    )
    videos = {i for (i,) in con.execute("SELECT id FROM photos WHERE duration IS NOT NULL")}
    covers = {}
    for trip in trips:
        mine = [photo for photo in trip.photos if (trip.key, photo) in chosen]
        photos = mine or [photo for photo in trip.photos if photo not in videos] or trip.photos
        # Whoever went, but not a crowd: it is seen small
        covers[trip.key] = max(photos, key=lambda photo: min(known.get(photo, 0), 4))
    return covers


class Trips:
    """Keeps the trips found until there are other photos."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calm = False  # whether nobody waits for the new ones: they come when they are found
        self._looking = False
        self._version: tuple = ()
        self._found: list[Trip] = []
        self._changes: tuple = ()  # what the user has put where
        self._arranged: list[Trip] = []

    @property
    def version(self) -> tuple:
        """Return something that changes when the trips do."""
        return self._version, self._changes

    def _look(self, con: sqlite3.Connection, version: tuple) -> None:
        with self._lock:
            if version != self._version:
                self._found, self._version = with_whom(con, find_trips(con)), version

    def list(self, con: sqlite3.Connection, wrong: bool = False) -> list[Trip]:
        """Return the trips, or those that the user says that are not."""
        version = con.execute(
            "SELECT COUNT(*), SUM(state), SUM(photo_id), (SELECT COUNT(*) FROM people),"
            " (SELECT SUM(id) FROM folders WHERE active),"
            " (SELECT value FROM settings WHERE key = 'families') FROM files"
        ).fetchone()
        if self.calm and self._version and version != self._version:
            self._look_later(con, version)
        else:
            self._look(con, version)
        with self._lock:
            changes = (self._version, _moved(con), _made(con), _wrong(con))
            if changes != self._changes:
                self._arranged, self._changes = _arrange(con, self._found), changes
            found = self._arranged
        if names := _names(con):
            called = {}
            for key, name in names.items():
                if trip := find_again(key, found):
                    called[trip.key] = name
            found = [
                replace(
                    trip, title=called[trip.key], found=trip.found or trip.title, plain=False
                )
                if trip.key in called else trip
                for trip in found
            ]  # fmt: skip
        not_trips = {trip.key for key in _wrong(con) if (trip := find_again(key, found))}
        return [trip for trip in found if (trip.key in not_trips) == wrong]

    def _look_later(self, con: sqlite3.Connection, version: tuple) -> None:
        """Find them again in another thread, as with many photos it takes seconds."""
        if self._looking:
            return
        self._looking = True
        path = next(path for _, name, path in con.execute("PRAGMA database_list") if name == "main")

        def look() -> None:
            own = db.join(path)
            try:
                self._look(own, version)
            except sqlite3.Error as error:
                log.warning("The trips will be looked for later: %s", error)
            finally:
                self._looking = False
                own.close()

        threading.Thread(target=look, daemon=True).start()

    def recover(self, con: sqlite3.Connection, trip: Trip) -> None:
        """Say that it is a trip after all, although it may have changed since then."""
        trips = [*self.list(con), *self.list(con, wrong=True)]
        for key in _wrong(con):
            if find_again(key, trips) == trip:
                set_wrong(con, key, wrong=False)

    def photos(self, con: sqlite3.Connection, keys: Iterable[str]) -> set[int]:
        """Return the photos of some trips, and those almost equal to them."""
        trips = self.list(con)
        chosen = [trip for key in keys if (trip := find_again(key, trips))]
        photos = json.dumps(sorted({photo for trip in chosen for photo in trip.photos}))
        rows = con.execute(
            """SELECT value FROM json_each(?1) UNION SELECT id FROM photos WHERE stack IN (
                 SELECT stack FROM photos WHERE id IN (SELECT value FROM json_each(?1)))""",
            (photos,),
        )
        return {photo for (photo,) in rows}


def _names(con: sqlite3.Connection) -> dict[str, str]:
    return read_setting(con, "trip_names", {})


def rename(con: sqlite3.Connection, trip: Trip, name: str, trips: Iterable[Trip]) -> None:
    """Call a trip as the user says or, without a name, as it was found."""
    names = {key: old for key, old in _names(con).items() if find_again(key, trips) != trip}
    if name := " ".join(name.split()):
        names[trip.key] = name
    with con:
        con.execute(
            "INSERT OR REPLACE INTO settings VALUES ('trip_names', ?)", (json.dumps(names),)
        )


def set_cover(con: sqlite3.Connection, trip: Trip, photo: int, trips: Iterable[Trip]) -> dict:
    """Show a trip with one of its photos. Return what there was, for keep_covers."""
    before = read_setting(con, "trip_covers", {})
    covers = {key: old for key, old in before.items() if find_again(key, trips) != trip}
    (digest,) = con.execute("SELECT LOWER(HEX(hash)) FROM photos WHERE id = ?", (photo,)).fetchone()
    keep_covers(con, covers | {trip.key: digest})
    return before


def keep_covers(con: sqlite3.Connection, covers: dict[str, str]) -> None:
    """Remember the photo of each trip. Its hash is the same in all the computers."""
    with con:
        con.execute(
            "INSERT OR REPLACE INTO settings VALUES ('trip_covers', ?)", (json.dumps(covers),)
        )


def _wrong(con: sqlite3.Connection) -> list[str]:
    return [key for key in read_setting(con, "not_trips", []) if isinstance(key, str)]


def set_wrong(con: sqlite3.Connection, key: str, wrong: bool = True) -> None:
    """Remember that something found is not a trip, or that it is after all."""
    keys = [other for other in _wrong(con) if other != key] + ([key] if wrong else [])
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('not_trips', ?)", (json.dumps(keys),))


def _moved(con: sqlite3.Connection) -> dict[int, str]:
    """Return the key of the trip where the user has put each photo, or nothing if in none."""
    return dict(con.execute("SELECT photo_id, trip FROM trip_photos"))


def _made(con: sqlite3.Connection) -> dict[str, str]:
    """Return the names of the trips made by the user, by their keys."""
    return read_setting(con, "trips_made", {})


def make_trip(con: sqlite3.Connection, name: str) -> str:
    """Make a trip, which is not seen until it has photos. Return its key."""
    key = f"{MADE}{secrets.token_hex(6)}"
    with con:
        _keep_made(con, _made(con) | {key: " ".join(name.split())})
    return key


def _keep_made(con: sqlite3.Connection, made: dict[str, str]) -> None:
    con.execute("INSERT OR REPLACE INTO settings VALUES ('trips_made', ?)", (json.dumps(made),))


def put_photos(con: sqlite3.Connection, photos: Iterable[int], key: str) -> dict[int, str | None]:
    """Put some photos in a trip or, without a key, in none, with those almost equal to them.

    Return what has to be given to 'put_back' to undo it.
    """
    every = sorted({copy for photo in photos for copy in copies(con, photo)})
    before = _moved(con)
    with con:
        con.executemany(
            "INSERT OR REPLACE INTO trip_photos VALUES (?, ?)", [(photo, key) for photo in every]
        )
    return {photo: before.get(photo) for photo in every}


def put_back(con: sqlite3.Connection, before: dict[int, str | None]) -> None:
    """Undo 'put_photos'. A trip that was made for them, and is empty now, goes too."""
    with con:
        con.executemany("DELETE FROM trip_photos WHERE photo_id = ?", [(i,) for i in before])
        con.executemany(
            "INSERT INTO trip_photos VALUES (?, ?)",
            [(photo, key) for photo, key in before.items() if key is not None],
        )
        used = set(_moved(con).values())
        _keep_made(con, {key: name for key, name in _made(con).items() if key in used})


def free_photos(con: sqlite3.Connection, trips: Iterable[Trip], first: str, last: str) -> list[int]:
    """Return the photos of some days that are in no trip, and were not taken out of one."""
    taken = {photo for trip in trips for photo in trip.photos} | _moved(con).keys()
    rows = con.execute(
        "SELECT id, path FROM house WHERE LENGTH(taken) >= 10 AND substr(taken, 1, 10)"
        " BETWEEN ? AND ? AND hash IS NOT NULL ORDER BY taken, id",
        (first, last),
    )
    return [photo for photo, path in rows if photo not in taken and not is_screenshot(path)]


def _arrange(con: sqlite3.Connection, found: list[Trip]) -> list[Trip]:
    """Put each photo where the user wants, and add the trips that they have made."""
    moved, made = _moved(con), _made(con)
    if not moved:
        return found
    wrong = set(_wrong(con))
    where = {}
    for key in set(moved.values()):
        trip = key and key not in made and find_again(key, found)
        where[key] = trip.key if trip else key
    known = {trip.key for trip in found} | made.keys() | {""}
    goes = {photo: where[key] for photo, key in moved.items() if where[key] in known}
    new: dict[str, list[int]] = defaultdict(list)
    for photo, key in goes.items():
        new[key].append(photo)
    # Those of a trip that was removed are again where they were
    goes = {photo: key for photo, key in goes.items() if not (key in made and key in wrong)}
    trips = []
    for trip in found:
        own = [photo for photo in trip.photos if goes.get(photo, trip.key) == trip.key]
        more = [photo for photo in new[trip.key] if photo not in set(trip.photos)]
        if len(own) == len(trip.photos) and not more:
            trips.append(trip)
        elif changed := _with_photos(con, trip, own, more):
            trips.append(changed)
    for key, name in made.items():
        empty = Trip(name, "", "", "", (), origin=key)
        if trip := _with_photos(con, empty, new[key], []):
            trips.append(trip)
    return sorted(trips, key=lambda trip: (trip.first, trip.last), reverse=True)


def _with_photos(
    con: sqlite3.Connection, trip: Trip, own: list[int], more: list[int]
) -> Trip | None:
    """Return a trip with its photos and some more, in order. The user has said that they are."""
    taken = {
        photo: when or (str(year) if year else "")
        for photo, when, year in con.execute(
            "SELECT id, substr(taken, 1, 10), year FROM house"
            " WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(own + more),),
        )
    }
    if not taken:
        return None
    first, last = _extent([taken[photo] for photo in own or more if photo in taken])
    if len(own) == len(trip.photos) and trip.first:
        first, last = trip.first, trip.last
    for photo in more:
        when = taken.get(photo, "")[: len(first)]
        if len(first) >= 7 and len(when) == len(first):
            begins, ends, day = (
                date.fromisoformat(f"{one}-01"[:10]).toordinal() for one in (first, last, when)
            )
            if begins - NEAR <= day <= ends + NEAR:
                first, last = min(first, when), max(last, when)
    photos = tuple(sorted(taken, key=lambda photo: (taken[photo], photo)))
    return replace(trip, first=first, last=last, photos=photos, origin=trip.key)


def _extent(dates: list[str]) -> tuple[str, str]:
    """Return the first and the last of some dates, as exactly as most of them are known."""
    for length in (10, 7, 4):
        some = [when[:length] for when in dates if len(when) >= length]
        if some and len(some) * 2 >= len(dates):
            return min(some), max(some)
    return "", ""
