"""Search by the days that have a name, as Christmas Eve or the summer, and not only by their date.

Two things make it harder than it seems. A night goes on after midnight, so the hour of some photos
has to be read. And what somebody sent has the date when it arrived, which may be the day after:
those are shown apart, and the user says whether they are of that night.
"""

import logging
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from PIL import Image

from . import db
from .dates import MONTHS
from .db import Photo
from .drives import is_folder
from .places import fold

log = logging.getLogger(__name__)

DAWN = 6  # until this hour, a photo is still of the night before
LATE = 2  # days after which what was sent may still be of a feast
SHORT = 3  # days of a feast after which it matters when they were sent
DAY = re.compile(r"(?:19|20)\d\d-\d\d-\d\d")
SENT = re.compile(r"-WA\d{4}|^WhatsApp ", re.IGNORECASE)
HOUR = re.compile(r"(?<!\d)(?:19|20)\d{6}[_-]?([01]\d|2[0-3])[0-5]\d[0-5]\d")
JOINING = ("de", "del", "en", "la", "el", "las", "los", "y", "por")
READ = 200  # hours that are written each time
NONE = -1  # the hour of a photo that does not say it

Span = tuple[date, date]


def easter(year: int) -> date:
    """Return the Sunday of Easter (Meeus, Jones and Butcher)."""
    a, (b, c) = year % 19, divmod(year, 100)
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    n = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * n) // 451
    month, day = divmod(h + n - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _days(first: tuple[int, int], last: tuple[int, int] | None = None) -> Callable[[int], Span]:
    """Return what gives the first and the last day in a year. It may end in the next one."""
    last = last or first
    return lambda year: (date(year, *first), date(year + (last < first), *last))


def _holy_week(year: int) -> Span:
    sunday = easter(year)
    return sunday - timedelta(7), sunday + timedelta(1)


@dataclass(frozen=True)
class Feast:
    """Some days with a name. The year is that in which they begin."""

    name: str
    span: Callable[[int], Span]
    words: tuple[str, ...] = ()  # other ways to call it
    is_night: bool = False


FEASTS = {
    "nochebuena": Feast("Nochebuena", _days((12, 24)), ("noche buena",), True),
    "navidad": Feast("Navidad", _days((12, 24), (12, 26)), ("dia de navidad",)),
    "navidades": Feast("Navidades", _days((12, 24), (1, 6)), ("vacaciones de navidad",)),
    "nochevieja": Feast(
        "Nochevieja", _days((12, 31)), ("noche vieja", "fin de ano", "cap d'any"), True
    ),
    "ano-nuevo": Feast("Año Nuevo", _days((1, 1)), ("ano nuevo",)),
    "reyes": Feast("Reyes", _days((1, 5), (1, 6)), ("reyes magos", "dia de reyes")),
    "semana-santa": Feast("Semana Santa", _holy_week, ("semana santa", "pascua")),
    "san-juan": Feast("San Juan", _days((6, 23)), ("noche de san juan", "san juan"), True),
    "halloween": Feast("Halloween", _days((10, 31)), (), True),
    "primavera": Feast("Primavera", _days((3, 21), (6, 20))),
    "verano": Feast("Verano", _days((6, 21), (9, 22))),
    "otono": Feast("Otoño", _days((9, 23), (12, 20))),
    "invierno": Feast("Invierno", _days((12, 21), (3, 20))),
}
NIGHTS = [  # the days whose first hours are still of a feast: '12-25'
    (feast.span(2001)[1] + timedelta(1)).isoformat()[5:]
    for feast in FEASTS.values()
    if feast.is_night
]


def find(key: str) -> Feast | None:
    """Return a feast by its key, which can also be any day, as '2012-12-24'."""
    if key in FEASTS:
        return FEASTS[key]
    try:
        day = date.fromisoformat(key) if DAY.fullmatch(key) else None
    except ValueError:
        return None
    if not day:
        return None
    name = f"{day.day} de {MONTHS[day.month - 1]}"
    return Feast(name, lambda year: (day, day) if year == day.year else (date.max, date.max))


def split(text: str) -> tuple[str, int | None, str]:
    """Take a feast out of a search: which one, its year if it is said, and the other words."""
    words = text.split()
    folded = [fold(word.strip(",.")) for word in words]
    named = [
        (phrase.split(), key)
        for key, feast in FEASTS.items()
        for phrase in (fold(feast.name), *feast.words)
    ]
    for phrase, key in sorted(named, key=lambda one: -len(one[0])):
        for start in range(len(folded) - len(phrase) + 1):
            if folded[start : start + len(phrase)] == phrase:
                del words[start : start + len(phrase)], folded[start : start + len(phrase)]
                year = next(
                    (i for i, w in enumerate(folded) if re.fullmatch(r"(19|20)\d\d", w)), -1
                )
                said = int(folded[year]) if year >= 0 else None
                if year >= 0:
                    del words[year], folded[year]
                while folded and folded[0] in JOINING:
                    del words[0], folded[0]
                while folded and folded[-1] in JOINING:
                    del words[-1], folded[-1]
                return key, said, " ".join(words)
    return "", None, text


def write(key: str, year: int | None = None) -> str:
    """Write the name of a feast, with its year."""
    feast = find(key)
    if not feast:
        return ""
    year = year or (int(key[:4]) if DAY.fullmatch(key) else None)
    return f"{feast.name} de {year}" if year else feast.name


def name_day(day: date) -> str:
    """Return the key of the feast of one day that a day is, or the day itself."""
    for key, feast in FEASTS.items():
        first, last = feast.span(day.year)
        if first == last == day or key == "reyes" and day == last:
            return key
    return "navidad" if (day.month, day.day) == (12, 25) else day.isoformat()


def _year_of(feast: Feast, taken: str, hour: int) -> int | None:
    """Return the year of the feast in which a photo was taken, if it was in any."""
    parts = [int(part) for part in taken.split("-")]
    if len(parts) < 2:
        return None
    if len(parts) == 3:
        day = date(*parts)
        if feast.is_night and 0 <= hour < DAWN:
            day -= timedelta(1)
        begins = ends = day
    else:  # only the month is known: all of it has to be inside
        begins = date(parts[0], parts[1], 1)
        ends = (begins + timedelta(31)).replace(day=1) - timedelta(1)
    for year in (parts[0], parts[0] - 1):
        first, last = feast.span(year)
        if first <= begins and ends <= last:
            return year
    return None


def _is_sent(photo: Photo) -> bool:
    return bool(SENT.search(photo.path.rsplit("/", 1)[-1]))


def sort_out(
    con: sqlite3.Connection, key: str, photos: Iterable[Photo]
) -> tuple[list[Photo], list[Photo]]:
    """Return the photos of a feast, and those that somebody sent just after, which may be of it.

    Their year is that of the feast: the first of January is still of the Christmas of before.
    """
    feast = find(key)
    if not feast:
        return [], []
    photos = list(photos)
    hours = dict(con.execute("SELECT photo_id, hour FROM hours"))
    told = dict(con.execute("SELECT photo_id, day FROM told_days"))
    taken = _dates_of_cameras(con, photos)
    sure, maybe = [], []
    for photo in photos:
        real, day = taken.get(photo.id, (photo.id, photo.taken))
        known = told.get(photo.id) or day
        if not known:
            continue
        sent = _is_sent(photo) and photo.id not in taken and photo.id not in told
        hour = NONE if sent or photo.id in told else hours.get(real, NONE)
        year = _year_of(feast, known, hour)
        if year is not None:
            sure.append(photo._replace(year=year))
        elif sent and (year := _just_before(feast, known)) is not None:
            maybe.append(photo._replace(year=year))
    return sure, maybe


def _just_before(feast: Feast, day: str) -> int | None:
    """Return the year of the feast that ended just before a day, if it is a short one."""
    if len(day) != 10:
        return None
    here = date.fromisoformat(day)
    for year in (here.year, here.year - 1):
        first, last = feast.span(year)
        if (last - first).days < SHORT and timedelta(0) < here - last <= timedelta(LATE):
            return year
    return None


def _dates_of_cameras(con: sqlite3.Connection, photos: list[Photo]) -> dict[int, tuple[int, str]]:
    """Return, for what was sent and is also here as the camera made it, that one and its date."""
    stacks = {photo.stack for photo in photos if photo.stack and _is_sent(photo)}
    if not stacks:
        return {}
    original: dict[int, tuple[int, str]] = {}
    marks = ",".join(map(str, stacks))
    for photo in con.execute(f"SELECT {db.PHOTO} FROM album WHERE stack IN ({marks})"):
        photo = Photo(*photo)
        if photo.taken and len(photo.taken) == 10 and not _is_sent(photo):
            original.setdefault(photo.stack, (photo.id, photo.taken))
    return {
        photo.id: original[photo.stack]
        for photo in photos
        if photo.stack in original and _is_sent(photo)
    }


def tell(con: sqlite3.Connection, key: str, photos: Iterable[Photo], is_of_it: bool) -> None:
    """Remember what the user says of some photos: that they are of a feast, or not."""
    feast = find(key)
    rows = [
        (p.id, feast.span(p.year)[0].isoformat() if is_of_it else p.taken)
        for p in photos
        if p.taken
    ]
    with con:
        con.executemany("INSERT OR REPLACE INTO told_days VALUES (?, ?)", rows)


def forget(con: sqlite3.Connection, photos: Iterable[Photo]) -> None:
    """Undo it."""
    with con:
        con.executemany("DELETE FROM told_days WHERE photo_id = ?", [(p.id,) for p in photos])


def _hour_of(path: Path) -> int:
    """Return the hour when a photo was taken, by its name or by what the camera wrote in it."""
    if found := HOUR.search(path.name):
        return int(found[1])
    try:
        with Image.open(path) as image:
            exif = image.getexif()
            text = exif.get_ifd(0x8769).get(36867) or exif.get(306)
    except (OSError, ValueError, SyntaxError):
        return NONE
    found = re.match(r"\d{4}[:-]\d\d[:-]\d\d[ T]([01]\d|2[0-3]):", str(text))
    return int(found[1]) if found else NONE


def read_hours(con: sqlite3.Connection) -> int:
    """Read the hour of the photos of the days after a night. Return how many were new.

    They are few, so nothing has to be processed again. Those in a disk that is not here wait.
    """
    marks = ",".join("?" * len(NIGHTS))
    rows = con.execute(
        f"""SELECT p.id, d.path, f.path FROM photos p
            JOIN files f ON f.photo_id = p.id AND f.state = ?
            JOIN folders d ON d.id = f.folder_id AND d.active
            WHERE LENGTH(p.taken) = 10 AND SUBSTR(p.taken, 6) IN ({marks})
              AND p.duration IS NULL AND p.id NOT IN (SELECT photo_id FROM hours)
            GROUP BY p.id""",
        (db.DONE, *NIGHTS),
    ).fetchall()
    here = {root: is_folder(Path(root)) for root in {root for _, root, _ in rows}}
    waiting = [(photo, Path(root, path)) for photo, root, path in rows if here[root]]
    for start in range(0, len(waiting), READ):
        read = [(photo, _hour_of(path)) for photo, path in waiting[start : start + READ]]
        with con:
            con.executemany("INSERT OR REPLACE INTO hours VALUES (?, ?)", read)
    return len(waiting)
