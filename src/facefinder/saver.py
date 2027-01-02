"""Choose the photos of the screensaver, being fair to everyone and without repeating."""

import json
import logging
import math
import random
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Container, Iterable, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from functools import cached_property
from pathlib import Path

import cv2
import numpy as np

from . import db, remind, seen, televisions
from .choice import Choice, find_by_who
from .dates import MONTHS
from .db import compare, read_setting
from .families import HOME, Family, in_order, list_families, save_family
from .folders import list_folders
from .kept import Kept, is_from_before
from .labels import Labels
from .media import Media
from .names import event_name, is_screenshot
from .places import fold, matches, words_of
from .trips import Trips, choose_covers, find_again, who_went
from .video import lost_shape, make_clip

log = logging.getLogger(__name__)

AHEAD = 30  # slides ready in advance, so that a slow disk is never noticed
SHOWN_NEXT = 6
LIVE_FOR = 45  # seconds without news of who is live until the photos go on
BORROWED = 2_000_000_000  # from here on, photos that are only in another computer: see live.py
MOST_ASKED = 40  # photos in the queue
CODE_SHOWN = 20  # seconds
REMEMBERED = 200  # slides to go back to
LEADS = 6  # the same, from the one that leads when there are several
WATCHING = 12  # seconds without news from the television that mean that it is off
TRIES = 4  # photos compared for each slide: more would spend the best ones too soon
FAR = 90  # pixels: a smaller face is someone passing by
KINDS = Path(__file__).parent / "static" / "kinds.npz"  # see tools/build_kinds.py
SHARP = 30  # of the photos with nobody known. The good ones are nearly always over 60
DARK = 25  # out of 255
POOR = 17.5  # quality of a face too dark or blurred, measured when processing the photo
APART = 6  # years between the two photos of 'then and now'
ASKED_FOR = 20  # seconds that the photo there is waits for one that was asked for
FILLING = 30  # seconds since the last photo that went to the disk. A video takes long
COMING = 30  # seconds that the television may take to change of computer
# What chooses the photos of the disk, as it was when it was prepared. What is never shown is of now
DISK_SHOW = ("years", "trips", "everything", "scenery", "videos")
DISK_KEPT = ("disk_show", "disk_family")
DISK_FRESH = 30  # seconds that count what the television said about its disk
EVERY_VIDEO = 7  # one slide in so many
LEAST, STEP = 45, 240  # days between an event and the next one, when going little by little
WALK = 3 * 365  # days that it goes in one direction, at least
SAME_SCENE = 0.92  # likeness of two photos of the same moment, whatever the framing
SAME_PHOTO = 0.95  # the same, but with other dates: a copy in another folder
NEAR = 45  # days
PLACE_EVERY = 3  # photos of people of a trip for each one of the place
CROWD = 30  # photos still to come of the same days for which one more is seen each time
VISIT = 8 * 3600  # seconds that the guests stay, until the user says when they leave
AFTERWARDS = 3600  # seconds that the guests can still look for their photos once they have gone
REST = 3 * 3600  # seconds until a photo may come back
QUICKEST, SLOWEST = 15, 60  # seconds for each photo when it is automatic
USUAL = 30  # the same, without guests
# Share of the photos with one guest, two, three and more, when not all the photos fit
SIZES = (0.1, 0.2, 0.3, 0.4)
FIRST = 0.3  # share of the photos of the guests that can come at once: the others, bit by bit
BRIEFLY = 60  # seconds that the television may be lost, as when the network fails
REOPENED = 15 * 60  # the same when the program has been closed, as an update takes a while
KEEP_EVERY = 10  # seconds between two notes of where it is, in case the computer goes off
FAILURES = 8  # photos that cannot be read, one after another, before going slower
SETTLED = 0.5  # seconds without changes until the photos are looked at: several years in a row
FIRST_ONES = 4  # slides chosen in a hurry with new settings, before all the photos are compared
ENOUGH = 3  # new slides ready that take the place of those from before
CHOOSING = 0.2  # seconds choosing slides in a row, as whoever presses a button waits meanwhile
LOOKING = -1.0  # instead of when they were looked at, while they are
LOOK_AGAIN = 120  # seconds between two looks at all the photos, if some cannot be read
PATIENCE = 10  # seconds waiting for the photo that was there when it was closed
CLIP = 25  # seconds of a video that are shown
MOST_CLIPS = 150  # kept on the system drive
PEOPLE_EVERY = 60  # seconds between two looks at who appears with whom
SECRET = (
    "on",
    "key",
    "gate_key",
    "phone_key",
    "guest_key",
    "screen_key",
    "pin",
)  # only the computer changes them
AGAIN = {
    "years",
    "trips",
    "scenery",
    "guest_scenery",
    "hidden",
    "avoid",
    "memory",
}  # other photos come
OF_THE_GUESTS = ("guests", "since", "until", "later")  # they change together
SCHEMA = """
CREATE TABLE IF NOT EXISTS shown (photo_id INTEGER PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS again (photo_id INTEGER PRIMARY KEY, at REAL NOT NULL);  -- see seen.py
CREATE TABLE IF NOT EXISTS unwanted (photo_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS birthdays (day TEXT, person_id INTEGER, year INTEGER);
"""


def _make_word() -> str:
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(letters) for _ in range(8))


@dataclass
class Settings:
    """What the user chooses. The guests are only for a while."""

    on: bool = False
    key: str = ""
    gate_key: str = ""  # what is asked for instead of it, once somebody has left the house
    phone_key: str = ""  # in the address of the settings for the phones
    pin: str = ""  # that they have to write once, if there is any
    screen_key: str = ""  # in the address of the other screens, which only look
    guest_key: str = ""  # only for the photos to take home. It changes when they go
    family: list[int] = field(default_factory=list)  # or everyone, if there is nobody
    guests: list[int] = field(default_factory=list)  # everyone who is shown meanwhile
    since: float = 0  # when they came, or when they will
    until: float = 0
    later: dict = field(default_factory=dict)  # settings that change when they come
    years: list[int] = field(default_factory=list)  # only these, or all if there are none
    trips: list[str] = field(default_factory=list)  # the same with the trips
    hidden: list[int] = field(default_factory=list)  # folders whose photos are not shown
    avoid: list[int] = field(default_factory=list)  # people who never have to appear
    everything: bool = False  # without guests, any good photo, even with nobody in it
    seconds: int = 60  # or 0, to share out the time of the guests among their photos
    memory: int = 0  # days that a photo seen is remembered, or 0 for ever
    calm: bool = True  # going through the years little by little
    pairs: bool = True
    pairs_every: int = 30  # minutes
    birthdays: bool = False
    birthdays_every: int = 60
    place: bool = True
    date: bool = True
    clock: bool = False
    scenery: bool = True  # between the photos of a trip, some of the places
    guest_scenery: bool = False  # the same with guests, of the trips where they were
    videos: bool = False
    volume: int = 0  # percentage
    all_photos: bool = False  # whether the guests can look for all theirs, not only those kept
    screens_control: bool = False  # whether the other screens can move on and use the queue
    usual_asked: bool = False  # whether the user was asked who lives in the house
    guest_since: float = 0.0  # when the link of the guests was made
    visited: bool = False  # whether the link of the guests has been used by a visit


@dataclass(frozen=True)
class Photo:
    """A photo that can be shown."""

    id: int
    who: frozenset[int]
    year: int
    taken: str
    title: str
    event: str
    duration: float = 0  # only videos have it
    moments: tuple[float, ...] = ()  # when these people are seen in it
    others: bool = False  # whether it has someone known who was not chosen
    quality: float = 0  # the average of the faces of these people
    extra: int = 0  # how many more people are in it, known or not
    whole: bool = False  # a video that is played from beginning to end
    nobody: bool = False  # nobody known is in it, so it has to be good by itself
    place_in_time: str = ""  # a date like taken, for those that have none

    @property
    def copy(self) -> int:
        """Identify what the television needs: of a video, all of it or only a piece."""
        return -self.id if self.whole else self.id

    @cached_property
    def day(self) -> int:
        """Return its date as a number of days, even if it lacks the day or the month."""
        parts = [
            int(part) for part in (self.place_in_time or self.taken or str(self.year)).split("-")
        ]
        year, month, day = parts + [7, 15][len(parts) - 1 :]
        return year * 365 + month * 30 + day

    @property
    def clip(self) -> tuple[float, float]:
        """Return the second where the best piece of a video begins, and how long it is."""
        length = min(CLIP, self.duration)
        starts = [max(0.0, min(m - 1, self.duration - length)) for m in self.moments] or [0.0]
        inside = [sum(s <= m < s + length for m in self.moments) for s in starts]
        return starts[inside.index(max(inside))], length


@dataclass(frozen=True)
class Slide:
    """One photo, or two with the same people years apart."""

    photos: tuple[Photo, ...]
    birthday: int = 0  # the person whose birthday is today
    asked: bool = False  # whether someone put it in the queue
    picked: bool = False  # whether it is part of what was sent to the television together
    live: bool = False  # whether somebody has just opened it to be seen there
    old: bool = False  # whether it was chosen with other settings: only until there are new ones


def _screenshots(con) -> set[int]:
    """Return the photos with a file named as a screenshot. Its copies are identical."""
    rows = con.execute(
        """SELECT f.photo_id, d.path || '/' || f.path FROM files f
           JOIN folders d ON d.id = f.folder_id WHERE f.state != 3"""
    )
    return {photo for photo, path in rows if is_screenshot(path)}


def short_place(place: str | None) -> str:
    """Return the town, and the country when it is abroad."""
    town, *_, country = (place or "").split(", ") * 2
    return town if country in ("España", town) else f"{town}, {country}"


def is_search(search: dict) -> bool:
    """Tell whether something was asked for."""
    return any(search.get(key) for key in ("who", "many", "years", "place", "choice"))


def find_for_disk(con: sqlite3.Connection, search: dict) -> set[int] | None:
    """Return the photos with some people, of some years and in a place, or None for any."""
    if not is_search(search):
        return None
    if search.get("choice"):
        return find_by_who(con, Choice.read(search))
    who, words = search.get("who", []), words_of(search.get("place", ""))
    first, last = search.get("years") or (0, 9999)
    found = {
        photo
        for photo, year, place in con.execute("SELECT id, year, place FROM album")
        if first <= (year or 0) <= last and (not words or matches(place or "", words))
    }
    many = search.get("many", len(who))  # this computer may not know some of them
    if not many:
        return found
    if not who or not search.get("any", True) and len(who) < many:
        return set()
    rows = con.execute(
        "SELECT photo_id FROM faces WHERE person_id IN (SELECT value FROM json_each(?))"
        " GROUP BY photo_id HAVING COUNT(DISTINCT person_id) >= ?",
        (json.dumps(who), 1 if search.get("any", True) else len(who)),
    )
    return found & {photo for (photo,) in rows}


def rest_of_place(place: str, trip: str) -> str:
    """Leave out of a place what the name of its trip already says."""
    said = f" {fold(trip)} "
    parts = [part for part in place.split(", ") if part and f" {fold(part)} " not in said]
    return ", ".join(parts) if not trip or place.split(", ")[0] in parts else ""


def write_date(taken: str | None, year: int | None) -> str:
    """Write a date that may lack the day or the month: 'diciembre de 2018'."""
    if taken and len(taken) >= 7:
        return f"{MONTHS[int(taken[5:7]) - 1]} de {taken[:4]}"
    return str(year or "")


def _moments(seconds: str) -> tuple[float, ...]:
    """Return the seconds of a video when some faces are seen, without repeating them."""
    parts = [json.loads(part) for part in json.loads(seconds) if part]
    return tuple(sorted({moment for part in parts for moment in part}))


def load_photos(
    con,
    people: Iterable[int],
    videos: bool = False,
    hidden: Iterable[int] = (),
    avoid: Iterable[int] = (),
    anyone: bool = False,
) -> dict[int, Photo]:
    """Return the photos with some of these people, one of each group of almost equal ones.

    The screenshots are left out: they are only shown when someone asks for them. With anyone, it
    also returns the photos with nobody known, unless their faces came out badly.
    """
    marks = ",".join(str(int(person)) for person in people) or "NULL"
    never = ",".join(str(int(person)) for person in avoid) or "NULL"
    away = ",".join(str(int(folder)) for folder in hidden) or "-1"
    rows = con.execute(
        f"""SELECT p.id, COALESCE(p.stack, p.id), p.year, p.taken, p.place, p.path,
                   GROUP_CONCAT(DISTINCT f.person_id), p.duration, JSON_GROUP_ARRAY(f.seconds),
                   p.id IN (SELECT o.photo_id FROM faces o JOIN people n ON n.id = o.person_id
                            WHERE n.id NOT IN ({marks}) AND n.name NOT GLOB 'Grupo [0-9]*'),
                   AVG(f.quality),
                   (SELECT COUNT(*) FROM faces o WHERE o.photo_id = p.id
                    AND COALESCE(o.w, {FAR}) >= {FAR // 2}
                    AND COALESCE(o.quality, {POOR}) >= {POOR})
            FROM album p JOIN faces f ON f.photo_id = p.id
            WHERE f.person_id IN ({marks})
              AND EXISTS (SELECT 1 FROM files x JOIN folders d ON d.id = x.folder_id AND d.active
                          WHERE x.photo_id = p.id AND x.state != 3 AND d.id NOT IN ({away}))
              AND (p.duration IS NOT NULL AND {int(videos)} OR p.duration IS NULL
                AND COALESCE(f.w, {FAR}) >= {FAR} AND COALESCE(f.quality, {POOR}) >= {POOR})
              AND COALESCE(p.stack, p.id) NOT IN (
                SELECT COALESCE(o.stack, o.id) FROM unwanted u JOIN photos o ON o.id = u.photo_id)
              AND p.id NOT IN (SELECT photo_id FROM faces
                               WHERE person_id IN ({never}) AND photo_id IS NOT NULL)
            GROUP BY p.id"""
    ).fetchall()
    if anyone:
        rows += con.execute(
            f"""SELECT p.id, COALESCE(p.stack, p.id), p.year, p.taken, p.place, p.path,
                       '', p.duration, '[]', 0, 0, 0
                FROM album p
                WHERE p.hash IS NOT NULL AND (p.duration IS NULL OR {int(videos)})
                  AND EXISTS (
                    SELECT 1 FROM files x JOIN folders d ON d.id = x.folder_id AND d.active
                    WHERE x.photo_id = p.id AND x.state != 3 AND d.id NOT IN ({away}))
                  AND COALESCE(p.stack, p.id) NOT IN (
                    SELECT COALESCE(o.stack, o.id)
                    FROM unwanted u JOIN photos o ON o.id = u.photo_id)
                  AND NOT EXISTS (SELECT 1 FROM faces f
                                  WHERE f.photo_id = p.id AND f.person_id IN ({marks}, {never}))
                  AND COALESCE((SELECT MAX(COALESCE(f.quality, {POOR})) FROM faces f
                                WHERE f.photo_id = p.id), {POOR}) >= {POOR}"""
        ).fetchall()
        plain = _plain(con, [row[0] for row in rows if not row[6]])
        rows = [row for row in rows if row[6] or row[0] not in plain]
    screenshots = _screenshots(con)
    best: dict[int, Photo] = {}
    for item, stack, year, taken, place, path, names, duration, seconds, *more in rows:
        if item in screenshots:
            continue
        others, quality, faces = more
        event = event_name(path)
        when = (taken or str(year))[: 7 if event else 10]
        who = frozenset(int(name) for name in names.split(",") if name)
        photo = Photo(
            id=item,
            who=who,
            year=year or 0,
            taken=taken or "",
            title=short_place(place),
            event=f"{event or path.rpartition('/')[0]} {when}",
            duration=duration or 0,
            moments=_moments(seconds),
            others=bool(others),
            nobody=not who,
            quality=quality or 0,
            extra=max(0, faces - len(who)),
        )
        if stack not in best or len(photo.who) > len(best[stack].who):
            best[stack] = photo
    return {photo.id: photo for photo in best.values()}


def find_taken_out(
    con: sqlite3.Connection, photos: Iterable[int], hidden: Iterable[int], avoid: Iterable[int]
) -> set[int]:
    """Return which of some photos must not be seen: of those people or folders, or unwanted."""
    asked = [json.dumps(list(ids)) for ids in (photos, avoid, hidden)]
    rows = con.execute(
        """SELECT p.id FROM photos p WHERE p.id IN (SELECT value FROM json_each(?)) AND (
             EXISTS (SELECT 1 FROM faces f WHERE f.photo_id = p.id
                     AND f.person_id IN (SELECT value FROM json_each(?)))
             OR NOT EXISTS (SELECT 1 FROM files x JOIN folders d ON d.id = x.folder_id AND d.active
                            WHERE x.photo_id = p.id AND x.state != 3
                              AND d.id NOT IN (SELECT value FROM json_each(?)))
             OR COALESCE(p.stack, p.id) IN (
               SELECT COALESCE(o.stack, o.id) FROM unwanted u JOIN photos o ON o.id = u.photo_id))
        """,
        asked,
    )
    return {photo for (photo,) in rows}


def _plain(con, photos: Iterable[int]) -> set[int]:
    """Return the photos of papers, screens and the like, by how they look."""
    photos = list(photos)
    looks = load_looks(con, photos) if photos else {}
    if not looks:
        return set()
    kinds = np.load(KINDS)
    photos = list(looks)
    seen = np.array([looks[photo] for photo in photos], np.float32)
    plain, good = ((seen @ kinds[k].T.astype(np.float32)).max(axis=1) for k in ("plain", "good"))
    return {photos[i] for i in np.flatnonzero(plain > good)}


def is_sharp(thumb: Path) -> bool:
    """Tell whether a photo is neither blurred nor almost black, from its thumbnail."""
    image = cv2.imread(str(thumb), cv2.IMREAD_GRAYSCALE) if thumb.exists() else None
    if image is None:
        return True  # it is not known
    small = cv2.resize(image, (256, 256), interpolation=cv2.INTER_AREA)
    return cv2.Laplacian(small, cv2.CV_64F).var() >= SHARP and small.mean() >= DARK


def _read_shown(con, days: int = 0) -> dict[int, float]:
    """Return when each photo was seen, or another of its group of almost equal ones.

    The older ones do not count, but they are kept in case the user wants more days.
    """
    return dict(
        con.execute(
            """SELECT p.id, MAX(s.at) FROM shown s JOIN photos o ON o.id = s.photo_id
               JOIN photos p ON p.id = o.id OR p.stack = COALESCE(o.stack, o.id) OR p.id = o.stack
               WHERE s.at >= ? GROUP BY p.id""",
            (time.time() - days * 86400 if days else 0,),
        )
    )


def load_looks(con, photos: Iterable[int] | None = None) -> dict[int, np.ndarray]:
    """Return what is seen in some photos, or in all, as vectors that can be compared."""
    wanted = None if photos is None else set(photos)
    # All in one piece, which goes back whole to the system: thousands of small ones would not
    most = con.execute("SELECT COUNT(*) FROM looks").fetchone()[0]
    most = most if wanted is None else min(most, len(wanted))
    vectors, found = np.empty((most, 768), np.float16), {}
    for photo, vector in con.execute("SELECT photo_id, vector FROM looks WHERE second IS NULL"):
        if (wanted is None or photo in wanted) and photo not in found and len(found) < most:
            vectors[len(found)] = np.frombuffer(vector, np.float16)
            found[photo] = vectors[len(found)]
    return found


class Chooser:
    """Chooses one slide after another for some people."""

    def __init__(
        self,
        photos: dict[int, Photo],
        people: Iterable[int],
        shown: dict[int, float],
        born: dict[int, str] | None = None,
        seen: Counter[int] | None = None,
        congratulated: Iterable[tuple[int, int]] = (),
        guests: Iterable[int] = (),
        looks: dict[int, np.ndarray] | None = None,
        until: float = 0,
        seconds: int = 60,
        since: float = 0,
        everyone: bool = False,
        scenery: Iterable[list[Photo]] = (),
    ) -> None:
        self.videos = {i: photo for i, photo in photos.items() if photo.duration}
        photos = {i: photo for i, photo in photos.items() if not photo.duration}
        if dated := [p.year for p in photos.values() if p.year]:
            # Without a date they are usually old. Far from the rest, they would never come
            photos = {
                i: p if p.year else replace(p, place_in_time=str(min(dated)))
                for i, p in photos.items()
            }
        self.photos = photos
        self.people = sorted(people)
        self.shown = shown  # when each photo was seen for the last time
        self.born = born or {}
        self.seen: Counter[int] = seen or Counter()
        self.congratulated = set(congratulated)  # the person and the year, only today
        self._recent: deque[str] = deque(maxlen=5)
        self.guests = set(guests)
        # Never the family alone while there are guests: better a photo of theirs again
        self._for_guests = bool(self.guests)
        # Photos seen after this moment cannot come. At first, any seen: until nothing else is left
        self._limit = 0.0
        self._ids = [i for i in looks or {} if i in photos]
        self._row = {item: row for row, item in enumerate(self._ids)}
        self._days = np.array([photos[i].day for i in self._ids])
        self._looks = np.array([looks[i] for i in self._ids], np.float32) if self._ids else None
        self._mark_what_looks_like_seen(looks or {})
        events: dict[str, list[Photo]] = {}
        for photo in photos.values():
            events.setdefault(photo.event, []).append(photo)
        self._unprocessed = {
            name: [p for p in some if p.id not in self._row]
            for name, some in events.items()
            if looks is not None
        }
        self._events = sorted(events.values(), key=lambda some: some[0].day)
        self.now = 0  # the day of the event being shown
        self._goal = 0  # the day it walks towards
        self._way = 1
        self._years: Counter[int] = Counter()  # how many photos of each one have come
        self._rest: list[Photo] = []  # of the same event
        self._of = {p: [i for i, x in photos.items() if p in x.who] for p in self.people}
        self.moments: list[set[int]] = []  # the photos of the guests, together if almost equal
        self._picked: set[int] | None = None  # the best for the guests, if not all of them fit
        self._since, self._until = since, until
        # Luck to be chosen, and when to come: the same during a visit, but not the next time
        dice = random.Random(int(since))
        self._luck = {photo: dice.random() for photo in sorted(photos)}
        self._turn_of = dice.random()
        self._everyone = everyone  # nobody was chosen
        self.seconds = seconds or USUAL
        self._trip_of = {photo.id: some for some in scenery for photo in some}
        self.places = {p.id for some in scenery for p in some if p.nobody}
        self._without = 0  # photos of people since the last one of a place
        self._last: Photo | None = None
        if self.guests and until:
            self._spread(until - time.time(), seconds)
        if self._looks is not None:  # from now on it is one photo at a time: half the memory
            self._looks = self._looks.astype(np.float16)

    def _mark_what_looks_like_seen(self, looks: dict[int, np.ndarray]) -> None:
        """Mark the photos like those already seen, even if they were not here at that moment.

        They may be a copy in another folder that has been processed, or recognised, afterwards.
        """
        for one, photo in self._find_alike(looks, [i for i in self.shown if i in looks]):
            self.shown[photo] = max(self.shown[one], self.shown.get(photo, 0))

    def _find_alike(
        self, looks: dict[int, np.ndarray], some: list[int], rows: slice | list[int] = slice(None)
    ) -> Iterator[tuple[int, int]]:
        """Compare some photos with those of here, or a few of them. Return each pair alike."""
        if not self._ids or not some:
            return
        ours, vectors = np.array(self._ids)[rows], self._looks[rows].astype(np.float32, copy=False)
        for start in range(0, len(some), 256):
            part = some[start : start + 256]
            days = np.array([self.photos[i].day if i in self.photos else 0 for i in part])
            likeness = np.array([looks[i] for i in part], np.float32) @ vectors.T
            near = np.abs(days[:, None] - self._days[rows]) <= NEAR
            same = (likeness >= SAME_PHOTO) | near & (likeness >= SAME_SCENE)
            for one, other in zip(*np.nonzero(same), strict=True):
                yield part[one], int(ours[other])

    def find_like(self, photos: set[int], looks: dict[int, np.ndarray]) -> set[int]:
        """Return which of the photos of those looks are almost equal to some of these."""
        rows = [self._row[photo] for photo in photos if photo in self._row]
        return {one for one, _ in self._find_alike(looks, list(looks), rows)} if rows else set()

    def _spread(self, left: float, seconds: int) -> None:
        """Decide how long each photo stays and, if not all of them fit, which are the best."""
        theirs = [p for p in self.photos.values() if p.who & self.guests]
        done: set[int] = set()
        for photo in theirs:
            if photo.id not in done:
                self.moments.append(self.alike(photo.id))
                done |= self.moments[-1]
        new = [m for m in self.moments if min(m) not in self.shown]
        ready = [m for m in self.moments if self._rested(min(m))]
        rested = len(ready)
        # Shared out among the new ones, unless they are too few and others will have to repeat
        count = len(new) if len(new) >= left / SLOWEST else rested
        self.seconds = seconds or round(min(SLOWEST, max(QUICKEST, left / max(1, count))))
        many = int(max(1.0, left / self.seconds))
        if many < rested:
            best = self._best(new if len(new) >= many else ready)
            self._picked = self._some_of_each_size(best, many)

    def count(self, seen: Container[int]) -> dict[str, int]:
        """Count the different photos, and how many have not been seen."""
        moments = self.moments or [{photo} for photo in self.photos]
        new = sum(not any(photo in seen for photo in moment) for moment in moments)
        return {"photos": len(moments), "new": new}

    def _points(self, photo: Photo) -> float:
        """Count the people in a photo. Those of the house are worth much less than the guests."""
        return len(photo.who & self.guests) + len(photo.who - self.guests) / 4

    def _some_of_each_size(self, best: list[int], many: int) -> set[int]:
        """Return the best photos, with some of few people and more of many."""
        sizes: list[list[int]] = [[] for _ in SIZES]
        for photo in best:
            sizes[min(len(SIZES), int(self._points(self.photos[photo]))) - 1].append(photo)
        some = []
        for ids, share in zip(sizes, SIZES, strict=True):
            some += ids[: round(many * share)]
        chosen = set(some)
        rest = [i for ids in reversed(sizes) for i in ids if i not in chosen]
        return set((some + rest)[:many])

    def _best(self, moments: list[set[int]]) -> list[int]:
        """Sort the best photo of each moment, so that there are as many of each guest."""

        def worth(photo: Photo) -> float:
            clear = min(1.0, max(0.0, (photo.quality - POOR) / 8))
            return self._points(photo) * (0.5 + clear) * (1 + self._luck[photo.id])

        theirs = [
            [p for i in m if (p := self.photos.get(i)) and p.who & self.guests] for m in moments
        ]
        ones = [max(some, key=worth) for some in theirs if some]
        if not ones:
            return []
        guests = sorted(self.guests)
        there = np.array([[guest in photo.who for guest in guests] for photo in ones], float)
        there /= there.sum(axis=1, keepdims=True)
        value = np.array([worth(photo) for photo in ones])
        years = np.array([photo.year for photo in ones])
        # A year with many photos has more, but not as many times more
        _, group, sizes = np.unique(years, return_inverse=True, return_counts=True)
        share = np.sqrt(sizes / np.median(sizes))[group]
        times, seen = np.zeros(len(guests)), np.zeros(len(ones))
        found = []
        for _ in ones:  # whoever has the fewest goes first, and so does each year
            best = int(np.argmax(value * (there @ (1 / (1 + times))) / (1 + seen / share / 40)))
            found.append(ones[best].id)
            value[best] = -1
            times += there[best] > 0
            seen += years == years[best]
        return found

    def _rested(self, photo: int) -> bool:
        return self.shown.get(photo, 0) < time.time() - REST

    def _can_come(self, photo: int) -> bool:
        """Whether a photo has not been seen or, if all of them have, was long ago."""
        return self.shown.get(photo, 0) <= self._limit

    def _set_limit(self) -> None:
        """Let photos repeat only when all of them have been seen: the oldest ones first."""
        there = self.guests if self._for_guests else self.people
        some = self.photos or self.videos
        times = sorted(
            self.shown.get(i, 0)
            for i, p in some.items()
            if not p.who.isdisjoint(there) or self._everyone and not self._for_guests
        )
        soon = time.time() - REST
        self._limit = min(times[len(times) // 3], soon) if times and times[0] else 0.0

    def choose(
        self, calm: bool = True, pair: bool = False, birthday: bool = False, video: bool = False
    ) -> Slide | None:
        """Return the next slide, or None if there is no photo of these people."""
        if self.is_empty_for_guests:
            return None  # never those of the house instead
        slide = self._birthday() if birthday else None
        if not slide and not pair:
            slide = self._place()
        if not slide and pair:
            slide = self._pair()
        if not slide and video and self.videos:
            slide = self._video(calm)
        if not slide and calm:
            slide = self._near()
        slide = slide or self._single()
        for photo in slide.photos if slide else ():
            self.seen.update(photo.who)
            self._years[photo.year] += 1
            self.mark(photo.id)
            self._recent.append(photo.event)
            self._last = photo
            self._without = 0 if photo.id in self.places else self._without + 1
        return slide

    @property
    def is_empty_for_guests(self) -> bool:
        """Whether there are guests, and no photo of any of them."""
        return bool(self.guests) and not any(self._of.get(guest) for guest in self.guests)

    def _place(self) -> Slide | None:
        """Return a photo of the place where the last ones were taken, once in a while."""
        if self._without < PLACE_EVERY or not self._last or self._last.id not in self._trip_of:
            return None
        some = [p for p in self._trip_of[self._last.id] if p.id in self.places]
        some = [p for p in some if self._can_come(p.id)]
        if not some:
            return None
        # The closest in time, and not always the first one of the day
        near = min(abs(p.day - self._last.day) for p in some)
        some = [p for p in some if abs(p.day - self._last.day) == near]
        return Slide((random.choice(some),))

    def alike(self, photo: int) -> set[int]:
        """Return the photos of the same moment, this one included."""
        if photo not in self._row:  # not processed: any of the same event may be alike
            return {photo} | {p.id for p in self._unprocessed.get(self._event_of(photo), ())}
        row = self._row[photo]
        likeness = compare(self._looks, self._looks[row])
        near = np.abs(self._days - self._days[row]) <= NEAR
        same = (likeness >= SAME_PHOTO) | near & (likeness >= SAME_SCENE)
        return {photo} | {self._ids[i] for i in np.flatnonzero(same)}

    def _event_of(self, photo: int) -> str:
        return self.photos[photo].event if photo in self.photos else ""

    def mark(self, photo: int) -> None:
        """Remember that a photo, and those of the same moment, need not come soon."""
        self.shown.update(dict.fromkeys(self.alike(photo), time.time()))

    def _is_time(self, photo: int) -> bool:
        """Whether a photo can come already: they are shared out until the guests leave."""
        if not self._since < self._until:
            return True
        passed = (time.time() - self._since) / (self._until - self._since)
        # Evenly spread, and always the same in a visit
        turn = (photo * 0.6180339887 + self._turn_of) % 1
        return turn <= FIRST + (1 - FIRST) * passed

    def _wanted(
        self, photos: Iterable[Photo], early: bool = False, everything: bool = False
    ) -> list[Photo]:
        """Return the photos that can come now: rested and, in their turn, of the guests.

        Those can also come early, before their time, or be any of them and not only the best.
        """
        return [
            photo for photo in photos
            if self._can_come(photo.id)
            # With guests, the photos of the family are of them alone, not of other relatives
            and (not self.guests or photo.who & self.guests
                 or not self._for_guests and not photo.others)
            and (not self._for_guests or (early or self._is_time(photo.id))
                 and (everything or self._picked is None or photo.id in self._picked))
        ]  # fmt: skip

    def _turn(self, photos: Iterable[Photo]) -> int:
        """Return who has been seen the least, among those who are in these photos."""
        there = set().union(*(photo.who for photo in photos))
        people = there & self.guests if self._for_guests else there
        return min(people or there or {0}, key=lambda p: (self.seen[p], random.random()))

    def _company(self, photo: Photo, turn: int) -> float:
        """Return how good the people in a photo are for now."""
        if self._everyone or self._for_guests:  # otherwise it would be always the same ones
            people = photo.who if self._everyone else photo.who & self.guests
            fresh = [1 / (1 + self.seen[person]) for person in people] or [0.5]
            return sum(fresh) / max(1, len(fresh)) * (1 + (turn in photo.who))
        return len(photo.who) + 2 * (turn in photo.who)

    def _near(self) -> Slide | None:
        """Return a photo of the same event as the last one, or of another not far in time."""
        if not self._rest:
            event = self._next_event()
            self._rest = self._some_of(event) if event else []
        return Slide((self._rest.pop(0),)) if self._rest else None

    def _next_event(self) -> list[Photo] | None:
        """Return the photos that can come of an event close to the last one.

        It walks towards a year with small steps and, once there, towards another one, so that
        it goes up and down through all the years.
        """
        events = self._usable()
        if not events:
            return None
        turn = self._turn(photo for event in events for photo in event)
        if not self.now or not self._goal or (self._goal - self.now) * self._way <= 0:
            self._choose_goal(events, turn)
        if not self.now:
            return min(events, key=lambda e: abs(e[0].day - self._goal))
        near = self._ahead(events)
        for everything in (False, True):  # better any photo on the way than a jump of years
            if self._gap(near) > 2 * STEP:
                more = [e for v in self._events if (e := self._wanted(v, True, everything))]
                near = min(near, self._ahead(more), key=self._gap)
        if not near:  # nothing is left on the way
            self._choose_goal(events, turn)
            near = self._ahead(events) or events
        some = [e for e in near if LEAST <= abs(e[0].day - self.now) <= STEP]
        some = some or [min(near, key=lambda e: abs(e[0].day - self.now))]

        def worth(event: list[Photo]) -> float:
            company = max(self._company(p, turn) for p in event)
            new = sum(p.id not in self.shown for p in event) / len(event)
            return company * (0.1 + new) * random.uniform(0.5, 1)

        return max(random.sample(some, min(2 * TRIES, len(some))), key=worth)

    def _usable(self) -> list[list[Photo]]:
        """Return the photos that can come, with their event."""
        self._set_limit()
        for early, everything in ((False, False), (True, False), (True, True)):
            events = [e for v in self._events if (e := self._wanted(v, early, everything))]
            if events:
                break
        return events

    def _ahead(self, events: list[list[Photo]]) -> list[list[Photo]]:
        return [e for e in events if (e[0].day - self.now) * self._way > 0]

    def _gap(self, events: list[list[Photo]]) -> float:
        return min((abs(e[0].day - self.now) for e in events), default=math.inf)

    def _choose_goal(self, events: list[list[Photo]], turn: int) -> None:
        """Choose where to walk to: a year seen little, with whoever has been seen the least."""
        theirs = [e for e in events if any(turn in p.who for p in e)] or events
        far = [e for e in theirs if abs(e[0].day - self.now) >= WALK] or theirs
        some = random.sample(far, min(2 * TRIES, len(far)))
        self._goal = min(some, key=lambda e: self._years[e[0].year])[0].day
        self._way = 1 if self._goal > self.now else -1

    def go_on(self, before: "Chooser") -> None:
        """Go on from where another one was."""
        self.now, self._goal, self._way = before.now, before._goal, before._way
        self._years = before._years
        self._last, self._without = before._last, before._without

    def _some_of(self, event: list[Photo]) -> list[Photo]:
        """Return some photos of an event, in order and of different moments.

        They are two or three, and more in days like a wedding: it goes past them only a few times.
        """
        self.now = event[0].day
        day = [p for other in self._events if abs(other[0].day - self.now) <= 1 for p in other]
        crowd = self._wanted(day, early=True, everything=True)
        more = min(6, len(crowd) // CROWD)
        event = crowd if more else event
        turn = self._turn(event)
        left = sorted(event, key=lambda p: -self._company(p, turn) * random.uniform(0.5, 1))
        some: list[Photo] = []
        many = random.choice((2, 3)) + more
        while left and len(some) < many:
            some.append(left[0])
            same = self.alike(left[0].id)
            left = [photo for photo in left if photo.id not in same]
        return sorted(some, key=lambda p: (p.taken, p.id))

    def _oldest(self, items: list[int], share: float = 0.3) -> list[int]:
        """Return the photos not seen for longest: those never seen, while there are enough."""
        new = [i for i in items if i not in self.shown]
        if len(new) >= 3:
            return new
        most = max(3, int(len(items) * share))
        return sorted(items, key=lambda i: self.shown.get(i, 0))[:most]

    def _single(self) -> Slide | None:
        if self._for_guests and not any(self._of.get(p) for p in self.guests):
            self._for_guests = False
        self._set_limit()
        # With few photos all may have just been seen, also those with nobody known: they repeat
        seen = not any(map(self._can_come, self.photos))
        if not any(self._of.values()) or seen and self._everyone and not self._for_guests:
            return self._again()
        there = self.guests if self._for_guests else self.people
        every = [photo for photo in self.photos.values() if not photo.who.isdisjoint(there)]
        # The turn of whoever has been seen the least, in the best company
        pool = [photo for photo in every if self._can_come(photo.id)] or every
        turn = self._turn(pool)
        items = [photo.id for photo in pool if turn in photo.who]
        items = self._oldest(items)
        some = random.sample(items, min(TRIES, len(items)))

        def worth(item: int) -> float:
            photo = self.photos[item]
            again = 0.3 if photo.event in self._recent else 1
            return len(photo.who) * again * random.uniform(0.7, 1)

        return Slide((self.photos[max(some, key=worth)],))

    def _again(self) -> Slide | None:
        """Return one of the photos not seen for longest, whoever is in it."""
        # Those almost equal are marked at once: without luck it would be always the first ones
        oldest = self._oldest(random.sample(list(self.photos), len(self.photos)))
        return Slide((self.photos[random.choice(oldest)],)) if oldest else None

    def _pair(self) -> Slide | None:
        """Return the same people in two photos years apart, without anyone else if possible."""
        apart = self._years_apart(alone=True) or self._years_apart(alone=False)
        if not apart:
            return None
        # Together is better than alone, and whoever has been seen the least goes first
        who = max(
            apart,
            key=lambda w: (
                (min(len(w), 3) + 1) * random.uniform(0.4, 1)
                / (1 + min(self.seen[p] for p in w) / (1 + max(self.seen.values(), default=0)))
            ),
        )  # fmt: skip
        items = self._oldest(apart[who], 0.5)
        random.shuffle(items)
        first = self.photos[items[0]]
        others = [i for i in apart[who] if abs(self.photos[i].year - first.year) >= APART]
        if not others:
            return None
        second = self.photos[random.choice(self._oldest(others, 0.5))]
        return Slide(tuple(sorted((first, second), key=lambda photo: photo.year)))

    def _years_apart(self, alone: bool) -> dict[frozenset[int], list[int]]:
        """Return the photos of the same people that are of years far from each other."""
        groups: dict[frozenset[int], list[int]] = {}
        for item, photo in self.photos.items():
            wrong = alone and photo.extra or self._for_guests and not photo.who & self.guests
            if photo.who and photo.year and not wrong and self._can_come(item):
                groups.setdefault(photo.who, []).append(item)
        years = {who: [self.photos[i].year for i in items] for who, items in groups.items()}
        return {w: items for w, items in groups.items() if max(years[w]) - min(years[w]) >= APART}

    def _video(self, calm: bool) -> Slide | None:
        """Return a video. They repeat, like the photos, only when all the photos have been seen."""
        self._set_limit()
        items = [
            i
            for i, v in self.videos.items()
            if (v.who & self.guests or not self._for_guests) and self._can_come(i)
        ]
        if not items:
            return None
        if calm and self.now:
            items = sorted(items, key=lambda i: abs(self.videos[i].day - self.now))[:20]
        items = self._oldest(items)
        some = random.sample(items, min(TRIES, len(items)))
        return Slide((self.videos[max(some, key=lambda i: len(self.videos[i].who))],))

    def _birthday(self) -> Slide | None:
        """Return whose birthday is today, one photo for each year, and only once a day."""
        today = date.today().isoformat()[4:]
        left: dict[int, dict[int, list[int]]] = {}
        for person, born in self.born.items():
            if self.guests and person not in self.guests:
                continue
            for item in self._of.get(person, ()) if born[4:] == today else ():
                year = self.photos[item].year
                if year and (person, year) not in self.congratulated:
                    left.setdefault(person, {}).setdefault(year, []).append(item)
        if not left:
            return None
        person = max(left, key=lambda p: len(left[p]))
        year = min(left[person])
        self.congratulated.add((person, year))
        item = random.choice(self._oldest(left[person][year]))
        return Slide((self.photos[item],), birthday=person)


class Saver:
    """The screensaver: what is on, what comes next, and what the user wants."""

    def __init__(self, database: Path, media: Media, trips: Trips | None = None) -> None:
        self._media, self.database = media, database
        self._kept = Kept(media.path("kept", 0).parents[1])
        self._lock = threading.RLock()
        db.connect(database).close()
        # Used by several threads, always with the lock
        self._con = db.join(database, any_thread=True)
        self._con.executescript(SCHEMA)
        known = db.read_setting(self._con, "saver", {})
        if "birthdays_every" not in known:
            known.pop("birthdays", None)  # it used to be on without asking
        self.is_new = not known  # nobody has chosen anything yet
        self.settings = usual = Settings()
        for name, value in known.items():
            kind = type(getattr(usual, name, None))
            if isinstance(value, (int, float) if kind in (int, float) else kind):  # or damaged
                setattr(self.settings, name, value)
        # What the database says, to notice when somebody else changes it
        self._written = self._saved("saver")
        self._were = asdict(self.settings)
        self._missing: list[Path] = []
        self.absent = False  # whether the disk of the photos is not plugged in: see app.py
        self.settings.phone_key = self.settings.phone_key or secrets.token_urlsafe(6)
        # Someone may have to write it, so without letters that look like others
        self.settings.screen_key = self.settings.screen_key or _make_word()
        if "screen_key" not in known:
            self._save()  # it has to be always the same
        self.secret = self._keep_secret()  # to recognise the phones: it is never told
        self._queue: deque[Slide] = deque()
        self._current: Slide | None = None
        self._stay = 0.0  # seconds that it is shown
        self._seen: set[int] = set()  # photos that the television has shown, not those coming
        self._past: deque[Slide] = deque(maxlen=REMEMBERED)
        self._since = 0.0
        self._watched = 0.0
        self._paused = True  # until a television asks for them, or someone presses play
        self._left_alone = True  # whether no television is showing them
        self._gone = 0.0  # seconds that the slide had been shown when it was paused
        self._chooser: Chooser | None = None
        self._trips = trips or Trips()
        self._for: tuple = ()
        self._show = replace(self.settings)  # those that the chooser was made with
        self._rough = False  # whether it was made in a hurry, without comparing the photos
        self._loaded = 0.0  # when it was made, LOOKING meanwhile, or 0 to make it again
        self._noticed: tuple = ()  # the last settings that made it start again
        self._how: tuple = ()  # the same with those that only change the order
        self._changed = 0.0  # when the settings changed for the last time
        self._filling = False  # whether there are more slides to choose
        self._place = self._read_place()  # what was on the screen when the program was closed
        self._was_paused = bool(self._place.get("paused"))  # before the television left
        self._closed_at = float(self._place.get("at") or 0)
        self._first: Slide | None = None  # the same, until there is a copy of it
        self._resumed = False  # whether that has already been looked at
        self._place_at = 0.0
        self._lost: set[int] = set()
        # What other computers of the house can give now, by its contents: see share.py
        self.near: Callable[[], set[str]] = set
        self._ready: set[int] = set()  # photos with a copy on the system drive
        self._loading: set[int] = set()
        self._people_list: list[dict] = []
        self._people_of: tuple = ()  # what the list was made from, and when
        self._people_at = 0.0
        self._code_until = 0.0
        self._sent = 0  # how many photos were sent together to the television
        self._awaited = 0, 0.0  # what was asked for and is not ready, and since when
        self._begins = False  # whether they have to come now, without waiting
        self._ended = 0.0  # when the last one ended
        self._called: dict[int, str] = {}  # of which trip each photo is
        self._called_of: object = None
        self.labels: Labels | None = None  # what tells each trip from the others
        self._live: tuple[str, str, float] | None = None  # who, their name and the last news
        self._borrowed = 0  # the last picture that came from another computer
        self._televisions: dict[str, tuple[float, int]] = {}  # when each one asked: see hear
        self._leader = ""
        self._disk: dict = {}  # what the television says about its disk
        self._disk_at = 0.0
        self._whole: dict[int, Path] = {}  # the files of the videos that are played whole
        self._birthday_on = read_setting(self._con, "birthday_on", "")
        self._mending = threading.Lock()  # several screens may ask for the same copy
        self._planned = 0  # slides chosen since the screensaver was turned on
        self._threads: list[threading.Thread] = []
        self.elsewhere: Callable[[], tuple[str, str] | None] = lambda: None  # see share.py
        self.take: Callable[[], None] = lambda: None
        self._sent_at = 0.0  # when the last photo went to its disk
        self._noted = 0.0  # when the disk of the television was written down as complete
        self._received = False  # whether what is done when the guests come was done
        self._goes_alone = 0.0  # when it was asked to go on with its disk
        self._wants: tuple[float, list[str]] = 0.0, []  # when somebody asked for which ones
        self._taken = 0.0  # when the television was asked to come here

    # What the user does

    def hand_over(self, address: str) -> dict:
        """Send the television to another computer of the house. Return who is visiting."""
        with self._lock:
            with self._con:
                self._con.execute("INSERT OR REPLACE INTO settings VALUES ('go', ?)", (address,))
            guests = self._names(self.settings.guests) if self._guests() else []
            return {"guests": guests, "until": self.settings.until}

    def stay_here(self) -> None:
        """Show the photos of this computer again."""
        with self._lock, self._con:
            self._con.execute("DELETE FROM settings WHERE key = 'go'")
        self._taken = time.time()

    def was_let_in(self) -> None:
        """Note that the television accepts this computer."""
        with self._lock, self._con:
            self._con.execute("DELETE FROM settings WHERE key = 'tv_new'")

    @property
    def gone_to(self) -> str:
        """The page of the computer that has the television now, or nothing."""
        with self._lock:
            return self._saved("go")

    def turn_on(self, on: bool) -> None:
        """Start or stop preparing photos."""
        with self._lock:
            self.settings.on = on
            self._save()
        if on and not any(thread.is_alive() for thread in self._threads):
            # Two, so that a damaged photo does not stop the others
            self._threads = [threading.Thread(target=self._prepare, daemon=True) for _ in "ab"]
            # And one only for what somebody asked for, who is waiting for it
            self._threads.append(threading.Thread(target=self._prepare, args=(True,), daemon=True))
            self._threads.append(threading.Thread(target=self._keep_looking, daemon=True))
            for thread in self._threads:
                thread.start()

    @property
    def hungry(self) -> bool:
        """Whether it is short of photos, and the disk should be left for it."""
        with self._lock:
            if not self.settings.on or time.time() - self._watched > WATCHING:
                return False
            if self._is_preparing:
                return True
            return sum(self._is_ready(slide) and not slide.old for slide in self._queue) < 5

    def change(self, **values) -> None:
        """Change some settings."""
        log.info("Settings changed: %s", ", ".join(sorted(values)))
        with self._lock:
            for name, value in self._checked(values).items():
                setattr(self.settings, name, value)
            if values.get("trips"):
                with self._con:
                    self._con.execute(
                        "INSERT OR REPLACE INTO settings VALUES ('trips_since', ?)", (time.time(),)
                    )
            self._save()
            if values.keys() & AGAIN:
                self._start_again()

    @staticmethod
    def _checked(values: dict) -> dict:
        """Return some settings as they are stored, or complain."""
        known = {}
        for name, value in values.items():
            kind = type(getattr(Settings(), name, None))
            if name in SECRET + OF_THE_GUESTS or not isinstance(value, kind):
                raise ValueError(f"wrong setting: {name}")
            if name == "volume" and not 0 <= value <= 100:
                raise ValueError("wrong volume")
            least = 0 if name in ("seconds", "memory") else 1
            if name.endswith(("_every", "seconds", "memory")) and value < least:
                raise ValueError(f"wrong setting: {name}")
            if name == "trips" and not all(isinstance(key, str) for key in value):
                raise ValueError("wrong trips")
            if name in ("years", "hidden", "avoid"):
                value = sorted({int(item) for item in value})
            known[name] = value
        return known

    def expect_guests(
        self, people: list[int], since: float, until: float, later: dict | None = None
    ) -> None:
        """Show some guests from one moment to another, with other settings from then on."""
        now, day = time.time(), 24 * 3600
        since = since or now  # they are here
        if not people or not now - 60 < since < until <= since + day or since > now + day:
            raise ValueError("wrong moment")
        later = self._checked(later or {})
        with self._lock:
            show = self.settings
            if self._guests() and since < now + 5:  # they are already here: it is only changed
                show.guests, show.until, show.later = sorted({int(p) for p in people}), until, later
                self._received = False
                self._welcome()
                self._start_again()
                return
            show.guests, show.since, show.until = sorted({int(p) for p in people}), since, until
            show.later = later
            self._save()

    def estimate(self, people: list[int], since: float, until: float) -> dict[str, int]:
        """Count the photos for some guests, and the time for each one if it is automatic."""
        with self._lock:
            show = replace(self.settings)
            away, home = [p for p in self._away() if p not in people], self._home()
        con = db.join(self.database)  # it takes a while: without the lock
        try:
            photos = load_photos(con, people, False, show.hidden, show.avoid + away)
            photos = self._chosen_ones(con, photos, show)
            shown = _read_shown(con, show.memory)
            looks = load_looks(con, photos.keys() | shown.keys())
        finally:
            con.close()
        now = time.time()
        guests = [person for person in people if person not in home] or people
        chooser = Chooser(photos, people, shown, guests=guests, looks=looks,
                          until=now + max(60.0, until - since), seconds=0, since=now)  # fmt: skip
        return chooser.count(chooser.shown) | {"seconds": chooser.seconds}

    def usual_photos(self, now: bool = False, search: dict | None = None) -> list[Photo]:
        """Return the photos of when there are no guests, for a television without the computer.

        They are chosen as when its disk was prepared, unless it is asked with what there is now.
        If the user made a search for it, they are all the good ones that it finds.
        """
        search = self.disk_search if search is None else search
        with self._lock:
            show = replace(self.settings)
            if not now and (kept := read_setting(self._con, "disk_show", {})):
                known = {name: kept[name] for name in DISK_SHOW if name in kept}
                family = read_setting(self._con, "disk_family", [])
                show = replace(show, **known, family=family)
            if is_search(search):
                show = replace(show, everything=True, years=[], trips=[])
            away = [person for person in self._all_away() if person not in show.family]
            people = [p["id"] for p in self._people()]
            away = [person for person in away if person not in search.get("who", [])]
        family = [] if show.everything else show.family
        con = db.join(self.database)  # it takes a while: without the lock
        try:
            photos, scenery = self._load_usable(con, family or people, show, away, True)
            photos |= {photo.id: photo for some in scenery for photo in some}
            found = find_for_disk(con, search)
        finally:
            con.close()
        if found is not None:
            photos = {i: photo for i, photo in photos.items() if i in found}
        return sorted(photos.values(), key=lambda photo: (photo.day, photo.id))

    @property
    def disk_people(self) -> list[int]:
        """Who can be chosen as a guest in a television without the computer."""
        with self._lock:
            chosen = set(read_setting(self._con, "disk_people", []))
            return [p["id"] for p in self._people() if p["id"] in chosen]

    def choose_disk_people(self, people: list[int]) -> None:
        """Say who can be a guest without the computer."""
        with self._lock, self._con:
            self._con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('disk_people', ?)", (json.dumps(people),)
            )

    @property
    def disk_folders(self) -> dict[str, dict]:
        """The folders of each computer that go to the disk: see disk.py. All, if it is not said."""
        with self._lock:
            return read_setting(self._con, "disk_folders", {})

    @property
    def disk_search(self) -> dict:
        """What the photos of the disk have to be: see find_for_disk. Empty if it was not said."""
        with self._lock:
            who = read_setting(self._con, "disk_who", [])
            search = read_setting(self._con, "disk_search", {})
            without = read_setting(self._con, "disk_out", [])
            return search | {"who": who, "without": without} if search else {}

    @property
    def disk_choice(self) -> Choice:
        """The same, as it is asked now: all, less what was taken out."""
        search, folders = self.disk_search, self.disk_folders
        if search.get("choice"):
            return Choice.read(search | {"folders": folders})
        known = search.get("who") or []  # until version 1.49, who had to be was what was chosen
        with self._lock:
            without = [p["id"] for p in self._people() if p["id"] not in known] if known else []
        years = search.get("years")
        return Choice(folders, tuple(without), not known, not known, years and tuple(years))

    def choose_disk(self, choice: Choice) -> None:
        """Say what the disk of the television has."""
        told = choice.write()
        folders, without = told.pop("folders"), told.pop("without")
        rows = [
            ("disk_folders", json.dumps(folders)),
            ("disk_search", json.dumps(told | {"choice": 1})),
            ("disk_out", json.dumps(without)),
            ("disk_who", "[]"),
        ]
        with self._lock, self._con:
            self._con.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", rows)

    def choose_disk_search(self, search: dict) -> None:
        """Say what the photos of the disk have to be, now and when there are new ones."""
        who = sorted(search.get("who", []))
        kept = {key: value for key, value in search.items() if key != "who"} | {"many": len(who)}
        kept = kept if is_search(search) else {}
        rows = [("disk_search", json.dumps(kept)), ("disk_who", json.dumps(who))]
        with self._lock, self._con:
            self._con.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", rows)

    def choose_disk_folders(self, folders: dict[str, dict]) -> None:
        """Say which folders go to the disk."""
        with self._lock, self._con:
            self._con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('disk_folders', ?)", (json.dumps(folders),)
            )

    def photos_of(self, people: list[int]) -> list[Photo]:
        """Return the photos that some people would see as guests."""
        with self._lock:
            show = replace(self.settings, trips=[], years=[])
        con = db.join(self.database)
        try:
            photos, _ = self._load_usable(con, people, show, [], False)
        finally:
            con.close()
        return sorted(photos.values(), key=lambda photo: (photo.day, photo.id))

    def list_people(self) -> tuple[list[dict], list[dict]]:
        """Return everyone with a name, and the groups they are in."""
        with self._lock:
            return self._people(), self._families()

    def _welcome(self) -> None:
        """Do what has to be done when the guests come and when they go."""
        here = bool(self._guests())
        if here == self._received:
            return
        self._received = here
        before = read_setting(self._con, "before_visit", {})
        if here:
            self._change_link()
            # What was sent to the television was for whoever was here then
            guests = set(self._visiting())
            self._queue = deque(
                s for s in self._queue
                if not guests or all(guests & self._who(p.id) for p in s.photos)
            )  # fmt: skip
            for name, value in self.settings.later.items():  # what was left for them
                old = before[name][0] if name in before else getattr(self.settings, name)
                before[name] = [old, value]
                setattr(self.settings, name, value)
        else:
            for name, (old, new) in before.items():
                if getattr(self.settings, name, None) == new:  # else it was changed meanwhile
                    setattr(self.settings, name, old)
            before = {}
        self.settings.later = {}
        self._save()
        with self._con:
            self._con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('before_visit', ?)", (json.dumps(before),)
            )

    def _change_link(self) -> None:
        """Give other guests another link: with the one of before they would be seen."""
        takers = sorted(self._takers())
        before = read_setting(self._con, "last_visit", takers)
        if self.settings.visited and not set(before) <= set(takers):  # or some more have come
            self.empty()
        with self._con:
            self._con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('last_visit', ?)", (json.dumps(takers),)
            )

    def _who(self, photo: int) -> set[int]:
        rows = self._con.execute("SELECT person_id FROM faces WHERE photo_id = ?", (photo,))
        return {person for (person,) in rows}

    def show_people(self, people: list[int]) -> None:
        """Show these people for a while. With nobody, or the usual ones, go back to normal."""
        with self._lock:
            alone = not self.settings.everything and set(people) == set(self.settings.family)
            usual = not people or alone
            leaving = usual and self._guests()  # they are remembered, as they can look for a while
            if usual:
                self.settings.until = time.time() if leaving else 0
                self.settings.later = {}
            elif not self._guests():  # choosing again does not change when they leave
                if not self._expected():
                    self.settings.until = time.time() + VISIT
                self.settings.since = time.time()  # or they have come before their time
            if not leaving:
                self.settings.guests = [] if usual else sorted({int(p) for p in people})
            self._save()
            self._start_again()

    def start_over(self) -> None:
        """Forget everything that has been shown, so that it may come again."""
        with self._lock:
            self._seen.clear()
            with self._con:
                seen.forget(self._con, 0)
                self._con.execute("DELETE FROM birthdays")
            if self._guests():
                self.settings.since = time.time()
            self._save()
            self._start_again()

    def start_over_for_guests(self) -> None:
        """Forget which photos of the guests have been shown, and nothing else."""
        with self._lock:
            if not self._guests():
                raise ValueError("there are no guests")
            if not self._chooser or self._rough or self._for != self._wanted():
                self._look_again()  # they have just come
            guests = json.dumps(self._visiting() or self.settings.guests)
            rows = self._con.execute(  # with the copies, as if one was seen all of them were
                """SELECT id FROM photos WHERE COALESCE(stack, id) IN (
                     SELECT COALESCE(p.stack, p.id) FROM photos p JOIN faces f ON f.photo_id = p.id
                     WHERE f.person_id IN (SELECT value FROM json_each(?)))""",
                (guests,),
            )
            photos = {photo for (photo,) in rows}
            # Also those of the same moments: otherwise these would still count as seen
            looks = load_looks(self._con, _read_shown(self._con).keys() - photos)
            photos |= self._chooser.find_like(photos, looks)
            with self._con:
                seen.forget_photos(self._con, photos)
                self._con.execute(
                    "DELETE FROM birthdays WHERE person_id IN (SELECT value FROM json_each(?))",
                    (guests,),
                )
            self._seen = set(_read_shown(self._con, self.settings.memory))
            self.settings.since = time.time()
            self._save()
            self._start_again()

    def forget_since(self, moment: float) -> None:
        """Forget what has been shown from a moment until now, as if nobody had seen it."""
        if not 0 < moment < time.time():
            raise ValueError("wrong moment")
        with self._lock:
            with self._con:
                seen.forget(self._con, moment)
            self._seen = set(_read_shown(self._con, self.settings.memory))
            self._start_again()

    def was_seen_elsewhere(self) -> None:
        """Know what another computer has shown, or that it has been forgotten there."""
        with self._lock:
            self._seen = set(_read_shown(self._con, self.settings.memory))
            self._loaded = 0  # the next one is chosen with this

    def stay_until(self, moment: float) -> None:
        """Change when the guests leave."""
        if not self._guests() or not 0 < moment - time.time() <= 24 * 3600:
            raise ValueError("wrong moment")
        with self._lock:
            self.settings.until = moment
            self._save()

    def set_usual(self, people: list[int]) -> None:
        """Choose who is shown when there are no guests: those of the house, or everybody."""
        with self._lock:
            if people:  # it is the same list as that group
                old = next((f.name for f in list_families(self._con) if f.home), "")
                save_family(self._con, old, Family(old or HOME, list(map(int, people)), home=True))
            self.settings.family = [int(person) for person in people]
            self._save()
            self._start_again()

    def set_pin(self, pin: str) -> None:
        """Ask for this number to the phones that want to change something, or for none."""
        if pin and not re.fullmatch(r"\d{4,8}", pin):
            raise ValueError("wrong pin")
        with self._lock:
            self.settings.pin = pin
            self._save()

    def is_television(self, ip: str) -> bool:
        """Tell whether it is where one of the televisions of the house is."""
        with self._lock:
            return any(one["ip"] == ip for one in televisions.list_known(self._con))

    def change_keys(self) -> None:
        """Change the addresses that the other computers of the house knew: one has left it."""
        with self._lock:
            self.settings.gate_key = secrets.token_urlsafe(6)
            self.settings.screen_key = _make_word()
            self._save()

    def next(self) -> None:
        """Go to the next slide."""
        with self._lock:
            if self._live:
                self._leave_live()
            else:
                self._advance()

    def previous(self) -> None:
        """Go back to the slide before."""
        with self._lock:
            if self._live:
                self._leave_live()
            before = self._already()
            if before:
                self._begins = False
                while self._past.pop() is not before[-1]:
                    pass  # from before the guests came
                if self._current:
                    self._queue.appendleft(self._current)
                self._set_current(self._whole_again(before[-1]))

    def _whole_again(self, slide: Slide) -> Slide:
        """Return the whole video if only a piece was seen: who goes back to it wants to see it."""
        photo = slide.photos[0]
        if photo.whole or not photo.duration or photo.duration <= CLIP:
            return slide
        film = self._media.film(photo.id, lambda done: False)  # unless it has to be converted
        if not film:
            return slide
        whole = replace(photo, whole=True)
        self._whole[photo.id] = film
        self._ready.add(whole.copy)
        return replace(slide, photos=(whole,))

    def pause(self, paused: bool) -> None:
        with self._lock:
            self._notice()
            self._stop(paused)
            self.keep_place()

    def _stop(self, paused: bool) -> None:
        if paused and not self._paused:
            self._gone = time.time() - self._since
        elif self._paused and not paused:  # the photo or the video goes on where it was
            self._since = time.time() - self._gone
        self._paused = paused

    def reject(self, photo: int, unwanted: bool = True) -> None:
        """Never show a photo again, or allow it again."""
        with self._lock, self._con:
            if not unwanted:
                self._con.execute("DELETE FROM unwanted WHERE photo_id = ?", (photo,))
                self._loaded = 0
                return
            self._con.execute("INSERT OR IGNORE INTO unwanted VALUES (?)", (photo,))
            if self._current and any(p.id == photo for p in self._current.photos):
                self._advance()
            self._forget({photo})

    def keep(self, photos: list[int]) -> None:
        """Keep some photos for the guests or, if they already were, stop keeping them."""
        kept = self.kept()
        if set(photos) <= set(kept):
            for photo in photos:
                self._kept.remove(photo)
            return
        for photo in photos:
            clip = self.clip_path(photo)
            copy = clip if clip.exists() else self._media.get("preview", photo)
            if photo not in kept and copy:
                original = None if copy == clip else self._media.original(photo)
                self._kept.add(photo, copy, original)

    @property
    def shows_code(self) -> bool:
        """Whether the television has to show the code for the guests now."""
        return time.time() < self._code_until

    def show_code(self, shown: bool = True) -> None:
        """Show the code for a moment: it goes away by itself."""
        self.kept()  # the key changes when the photos are old
        self._code_until = time.time() + CODE_SHOWN if shown else 0

    @property
    def is_over(self) -> bool:
        """Whether the guests who have the link have gone. What comes now is not for them."""
        return self.settings.visited and not self._guests()

    @property
    def has_others_coming(self) -> bool:
        """Whether the guests who have the link have gone, and others are expected."""
        return self.is_over and self._expected()

    def empty(self) -> None:
        """Forget the photos of the guests, and what they had scanned."""
        self._kept.empty()
        with self._lock:
            self.settings.guest_key = secrets.token_urlsafe(6)
            self.settings.guest_since = time.time()
            self.settings.visited = False
            self._save()

    # What the screens show

    def kept(self) -> dict[int, Path]:
        """Return the photos to take home and their copies."""
        if self._kept.is_old() or is_from_before(self.settings.guest_since):
            self.empty()
        return self._kept.files()

    def kept_for_guests(self) -> dict[int, Path]:
        """Return those that can be seen: only photos of the guests, until a while after they go."""
        kept = self.kept()
        if not self._latest():
            return kept
        theirs = self.who_is_in(kept)[0]
        return {photo: path for photo, path in kept.items() if theirs.get(photo)}

    def _takers(self) -> set[int]:
        """Return the guests who do not live here: also those to come, or who have just gone."""
        guests = self.settings.guests if self._expected() else self._latest()
        return set(guests) - set(self._home()) - set(self.settings.avoid)

    def _latest(self) -> list[int]:
        """Return the guests who are here, or who were a while ago."""
        show = self.settings
        return show.guests if show.since <= time.time() < show.until + AFTERWARDS else []

    def dates(self, photos: Iterable[int]) -> dict[int, str]:
        """Return when some photos were taken."""
        marks = ",".join(str(int(photo)) for photo in photos)
        with self._lock:
            rows = self._con.execute(f"SELECT id, taken, year FROM photos WHERE id IN ({marks})")
            return {i: write_date(taken, year) for i, taken, year in rows}

    def takers(self) -> list[dict]:
        """Return who can look for all their photos: only the guests."""
        with self._lock:
            self._follow()  # they may have been chosen in another computer
            takers = self._takers()
            return [p for p in self._people() if p["id"] in takers]

    def photos_to_take(
        self, person: int = 0, photo: int = 0, videos: bool = False
    ) -> list[tuple[int, int, int]]:
        """Return the id, year and size of the photos of a guest, or of only one photo."""
        with self._lock:
            show = self.settings
            return self._con.execute(
                """SELECT p.id, COALESCE(p.year, 0), COALESCE(p.size, 0) FROM album p
                   WHERE (?6 OR p.duration IS NULL) AND (?1 = 0 OR p.id = ?1)
                     AND p.id IN (SELECT f.photo_id FROM faces f JOIN people n ON n.id = f.person_id
                                  WHERE NOT n.hidden AND n.name NOT GLOB 'Grupo [0-9]*'
                                    AND (?2 = 0 OR n.id = ?2)
                                    AND n.id IN (SELECT value FROM json_each(?5)))
                     AND p.id NOT IN (SELECT photo_id FROM unwanted)
                     AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.photo_id = p.id
                                     AND f.person_id IN (SELECT value FROM json_each(?3)))
                     AND EXISTS (
                       SELECT 1 FROM files x JOIN folders d ON d.id = x.folder_id AND d.active
                       WHERE x.photo_id = p.id AND x.state != 3
                         AND d.id NOT IN (SELECT value FROM json_each(?4)))
                   ORDER BY 2 DESC, p.taken DESC, p.id""",
                (
                    photo,
                    person,
                    json.dumps(show.avoid),
                    json.dumps(show.hidden),
                    json.dumps(sorted(self._takers())),
                    videos,
                ),
            ).fetchall()

    def who_is_in(self, photos: Iterable[int]) -> tuple[dict[int, list[int]], list[dict]]:
        """Return the people in each of these photos, and who they all are.

        With guests, only them: they do not have to see who else is there.
        """
        marks = ",".join(str(int(photo)) for photo in photos)
        with self._lock:
            takers = self._takers()
            every = not self._latest()
            people = {p["id"]: p for p in self._people() if every or p["id"] in takers}
            rows = self._con.execute(
                f"SELECT DISTINCT photo_id, person_id FROM faces WHERE photo_id IN ({marks})"
            )
            found: dict[int, list[int]] = {}
            for photo, person in rows:
                if person in people:
                    found.setdefault(photo, []).append(person)
        seen = {person for some in found.values() for person in some}
        return found, [p for i, p in people.items() if i in seen]

    def people(self) -> list[int]:
        """Return who is shown now."""
        with self._lock:
            return self._chosen() or [p["id"] for p in self._people()]

    @property
    def is_watched(self) -> bool:
        """Whether a television is showing the photos."""
        return 0 <= time.time() - self._watched < WATCHING  # the clock may have been put back

    @property
    def _is_coming(self) -> bool:
        """Whether the television was just taken, and it is changing of computer."""
        return not self.is_watched and time.time() - self._taken < COMING

    def _chosen(self) -> list[int]:
        if self._guests():
            return self.settings.guests
        return [] if self.settings.everything else self.settings.family

    def watch(self, only_look: bool = False, television: str = "") -> dict:
        """Tell the television what to show. It asks every few seconds.

        The other screens only look, and the photos go on by them just if the television is off.
        One that only shows the time does not even look, so that no photo is lost there.
        """
        with self._lock:
            rests = bool(television) and televisions.rests(self._con, television)
            only_look = only_look or rests
            self._follow()
            now = time.time()
            follows = only_look and self.is_watched
            if not only_look:
                briefly = now - (self._watched or self._closed_at)
                briefly = briefly < (BRIEFLY if self._watched else REOPENED)
                self._watched = now
                if self._left_alone:  # the television is back
                    self._left_alone = False
                    # Who turns it on wants to see them, whatever was done the last time
                    self.pause(self._was_paused and briefly)
                    if self._current and not self._suits(self._current):
                        self._advance()  # the guests have come or gone meanwhile
            self._welcome()
            if self._guests() and not self.settings.visited:
                self.settings.visited = True
                self._save()
            if not follows:
                self._go_on()
            if now - self._place_at > KEEP_EVERY:
                self.keep_place()
            gone = self._gone if self._paused else time.time() - self._since
            # Photos that the television can show by itself while the computer does not answer
            following = [
                self._describe(slide)
                for slide in self._coming()
                if not rests
                and self._is_ready(slide)
                and not any(photo.duration for photo in slide.photos)
            ][:SHOWN_NEXT]
            return {
                "slide": None if rests else self._describe(self._current),
                "next": following,
                "left": max(0.0, self._stay - gone),
                "gone": gone,
                "paused": self._paused,
                "pace": self._seconds(),
                "clock": self.settings.clock,
                "volume": self.settings.volume,
                "code": self.settings.guest_key if self.shows_code else "",
                "code_left": max(0.0, self._code_until - time.time()),
                "ended": time.time() - self._ended < WATCHING,
                "absent": self.absent,
                "guests": self._guests(),
                "until": self.settings.until,
                "visitors": self._visitors(),
                "hush": rests or self._hushes(),
                "rests": rests,
            }

    def _hushes(self) -> bool:
        """Tell whether the television only shows the time: there is nothing that guests may see."""
        chooser = self._chooser
        if self._for != self._wanted() or not chooser or not chooser.is_empty_for_guests:
            return False
        return not self._current and not self._queue

    def _notice(self) -> None:
        """Stop if someone has taken the photos off the television. They can still go on by hand."""
        if not self.is_watched and not self._left_alone:
            self._left_alone, self._was_paused = True, self._paused
            self._stop(True)

    def _go_on(self) -> None:
        """Move on if it is time. Nothing does until a television comes or someone presses play."""
        now = time.time()
        # The clock may have been put back: nothing has to wait for it
        self._watched, self._since = min(self._watched, now), min(self._since, now)
        self._notice()
        if self._live:
            if now - self._live[2] < LIVE_FOR:
                return  # what is there stays until another one is opened
            self._leave_live()
        if self._begins and self._queue and self._is_ready(self._queue[0]):
            self._begins, self._first = False, None
            self._advance()
        elif self._first:
            if self._is_ready(self._first):
                gone, slide, self._first = self._gone, self._first, None
                self._set_current(slide)
                self._gone, self._since = gone, now - gone
                self.keep_place()  # with the moment where the video was
            elif self._loaded > 0 and now - self._loaded > PATIENCE:
                self._first = None
        elif self._resumed and not (self._current or self._left_alone):
            self._advance()  # something has to be seen, even if it is paused
        elif not self._paused and self._resumed:
            if not self._current or now - self._since >= self._stay:
                self._advance()

    def is_near(self, photo: int) -> bool:
        """Tell whether a photo is on the screen, has just been or is coming."""
        with self._lock:
            slides = [self._current, *self._queue]
            if any(p.id == photo for slide in slides if slide for p in slide.photos):
                return True
            return any(p.id == photo for slide in self._already() for p in slide.photos)

    def past(self) -> list[dict | None]:
        """Return what has been shown, for the screens that want to go back by themselves."""
        with self._lock:
            return [self._describe(slide) for slide in self._already()]

    def _already(self) -> list[Slide]:
        """Return the slides before this one. The guests do not see those from before they came."""
        slides = list(self._past)
        if not self._guests() or not self._takers():
            return slides
        theirs = self.who_is_in(p.id for slide in slides for p in slide.photos)[0]
        return [slide for slide in slides if all(p.id in theirs for p in slide.photos)]

    def saw(self, slides: list[int | list[int]]) -> None:
        """Remember what the television has shown by itself. The last one is still on its screen."""
        groups = [slide if isinstance(slide, list) else [slide] for slide in slides]
        if not any(groups):
            return
        with self._lock:
            photos = [int(photo) for group in groups for photo in group]
            if not self._resumed:  # it is still looking at which photos there are
                left = self._place.get("queue", [])
                asked = photos[-1] in [photo for photo, _ in left]
                left = [one for one in left if one[0] not in photos]
                self._place |= {"photos": [int(photo) for photo in groups[-1]], "queue": left}
                self._place |= {"asked": asked, "whole": False, "second": 0}
                self._remember(photos)
                return
            last = Slide(tuple(self._known(int(photo)) for photo in groups[-1]))
            self._remember(photos)
            seen = set(photos)
            self._queue = deque(s for s in self._queue if not seen & {p.id for p in s.photos})
            if self._current:
                self._past.append(self._current)
            self._first = None
            self._ready |= {photo.copy for photo in last.photos}  # the television has it
            self._set_current(last)

    def _remember(self, photos: list[int]) -> None:
        """Write down that some photos, and those almost equal, have been seen now."""
        now = time.time()
        same = {i for photo in photos for i in self._same(photo)}
        self._seen |= same
        with self._con:
            self._con.executemany(
                "INSERT OR REPLACE INTO shown VALUES (?, ?)", [(i, now) for i in same]
            )
        if self._chooser:
            for photo in photos:
                self._chooser.mark(photo)

    def state(self) -> dict:
        """Tell the controls everything they show."""
        with self._lock:
            if not self.is_watched:
                self._go_on()  # someone may have pressed play with no television
            self._follow()
            settings = asdict(self.settings)
            for name in SECRET[1:]:
                settings.pop(name)
            slides = [self._describe(slide) for slide in self._coming()[:SHOWN_NEXT]]
            if self.settings.trips:  # without those whose photos are not here any more
                trips = self._trips.list(self._con)
                settings["trips"] = [key for key in settings["trips"] if find_again(key, trips)]
            return settings | {
                "watching": self.is_watched,
                "paused": self._paused,
                "current": self._describe(self._current),
                "playing": self._playing(),
                "preparing": self._is_preparing,
                "live": self._live[1] if self._live else "",
                "next": slides,
                "chosen": self._chosen(),
                "tv_ip": televisions.current(self._con),
                "teles": self._list_televisions(),
                "tv_new": bool(self._saved("tv_new")),  # it has not let this computer in yet
                "coming": self._is_coming,
                "elsewhere": "" if self._is_coming else (self.elsewhere() or ("", ""))[1],
                "elsewhere_id": "" if self._is_coming else (self.elsewhere() or ("", ""))[0],
                "cast_id": self._saved("cast_id"),
                "films": self._films(),
                "absent": self.absent,
                "nothing": bool(
                    self._chooser
                    and self._for == self._noticed
                    and not self._chooser.photos
                    and not self._chooser.videos
                ),
                "starting": self._con.execute("SELECT 1 FROM files WHERE state = 0").fetchone()
                is not None,
                "unwanted": [
                    photo
                    for (photo,) in self._con.execute(
                        "SELECT photo_id FROM unwanted ORDER BY photo_id DESC"
                    )
                ],
                "all_years": self._years(),
                "kept": list(self.kept()),
                "folders": [{"id": f.id, "name": f.path.name} for f in list_folders(self._con)],
                "visitors": self._guests(),
                "expected": self._expected(),
                "pace": self._seconds(),
                "count": self._chooser.count(self._seen) if self._chooser else None,
                "pin": bool(self.settings.pin),
                "people": self._people(),
                "families": self._families(),
                "away": self._away(),
                "disk": self._tell_disk(),
                "disk_on": str(self._saved("disk")) == "1",
                "alone": bool(self._saved("tv_alone")) and not self.elsewhere(),
            }

    # Inside

    def _people(self) -> list[dict]:
        """Return everyone with a name in the folders that are shown, close to their company."""
        names = self._con.execute(
            """SELECT id, name, cover_id FROM people
               WHERE NOT hidden AND name NOT GLOB 'Grupo [0-9]*' ORDER BY id"""
        ).fetchall()
        key = names, self.settings.hidden, list_families(self._con)
        if key != self._people_of or time.time() - self._people_at > PEOPLE_EVERY:
            photos = dict(
                self._con.execute(
                    """SELECT person_id, COUNT(DISTINCT photo_id) FROM faces
                       WHERE person_id IN (SELECT value FROM json_each(?)) AND photo_id IN (
                         SELECT x.photo_id FROM files x JOIN folders d ON d.id = x.folder_id
                         WHERE d.active AND x.state != 3
                           AND d.id NOT IN (SELECT value FROM json_each(?)))
                       GROUP BY person_id""",
                    (json.dumps([i for i, *_ in names]), json.dumps(self.settings.hidden)),
                )
            )
            known = {
                i: {"id": i, "name": name, "face": cover or 0, "photos": photos[i]}
                for i, name, cover in names
                if i in photos
            }
            self._people_list = [known[i] for i in in_order(self._con, known)]
            self._people_of, self._people_at = key, time.time()
        return self._people_list

    def _families(self) -> list[dict]:
        shown = {person["id"] for person in self._people()}
        families = [
            {
                "name": family.name,
                "home": family.home,
                "everyone": [p for p in family.people if p in shown],
                "people": [p for p in family.people if p in shown and p not in family.away],
            }
            for family in list_families(self._con)
        ]
        return [family for family in families if family["everyone"]]

    def _away(self) -> list[int]:
        """Return who does not appear any more, unless they are chosen one by one."""
        return [person for person in self._all_away() if person not in self._chosen()]

    def _all_away(self) -> list[int]:
        return [person for family in list_families(self._con) for person in family.away]

    def _seconds(self) -> int:
        """Return how long each photo stays."""
        shared = self._chooser and self._guests()
        return self.settings.seconds or (self._chooser.seconds if shared else USUAL)

    def _guests(self) -> bool:
        show = self.settings
        return bool(show.guests) and show.since <= time.time() < show.until

    def receive(self, names: list[str], until: float) -> None:
        """Take the guests that were chosen in the television while this computer was off."""
        with self._lock:
            known = dict(self._con.execute("SELECT name, id FROM people"))
        people = [known[name] for name in names if name in known]
        self.show_people(people)
        if people:
            self.stay_until(until)

    def _visitors(self) -> list[str]:
        """Return the names of the guests that a television without the computer also knows."""
        if not self._guests():
            return []
        known = set(read_setting(self._con, "disk_people", []))
        guests = [person for person in self.settings.guests if person in known]
        # With nobody that it knows, it has to know at least that there are guests
        return self._names(guests) or [""]

    def _names(self, people: list[int]) -> list[str]:
        rows = self._con.execute(
            "SELECT name FROM people WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(people),),
        )
        return [name for (name,) in rows]

    def _expected(self) -> bool:
        show = self.settings
        return bool(show.guests) and time.time() < show.since < show.until

    def has_visit(self, before: float = 0) -> bool:
        """Tell whether there are guests, or they come in some seconds."""
        show, now = self.settings, time.time()
        return show.on and bool(show.guests) and show.since - before <= now < show.until

    @property
    def is_wanted(self) -> bool:
        """Whether it is seen now, or there are guests, or they are still to come, however late.

        The program does not close to update by itself meanwhile.
        """
        return self.is_watched or self.has_visit(math.inf)

    def _visiting(self) -> list[int]:
        """Return who has come: of those chosen, the ones who do not live here."""
        if not self._guests():
            return []
        here = self._home()
        return [p for p in self.settings.guests if p not in here]

    def _home(self) -> list[int]:
        """Return who is never a guest: those who live here, and who is seen without guests."""
        here = next((f.people for f in list_families(self._con) if f.home), [])
        return list(dict.fromkeys([*here, *self.settings.family]))

    def _length(self, slide: Slide) -> float:
        """Return how long a slide stays: a video, until it ends."""
        first = slide.photos[0]
        if first.whole:
            return first.duration + 10  # the television says before when it has ended
        return first.clip[1] + 2 if first.duration else self._seconds()

    def _films(self) -> int:
        """Return how many videos have been processed."""
        return self._con.execute(
            "SELECT COUNT(*) FROM photos WHERE duration IS NOT NULL AND hash IS NOT NULL"
        ).fetchone()[0]

    def film_path(self, video: int) -> Path | None:
        """Return the file of a video that is played whole, or is going to be."""
        return self._whole.get(video)

    def mend(self, video: int) -> Path | None:
        """Copy a video that a television could not play to the end, without what is damaged."""
        if video not in self._whole:
            return None
        with self._mending:
            film = self._media.film(video, lambda done: self.settings.on, fails=True)
        if film:
            self._whole[video] = film
        return film

    def can_reshape(self, video: int, copy: Path) -> bool:
        """Tell whether a copy of a video was squeezed, and there is what is needed for another."""
        squeezed = lost_shape(copy, self._media.path("thumb", video))
        return squeezed and self._media.original(video) is not None

    def clip_path(self, video: int) -> Path:
        """Return where the piece of a video is, for the television."""
        return self._media.path("clip", video).with_suffix(".mp4")

    def _same(self, photo: int) -> set[int]:
        return self._chooser.alike(photo) if self._chooser else {photo}

    def _is_ready(self, slide: Slide) -> bool:
        return all(photo.copy in self._ready for photo in slide.photos)

    @property
    def _is_preparing(self) -> bool:
        """Whether what somebody asked for is next, but it is still being read."""
        return bool(self._queue and self._queue[0].asked and not self._is_ready(self._queue[0]))

    def _load(self, photo: Photo, hurry: bool = False) -> bool:
        """Leave a copy on the system drive. Return whether it could be read."""
        if not photo.duration:
            if photo.nobody and not is_sharp(self._media.path("thumb", photo.id)):
                return False
            return self._media.get("preview", photo.id, hurry) is not None
        if photo.whole:
            film = self._media.film(photo.id, lambda done: self.settings.on)
            if film:
                self._whole[photo.id] = film
            return film is not None
        path = self.clip_path(photo.id)
        kept = path.exists()
        source = None
        if not kept or self.can_reshape(photo.id, path):
            source = self._media.original(photo.id)
        if not source:
            if kept:
                path.touch()  # so that it is not deleted as an old one
            return kept
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        try:
            make_clip(source, partial, *photo.clip)
        except Exception as error:
            log.warning("Skipped %s: %s", source, error)
            partial.unlink(missing_ok=True)
            return kept
        try:
            partial.replace(path)
        except PermissionError:  # Windows, while a television is reading the one that there was
            partial.unlink(missing_ok=True)
            return kept
        clips = sorted(path.parents[1].rglob("*.mp4"), key=lambda p: p.stat().st_mtime)
        for old in clips[:-MOST_CLIPS]:
            old.unlink(missing_ok=True)
            with self._lock:
                self._ready.discard(int(old.stem))
        return True

    @property
    def disk_wish(self) -> str:
        """What the television has to do with its disk: use it, leave it, or nothing."""
        with self._lock:
            return {"1": "on", "0": "off"}.get(str(self._saved("disk")), "")

    @property
    def has_disk(self) -> bool:
        """Whether some disk was prepared, here (2) or by the television (1)."""
        with self._lock:
            return str(self._saved("disk")) in ("1", "2")

    @property
    def disk_most(self) -> int:
        """How many photos the disk may have at most, or 0 for all of them."""
        with self._lock:
            return int(self._saved("disk_most") or 0)

    @property
    def disk_original(self) -> bool:
        """Whether the photos go to the disk as they are, and not at the size of a television."""
        with self._lock:
            return str(self._saved("disk_original")) == "1"

    @property
    def disk_mark(self) -> str:
        """What the photos of the disk are chosen with, to know if it changes."""
        with self._lock:
            show = " ".join(
                str(self._saved(name))
                for name in (*DISK_KEPT, "disk_folders", "disk_search", "disk_who", "disk_out")
            )
        return f"{self.disk_most} {self.disk_original} {self.disk_people} {show}"

    def limit_disk(self, most: int, original: bool = False) -> None:
        """Say how many photos the disk has, and with which quality.

        Which ones are those of now, although other ones are chosen later for the television.
        """
        with self._lock, self._con:
            show = {name: getattr(self.settings, name) for name in DISK_SHOW}
            rows = [
                ("disk_most", max(0, most)),
                ("disk_original", int(original)),
                ("disk_show", json.dumps(show)),
                ("disk_family", json.dumps(self.settings.family)),
            ]
            self._con.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", rows)

    def hear(self, television: str, version: int = 0) -> bool:
        """Note that a television shows the photos. Return whether it is the one that leads.

        With several, all show the same, and only one of them says when a video ends or has a disk.
        """
        with self._lock:
            now = time.time()
            self._televisions[television] = now, version
            if not self.goes_alone and self._saved("tv_alone"):  # it is back, whoever asked for it
                with self._con:
                    self._con.execute("DELETE FROM settings WHERE key = 'tv_alone'")
            if televisions.rests(self._con, television):
                if self._leader == television:
                    self._leader = ""
                return False
            last = self._televisions.get(self._leader, (0, 0))[0]
            if self._leader != television and 0 <= now - last < LEADS:
                return False
            self._leader = television
            return True

    def has_asked(self, television: str, since: float) -> bool:
        """Tell whether a television has asked for the photos from a moment on."""
        with self._lock:
            return self._televisions.get(television, (0, 0))[0] >= since

    def list_showing(self) -> dict[str, int]:
        """Return the addresses of the televisions that show the photos now, and their version."""
        with self._lock:
            some = list(self._televisions.items())
            return {
                ip: version
                for ip, (_, version) in some
                if self._is_open(ip) and not televisions.rests(self._con, ip)
            }

    def rest(self, television: str, on: bool) -> bool:
        """Have a television show only the time, or the photos again. Tell if it is open here."""
        with self._lock:
            known = {one["ip"] for one in televisions.list_known(self._con)}
            if television not in known | self._televisions.keys():
                raise ValueError("unknown television")
            televisions.rest(self._con, television, on)
            if on and not self.list_showing():
                self._watched = min(self._watched, time.time() - WATCHING)  # nobody sees them
                self._notice()
            return self._is_open(television)

    def rests(self, television: str) -> bool:
        """Tell whether a television only shows the time."""
        with self._lock:
            return televisions.rests(self._con, television)

    def _is_open(self, television: str) -> bool:
        return 0 <= time.time() - self._televisions.get(television, (0, 0))[0] < WATCHING

    def _list_televisions(self) -> list[dict]:
        """Return the televisions, and what is on each one, without asking them."""
        showing = self.list_showing()
        names = {one["ip"]: one["name"] for one in televisions.list_known(self._con)}
        return [
            {
                "ip": ip,
                "name": names.get(ip, ""),
                "showing": ip in showing,
                "rests": televisions.rests(self._con, ip),
            }
            for ip in {**names, **showing}
        ]

    def leave_alone(self) -> None:
        """Have the television go on with the photos of its disk, although this computer is on."""
        with self._lock, self._con:
            self._goes_alone = time.time()
            self._con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_alone', 1)")

    def call_back(self, televisions: list[str] | None = None) -> None:
        """Have some televisions here again, or all of them. They ask it every few seconds."""
        with self._lock, self._con:
            self._goes_alone, self._wants = 0.0, (time.time(), televisions or [])
            self._con.execute("DELETE FROM settings WHERE key = 'tv_alone'")

    @property
    def goes_alone(self) -> bool:
        """Whether the television has to leave this computer now."""
        return time.time() - self._goes_alone < COMING

    def wants(self, television: str) -> bool:
        """Tell whether somebody has just asked for a television in this computer."""
        at, which = self._wants
        return time.time() - at < COMING and (not which or television in which)

    def use_disk(self, on: bool, most: int = 0, original: bool = False) -> None:
        """Ask the television to keep the photos in its disk, or to delete those copies."""
        self.limit_disk(most, original)
        rows = [("disk", int(on))]
        with self._lock, self._con:
            self._con.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", rows)
            if not on:
                self._con.execute("DELETE FROM settings WHERE key = ?", (remind.TELEVISION,))

    def hear_disk(self, told: dict) -> None:
        """Remember what the television says about its disk."""
        self._disk, self._disk_at = told, time.time()
        copied, total = told.get("copied") or 0, told.get("total") or 0
        if copied >= total > 0 and not told.get("busy") and self._disk_at - self._noted > 3600:
            self._noted = self._disk_at
            remind.note(self._con, remind.TELEVISION)
        able = bool(told.get("originals"))
        if not (self.reads_originals if able else self.refuses_originals):
            with self._lock, self._con:
                row = ("tv_originals", int(bool(told.get("originals"))))
                self._con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", row)

    @property
    def reads_originals(self) -> bool:
        """Whether the television can show photos of the user that are in its disk."""
        with self._lock:
            return str(self._saved("tv_originals")) == "1"

    @property
    def refuses_originals(self) -> bool:
        """Whether the television has said that it cannot. A new one has not said anything yet."""
        with self._lock:
            return str(self._saved("tv_originals")) == "0"

    @property
    def app_version(self) -> int | None:
        """The version of the app of the television, which is zero if it does not say it."""
        told = self._tell_disk()
        return None if told is None else int(told.get("version") or 0)

    def note_sent(self) -> None:
        """Note that a photo goes now to the disk of the television."""
        self._sent_at = time.time()

    @property
    def filling(self) -> str:
        """Say how it goes, while photos of this computer go to the disk of the television."""
        if time.time() - self._sent_at > FILLING:
            return ""
        told = self._tell_disk() or {}
        copied, total = told.get("copied") or 0, told.get("total") or 0
        text = "Enviando fotos a la tele"
        return f"{text}, faltan {total - copied}" if 0 < copied < total else text

    def _tell_disk(self) -> dict | None:
        """Return what is known now about the disk of the television, if it can have one."""
        fresh = self.is_watched and time.time() - self._disk_at < DISK_FRESH
        return self._disk if fresh else None

    def _keep_secret(self) -> bytes:
        with self._con:
            self._con.execute(
                "INSERT OR IGNORE INTO settings VALUES ('secret', ?)", (secrets.token_hex(32),)
            )
        return bytes.fromhex(self._saved("secret"))

    def _saved(self, key: str) -> str:
        with self._lock:  # the one that prepares the photos uses the same connection
            row = self._con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else ""

    def _years(self) -> list[int]:
        rows = self._con.execute(
            "SELECT DISTINCT year FROM photos WHERE year > 0 ORDER BY year DESC"
        )
        return [year for (year,) in rows]

    def _wanted(self) -> tuple:
        """Return everything that decides which photos are chosen."""
        self._follow()
        show = self.settings
        return (
            tuple(self._chosen()), tuple(self._visiting()), self._guests() and show.until,
            show.everything,
            tuple(show.years), tuple(show.trips), show.scenery, show.guest_scenery,
            tuple(show.hidden), tuple(show.avoid), tuple(self._away()),
            show.videos, show.memory, self._guests() and show.seconds,
        )  # fmt: skip

    def _save(self) -> None:
        with self._lock:
            with self._con:
                self._follow()
                self._written = json.dumps(asdict(self.settings))
                self._were = asdict(self.settings)
                self._con.execute(
                    "INSERT OR REPLACE INTO settings VALUES ('saver', ?)", (self._written,)
                )

    def _follow(self) -> None:
        """Take from the database what somebody else changed there.

        Two people may have been joined, or it may come from another computer: see sync.py.
        """
        text = self._saved("saver")
        if text and text != self._written:
            known, before = db.read_setting(self._con, "saver", {}), self._were
            usual = asdict(Settings())
            news = {
                name: value
                for name, value in known.items()
                if name in usual and name not in SECRET[:-1]
                and isinstance(value, (int, float) if type(usual[name]) in (int, float)
                               else type(usual[name]))
            }  # fmt: skip
            self._written, self._were = text, before | news
            changed = set()
            for name, value in news.items():
                # Or the user has just changed it here
                if value != before[name] == getattr(self.settings, name):
                    setattr(self.settings, name, value)
                    changed.add(name)
            if changed & (AGAIN | {"guests", "family", "everything", "videos"}):
                self._start_again()

    def _advance(self) -> None:
        if self._is_preparing:  # it comes as soon as it is ready, and not others instead
            wanted, now = self._queue[0].photos[0].id, time.time()
            if self._awaited[0] != wanted:
                self._awaited = wanted, now
            self._begins = True
            if self._current and 0 <= now - self._awaited[1] < ASKED_FOR:
                return
        following = next((slide for slide in self._coming() if self._is_ready(slide)), None)
        if not following:
            return  # better the same photo than none
        self._first = None
        if self._current and not self._current.live:
            self._past.append(self._current)
        self._queue.remove(following)
        if self._current and self._current.picked and not following.picked:
            self._ended = time.time()
        self._set_current(following)
        photos = {photo.id for photo in following.photos}
        if following.old:  # it may have been chosen again with the new settings
            self._queue = deque(
                s for s in self._queue if s.asked or photos.isdisjoint(p.id for p in s.photos)
            )
        self._remember([photo.id for photo in following.photos])
        if following.birthday:
            with self._con:
                self._con.execute(
                    "INSERT INTO birthdays VALUES (?, ?, ?)",
                    (date.today().isoformat(), following.birthday, following.photos[0].year),
                )

    def _set_current(self, slide: Slide) -> None:
        self._current = slide
        self._since, self._gone = time.time(), 0.0
        self._stay = self._length(slide)  # changing the settings does not cut it short
        self.keep_place()

    # Where it is, to go on from there when the program opens again

    def keep_place(self) -> None:
        """Write down what is on the screen, and what is left of what was asked for by hand."""
        with self._lock:
            now, slide = time.time(), self._current
            if not slide or slide.live or not self._resumed:
                return  # what is written is still what was there when it was closed
            self._place_at = now
            gone = self._gone if self._paused else now - self._since
            place = {
                "photos": [photo.id for photo in slide.photos],
                "whole": slide.photos[0].whole,
                "second": gone if slide.photos[0].whole else 0,
                "asked": slide.asked,
                "picked": slide.picked,
                "queue": [[s.photos[0].id, s.picked] for s in self._queue if s.asked],
                "sent": self._sent,
                "who": [self._chosen(), self._visiting()],
                "paused": self._was_paused if self._left_alone else self._paused,
                "at": now if self.is_watched else self._watched or self._closed_at,
            }
            with self._con:
                self._con.execute(
                    "INSERT OR REPLACE INTO settings VALUES ('now', ?)", (json.dumps(place),)
                )

    def _read_place(self) -> dict:
        """Return what was written the last time. The older versions only wrote the photos."""
        try:
            place = json.loads(self._saved("now") or "{}")
        except ValueError:
            return {}
        if isinstance(place, list):
            place = {"photos": place}
        photos = place.get("photos") if isinstance(place, dict) else None
        if not isinstance(photos, list) or not all(isinstance(photo, int) for photo in photos):
            return {}
        return place

    def _resume(self) -> None:
        """Take up what was on the screen, if it may still be seen, and what was asked for."""
        place, self._resumed = self._place, True
        photos = place.get("photos", [])
        # What was sent by hand was for whoever was here then
        same = place.get("who") == [self._chosen(), self._visiting()]
        if same:
            for photo, picked in place.get("queue", []):
                try:
                    slide = Slide((self._photo(photo, whole=True),), asked=True, picked=picked)
                except ValueError:
                    continue  # it is not there any more
                self._queue.append(slide)
            self._sent = self._sent or place.get("sent", 0)
        if not photos or self._current:
            return
        asked = bool(place.get("asked"))
        try:
            shown = tuple(self._known(photo, bool(place.get("whole"))) for photo in photos)
        except ValueError:
            return
        slide = Slide(shown, asked=asked, picked=bool(place.get("picked")))
        if self._suits(slide) if not asked else same:
            self._first = slide
            self._gone = float(place.get("second") or 0)
            self._chooser.now = shown[0].day  # the next ones are of around those days
            for photo in shown:
                self._chooser.mark(photo.id)  # not again just after

    def _known(self, photo: int, whole: bool = False) -> Photo:
        """Return a photo as it was chosen or, if it was not, as when somebody asks for it."""
        chooser = self._chooser
        known = chooser and (chooser.photos.get(photo) or chooser.videos.get(photo))
        if known:
            return replace(known, whole=whole and bool(known.duration))
        return self._photo(photo, whole)

    def _suits(self, slide: Slide) -> bool:
        """Tell whether a slide would still be chosen for whoever is here now."""
        if slide.asked or not self._chooser or self._wanted() != self._for:
            return True  # or it is not known yet
        guests = set(self._visiting())
        usable = self._chooser.photos.keys() | self._chooser.videos.keys() | self._chooser.places
        return all(p.id in usable and (not guests or p.who & guests) for p in slide.photos)

    def _start_again(self) -> None:
        """Choose again what comes next. The photo on the television ends its time.

        Those that were ready go on until there are new ones, so that there is never a gap.
        """
        self._loaded, self._changed, self._noticed = 0, time.time(), self._wanted()
        self._make_old()

    def _notice_changes(self) -> None:
        """Start again if something has changed, as when the guests come or go."""
        show = self.settings
        if self._wanted() != self._noticed:
            self._start_again()
        how = (
            show.calm, show.pairs and show.pairs_every,
            show.birthdays and show.birthdays_every,
        )  # fmt: skip
        if how != self._how:
            self._how = how
            if not self._chooser:
                return
            coming = {p.id for s in self._queue if not s.asked for p in s.photos}
            for photo in {i for one in coming for i in self._chooser.alike(one)} - self._seen:
                self._chooser.shown.pop(photo, None)  # not seen after all
            self._make_old()  # the photos are the same: there is nothing to look at

    def _make_old(self) -> None:
        """Leave what was chosen to come only until there is something else."""
        slides = [s for s in self._queue if not s.asked and self._is_ready(s)]
        out = self._find_out(slides) if slides else set()
        self._queue = deque(
            [s for s in self._queue if s.asked]
            + [replace(s, old=True) for s in slides if out.isdisjoint(p.id for p in s.photos)]
        )

    def _find_out(self, slides: list[Slide]) -> set[int]:
        """Return the photos of some slides that the user has just taken out.

        The others may not be of what is chosen now, but nobody minds to see them a while longer.
        """
        show, before = self.settings, self._show
        photos = {photo.id: photo for slide in slides for photo in slide.photos}
        out = find_taken_out(self._con, photos, show.hidden, [*show.avoid, *self._away()])
        if guests := set(self._visiting() or self._guests() and show.guests or ()):
            return out | {i for i, photo in photos.items() if not photo.who & guests}
        years = set(before.years) - set(show.years) if show.years else set()
        trips = set(before.trips) - set(show.trips) if show.trips else set()
        family = set(self._chosen())
        gone = set(before.family) - family if family else set()
        places = show.everything or show.scenery or show.trips
        out |= {
            i for i, photo in photos.items()
            if photo.year in years
            or photo.who & gone and not photo.who & family
            or photo.nobody and not places
            or photo.duration and not show.videos
        }  # fmt: skip
        if trips:
            kept = self._trips.photos(self._con, show.trips)
            out |= photos.keys() & (self._trips.photos(self._con, list(trips)) - kept)
        if not self._congratulates():
            out |= {photo.id for slide in slides if slide.birthday for photo in slide.photos}
        return out

    def _coming(self) -> list[Slide]:
        """Return what comes next in order: what is ready of the new, and then those from before."""
        if not any(slide.old for slide in self._queue):
            return list(self._queue)

        def place(slide: Slide) -> int:
            return 0 if slide.asked else 2 if slide.old else 1 if self._is_ready(slide) else 3

        return sorted(self._queue, key=place)

    def asked(self) -> list[int]:
        """Return the photos that someone put in the queue, in order."""
        with self._lock:
            return [s.photos[0].id for s in self._queue if s.asked and not s.picked]

    def ask(self, photo: int) -> None:
        """Put a photo or a video in the queue: after those asked for before, and then the rest."""
        with self._lock:
            waiting = self.asked()
            if photo in waiting:
                return
            if len(waiting) >= MOST_ASKED:
                raise ValueError("the queue is full")
            slide = Slide((self._photo(photo, whole=True),), asked=True)
            # If it was going to come later by itself, it does not come twice
            self._queue = deque(
                s for s in self._queue if s.asked or photo not in {p.id for p in s.photos}
            )
            after = [i for i, other in enumerate(self._queue, 1) if other.asked]
            self._queue.insert(after[-1] if after else 0, slide)
            self.keep_place()

    def _photo(self, photo: int, whole: bool = False) -> Photo:
        """Return a photo or a video that someone wants to see."""
        row = self._con.execute(
            """SELECT p.year, p.taken, p.place, p.duration, json_group_array(f.seconds)
               FROM photos p LEFT JOIN faces f ON f.photo_id = p.id
                 AND f.person_id IN (SELECT value FROM json_each(?))
               WHERE p.id = ? GROUP BY p.id""",
            (json.dumps(self.settings.guests), photo),
        ).fetchone()
        if not row:
            raise ValueError("there is no such photo")
        year, taken, place, duration, seconds = row
        return Photo(
            id=photo,
            who=frozenset(),
            year=year or 0,
            taken=taken or "",
            title=short_place(place),
            event="",
            duration=duration or 0,
            moments=_moments(seconds),
            whole=whole and bool(duration),
        )

    def miss(self, absent: list[Path]) -> None:
        """Know which folders of photos are missing. When one is back, try them all again."""
        with self._lock:
            before, self._missing = set(self._missing), absent
            if before - set(absent):
                self._lost.clear()
            if before != set(absent):
                self._loaded = 0.0
            self.absent = bool(absent)

    def play(self, photos: list[int]) -> None:
        """Show some photos now, one after another, and the videos whole. Then it goes on as before.

        They take the place of those sent before.
        """
        with self._lock:
            slides = [
                Slide((self._photo(photo, whole=True),), asked=True, picked=True)
                for photo in dict.fromkeys(photos)
            ]
            self._queue = deque([*slides, *(s for s in self._queue if not s.picked)])
            self._lost -= set(photos)
            self._sent, self._begins, self._ended = len(slides), bool(slides), 0.0
            self._notice()
            self._paused = False
            self.keep_place()

    def queue(self, photos: list[int]) -> None:
        """Put some photos after those that wait, for when their turn comes."""
        with self._lock:
            waiting = [s for s in self._queue if s.asked]
            there = {s.photos[0].id for s in waiting}
            slides = [
                Slide((self._photo(photo, whole=True),), asked=True, picked=True)
                for photo in dict.fromkeys(photos)
                if photo not in there
            ]
            rest = [s for s in self._queue if not s.asked]
            rest = [s for s in rest if not set(photos) & {p.id for p in s.photos}]
            before = self._sent if self._playing() else 0
            self._queue = deque([*waiting, *slides, *rest])
            self._lost -= set(photos)
            self._sent = before + len(slides)
            self.keep_place()

    # What somebody opens while they are live. Only one at a time, whichever computer it is in

    def show_live(
        self, who: str, name: str, photo: int | Photo, picture: bytes | None = None
    ) -> None:
        """Show a photo now, until another one is opened or who does it leaves.

        If this computer does not have it, its picture comes with it.
        """
        self._claim(who, name)
        if picture is None:
            with self._lock:
                photo = self._photo(photo, whole=True)
            if not self._load(photo):
                raise ValueError("Esta foto no se puede leer")
        else:
            photo = replace(photo, id=self._borrow(picture))
        with self._lock:
            self._claim(who, name)
            if self._current and not self._current.live:
                self._past.append(self._current)
            self._stop(False)
            self._first = None
            self._ready.add(photo.copy)
            self._set_current(Slide((photo,), asked=True, live=True))

    def _claim(self, who: str, name: str) -> None:
        with self._lock:
            now = time.time()
            if self._live and self._live[0] != who and now - self._live[2] < LIVE_FOR:
                raise ValueError(f"{self._live[1]} está en directo")
            self._live = who, name, now

    def _borrow(self, picture: bytes) -> int:
        """Keep the picture of another computer only while it is seen."""
        folder = self._media.path("live", 0).parent
        folder.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._borrowed = max(self._borrowed + 1, int(time.time()) % 100_000_000)
            number = BORROWED + self._borrowed
        for old in sorted(folder.iterdir())[:-1]:  # the last one may still be on its way
            old.unlink(missing_ok=True)
        (folder / f"{number}.jpg").write_bytes(picture)
        return number

    def borrowed(self, photo: int) -> Path | None:
        """Return the picture of a photo that is only in another computer."""
        path = self._media.path("live", 0).parent / f"{photo}.jpg"
        return path if path.exists() else None

    def keep_live(self, who: str) -> None:
        """Know that somebody is still there, or complain if the television has gone on."""
        with self._lock:
            if not self._live or self._live[0] != who:
                raise ValueError("Ya no está en directo")
            self._claim(*self._live[:2])

    def end_live(self, who: str) -> None:
        """Go on with the photos when who was live leaves."""
        with self._lock:
            if self._live and self._live[0] == who:
                self._leave_live()

    def _leave_live(self) -> None:
        self._live = None
        if self._current and self._current.live:
            self._advance()

    def stop_playing(self) -> None:
        """Forget the rest of what was sent to the television, and go on as before."""
        with self._lock:
            self._queue = deque(s for s in self._queue if not s.picked)
            self._begins = False
            if self._current and self._current.picked:
                self._advance()
            self.keep_place()

    def _playing(self) -> dict | None:
        """Say which one is seen of those sent to the television."""
        left = sum(slide.picked for slide in self._queue)
        on = bool(self._current and self._current.picked)
        return {"at": self._sent - left, "of": self._sent} if on or left else None

    def reached(self, video: int, second: float) -> None:
        """The television tells where it is in a video that is played whole."""
        with self._lock:
            if self._current and self._current.photos[0].copy == -video:
                self._gone = second
                self._since = time.time() - second

    def unask(self, photo: int) -> None:
        """Take a photo out of the queue."""
        with self._lock:
            self._queue = deque(s for s in self._queue if not (s.asked and s.photos[0].id == photo))
            self.keep_place()

    def _forget(self, photos: set[int]) -> None:
        """Take photos out of what comes next, and look at which ones there are."""
        self._drop(photos)
        self._loaded, self._changed = 0, time.time()

    def _drop(self, photos: set[int]) -> None:
        """Take out photos that cannot be read. They were marked, so they do not come soon.

        To look at all of them again takes seconds, and with a disk that fails there are thousands.
        """
        if self._first and photos & {p.id for p in self._first.photos}:
            self._first = None
        for slides in (self._queue, self._past):
            kept = [s for s in slides if not photos & {p.id for p in s.photos}]
            slides.clear()
            slides.extend(kept)
        if self._loaded > 0 and time.time() - self._loaded > LOOK_AGAIN:
            self._loaded = 0

    def tell_place(self, photo: Photo) -> dict[str, str]:
        """Say of which trip a photo is and where it was taken, without saying anything twice."""
        if not self.settings.place:
            return {"trip": "", "place": ""}
        trip = self._trip_name(photo.id)
        return {"trip": trip, "place": rest_of_place(photo.title, trip)}

    def _trip_name(self, photo: int) -> str:
        if self._trips.version != self._called_of:
            self._called = {i: t.where for t in self._trips.list(self._con) for i in t.photos}
            self._called_of = self._trips.version
        return self._called.get(photo, "")

    def _describe(self, slide: Slide | None) -> dict | None:
        if not slide:
            return None
        show = self.settings
        photos = []
        for photo in slide.photos:
            when = str(photo.year) if len(slide.photos) > 1 else write_date(photo.taken, photo.year)
            photos.append(
                {
                    "id": photo.id,
                    **self.tell_place(photo),
                    "date": when if show.date else "",
                    "video": bool(photo.duration),
                    "whole": photo.whole,
                }
            )
        return {"photos": photos, "asked": slide.asked}

    def _choose(self) -> Slide | None:
        """Choose the next slide."""
        if self._chooser.is_empty_for_guests and self._current and not self._current.asked:
            self._current = None  # one of the house does not stay there for hours
        show = self.settings
        self._planned += 1

        def turn(minutes: int) -> bool:
            return self._planned % max(3, round(minutes * 60 / self._seconds())) == 0

        return self._chooser.choose(
            show.calm,
            pair=show.pairs and turn(show.pairs_every),
            birthday=self._congratulates() and turn(show.birthdays_every),
            video=show.videos and self._planned % EVERY_VIDEO == 0,
        )

    def _congratulates(self) -> bool:
        """Tell whether the birthdays are shown today: always, or only because it was asked for."""
        return self.settings.birthdays or self._birthday_on == date.today().isoformat()

    def show_birthdays(self, day: str) -> None:
        """Show the birthdays of one day, although they are off."""
        with self._lock, self._con:
            self._birthday_on = day
            self._con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('birthday_on', ?)", (json.dumps(day),)
            )

    def _keep_looking(self) -> None:
        """Look at the photos when something changes, apart from who prepares them."""
        while self.settings.on:
            try:
                with self._lock:
                    self._welcome()
                    self._end_trips()
                    self._notice_changes()
                    now = time.time()
                    # A change of the clock must not leave it waiting
                    waits = self._chooser and 0 <= now - self._changed < SETTLED
                    due = not self._chooser or not 0 < now - self._loaded <= 900
                if due and not waits:
                    self._look_again()
            except Exception:
                log.exception("The screensaver could not look at the photos")
                with self._lock:
                    self._loaded = 0.0
                time.sleep(5)
            time.sleep(0.1)

    def _look_again(self) -> None:
        """Read which photos there are now, going on from where it was.

        It takes seconds, and the lock is only taken at the ends. With other settings there are
        two turns: the first is enough to choose some slides, and the second compares the photos.
        """
        started = time.time()
        with self._lock:
            people, show, wanted = self.people(), replace(self.settings), self._wanted()
            away, guests, alone = self._away(), self._visiting(), not self._guests()
            lost, chosen = set(self._lost), self._chosen()
            anybody = [person["id"] for person in self._people()]
            hurry = self._for != wanted or all(slide.old or slide.asked for slide in self._queue)
            self._loaded = LOOKING
        con = db.join(self.database)
        try:
            shown = _read_shown(con, show.memory)
            born = {
                i: b
                for i, b in con.execute("SELECT id, born FROM people WHERE born IS NOT NULL")
                if len(b) == 10
            }
            lost |= self._find_out_of_reach(con)
            usable, scenery = self._load_usable(con, people, show, away, alone, lost, guests)
            everyone = not chosen
            if alone and not everyone and not usable and not scenery:
                # A computer with few photos may have none of those of the house: better any
                people, everyone = anybody, True
                usable, scenery = self._load_usable(
                    con, people, replace(show, everything=True), away, True, lost
                )

            def make(seen_at: dict[int, float], looks: dict[int, np.ndarray] | None) -> Chooser:
                return Chooser(
                    usable,
                    people,
                    seen_at,
                    born,
                    guests=guests,
                    looks=looks,
                    until=0 if alone else show.until,
                    seconds=show.seconds,
                    since=show.since,
                    everyone=everyone,
                    scenery=scenery,
                )

            if hurry and not self._use(make(dict(shown), None), show, wanted, started, True):
                return  # it has changed meanwhile
            looks = load_looks(con, usable.keys() | shown.keys())
            self._use(make(shown, looks), show, wanted, started)
        finally:
            con.close()

    def _use(
        self, chooser: Chooser, show: Settings, wanted: tuple, started: float, rough: bool = False
    ) -> bool:
        """Choose with this from now on, unless the user has changed something meanwhile."""
        with self._lock:
            if self._wanted() != wanted:
                self._loaded = 0.0
                return False
            before = self._chooser
            if before:
                chooser.seen = before.seen
                chooser.go_on(before)
            day = (date.today().isoformat(),)
            rows = self._con.execute("SELECT person_id, year FROM birthdays WHERE day = ?", day)
            chooser.congratulated = set(rows.fetchall()) | {
                (s.birthday, s.photos[0].year) for s in self._queue if s.birthday and not s.old
            }
            self._seen = set(_read_shown(self._con, show.memory))
            # What has been seen while this was made, and what is going to be
            new = self._con.execute("SELECT photo_id FROM shown WHERE at >= ?", (started,))
            marked = {photo for (photo,) in new}
            marked |= {p.id for s in self._queue if not s.old for p in s.photos}
            for photo in marked:
                chooser.mark(photo)
            self._chooser, self._for, self._show, self._rough = chooser, wanted, show, rough
            if self._loaded == LOOKING and not rough:  # else there is something else to look at
                self._loaded = time.time()
            if not before and not self._resumed:
                self._resume()
            return True

    def _find_out_of_reach(self, con: sqlite3.Connection) -> set[int]:
        """Return the photos of a disk that is not plugged in, unless there is a copy of them."""
        if not self._missing:
            return set()
        folders = {
            folder: Path(path) in self._missing
            for folder, path in con.execute("SELECT id, path FROM folders WHERE active")
        }
        there: dict[int, bool] = {}
        rows = con.execute("SELECT photo_id, folder_id FROM files WHERE state NOT IN (3, 5)")
        for photo, folder in rows:
            if photo and folder in folders:
                there[photo] = there.get(photo, False) or not folders[folder]
        out = {photo for photo, is_there in there.items() if not is_there}
        out -= self._media.list_kept("preview") | self._media.list_kept("clip")
        if near := self.near():
            rows = con.execute("SELECT id, hash FROM photos WHERE hash NOTNULL")
            out -= {photo for photo, digest in rows if digest.hex() in near}
        return out

    def _load_usable(
        self,
        con: sqlite3.Connection,
        people: list[int],
        show: Settings,
        away: list[int],
        alone: bool,
        lost: Iterable[int] = (),
        guests: Iterable[int] = (),
    ) -> tuple[dict[int, Photo], list[list[Photo]]]:
        """Return the photos that can be shown, and those of the landscapes of each trip."""
        visit = not alone and show.guest_scenery and set(guests)
        nobody = visit or alone and (show.everything or show.scenery or bool(show.trips))
        photos = load_photos(con, people, show.videos, show.hidden, show.avoid + away, bool(nobody))
        photos = {i: photo for i, photo in photos.items() if i not in lost}
        photos = self._chosen_ones(con, photos, show, None if alone else set(guests) or None)
        # With only some trips, everything good in them is shown
        travelling = show.trips and photos.keys() <= self._trips.photos(con, show.trips)
        if visit:  # nothing of a trip of the house alone
            scenery = [t for t in self._scenery(con, photos) if any(p.who & visit for p in t)]
            return {i: photo for i, photo in photos.items() if not photo.nobody}, scenery
        if not alone or show.everything or travelling:
            return photos, []
        scenery = self._scenery(con, photos) if show.scenery else []
        return {i: photo for i, photo in photos.items() if not photo.nobody}, scenery

    def _chosen_ones(
        self, con, photos: dict[int, Photo], show: Settings, visit: set[int] | None = None
    ) -> dict[int, Photo]:
        """Leave only the photos of the years and the trips that the user wants.

        With guests, only if there is some of them there.
        """
        if show.years:
            some = {i: photo for i, photo in photos.items() if photo.year in show.years}
            theirs = visit is None or any(p.who & visit for p in some.values())
            photos = some if theirs else photos
        if show.trips:
            inside = self._trips.photos(con, show.trips)
            # The guests may not have been there: then, any of theirs
            some = {i: photo for i, photo in photos.items() if i in inside}
            theirs = some if visit is None else [p for p in some.values() if p.who & visit]
            photos = some if theirs else photos
        return photos

    def _scenery(self, con: sqlite3.Connection, photos: dict[int, Photo]) -> list[list[Photo]]:
        """Return the photos of each trip in which there is nobody, not even in the distance."""
        crowded = {i for (i,) in con.execute("SELECT DISTINCT photo_id FROM faces")}
        found = []
        for trip in self._trips.list(con):
            some = [photos[i] for i in trip.photos if i in photos]
            some = [p for p in some if not p.nobody or not p.duration and p.id not in crowded]
            if any(p.nobody for p in some) and not all(p.nobody for p in some):
                found.append(some)
        return found

    def list_trips(self) -> list[dict]:
        """Return the trips that can be chosen, and which ones are."""
        with self._lock:
            trips = self._trips.list(self._con)
            chosen = {trip.key for key in self.settings.trips if (trip := find_again(key, trips))}
            covers = choose_covers(self._con, trips)
            labels = self.labels.of(self._con, trips) if self.labels else {}
            guests = set(self._visiting() or self.settings.guests) - set(self._home())
            went = who_went(self._con, trips) if guests else {}
        return [
            {
                "key": t.key, "title": t.name, "when": t.when.removesuffix(f" de {t.year}"),
                "year": t.year, "cover": covers[t.key], "on": t.key in chosen,
                "labels": labels.get(t.key, []),
                "guests": not guests.isdisjoint(went.get(t.key, ())),
            }
            for t in trips
        ]  # fmt: skip

    def _end_trips(self) -> None:
        """Go back to all the photos once those of the trips that were chosen have been seen."""
        show = self.settings
        if not show.trips or self._guests() or not self._chooser or not self._chooser.photos:
            return
        since = float(self._saved("trips_since") or 0)
        if since and all(self._chooser.shown.get(i, 0) >= since for i in self._chooser.photos):
            show.trips = []
            self._save()
            self._start_again()

    def _plan(self, asked: bool = False) -> Photo | None:
        """Choose what is missing, and return the next photo that has to be read."""
        if asked:
            return self._take_unread([slide for slide in self._queue if slide.asked])
        self._welcome()
        self._fill()
        first = [self._first] if self._first else []
        return self._take_unread([*first, *self._queue])

    def _fill(self) -> None:
        """Choose what is missing, unless the photos have to be looked at before."""
        self._filling = False
        self._notice_changes()
        if not self._chooser or self._noticed != self._for:
            return
        whole = self._loaded > 0
        if not whole and not (self._rough and self._loaded == LOOKING):
            return  # what there is was chosen with something that has changed
        end = time.monotonic() + CHOOSING
        most = AHEAD if whole else FIRST_ONES
        new = [slide for slide in self._queue if not slide.old]
        while len(new) < most:
            if time.monotonic() > end:
                self._filling = True
                break
            slide = self._choose()
            if not slide:
                break
            before = new[-1] if new else self._first or self._current
            for _ in range(TRIES):  # with few photos, the same one could come twice in a row
                if not before or slide.photos != before.photos:
                    break
                slide = self._choose() or slide
            new.append(slide)
        old = [slide for slide in self._queue if slide.old]
        ready = sum(self._is_ready(slide) for slide in new if not slide.asked)
        waiting = self._filling or any(not (s.asked or self._is_ready(s)) for s in new)
        if ready >= ENOUGH or whole and not waiting:
            old = []
        self._queue = deque([*new, *old])

    def _take_unread(self, slides: list[Slide]) -> Photo | None:
        for slide in slides:
            for photo in slide.photos:
                if photo.copy not in self._ready and photo.copy not in self._loading:
                    self._loading.add(photo.copy)
                    return photo
        return None

    def _prepare(self, asked: bool = False) -> None:
        """Leave the photos that come next on the system drive, before they are needed."""
        failed = 0  # one after another
        while self.settings.on:
            photo = None
            try:
                with self._lock:
                    photo = self._plan(asked)
                if not photo:
                    time.sleep(0.02 if self._filling and not asked else 0.5)
                    continue
                read = self._load(photo, asked)
                with self._lock:
                    if read:
                        self._ready.add(photo.copy)
                    else:
                        self._lost.add(photo.id)
                        self._drop({photo.id})
                failed = 0 if read else failed + 1
                if failed > FAILURES and not asked:  # it is not only a photo: there is no hurry
                    time.sleep(min(20, failed - FAILURES))
            except Exception:
                log.exception("The screensaver could not prepare a photo")
                time.sleep(5)
            finally:
                with self._lock:
                    self._loading.discard(photo.copy if photo else 0)
