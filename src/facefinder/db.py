"""SQLite storage for photos, faces and people."""

import json
import logging
import shutil
import sqlite3
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .video import is_video

log = logging.getLogger(__name__)

COPIES = "copies.txt"  # next to the database, where its copies are

# files.state
# KNOWN: another computer of the house told who is in it, but nobody processed it here. See recall
# HOUSE: it is not here but in another computer of the house: see cloud.py
PENDING, DONE, UNREADABLE, MISSING, KNOWN, HOUSE = range(6)
HOUSE_FOLDER = "casa:"  # and then the id of that computer and the one of its folder. Never active
# How a file that was missing is, once it comes back. Only what was processed has embeddings
BACK = f"""CASE WHEN (SELECT hash FROM photos WHERE id = photo_id) IS NULL THEN {PENDING}
    WHEN EXISTS (SELECT 1 FROM faces WHERE faces.photo_id = files.photo_id AND w > 0
                 AND embedding IS NULL) THEN {KNOWN} ELSE {DONE} END"""
# How a file is left when it is gone. One that had changed and was not read again is not the photo
# that is known, so without its date it will not be taken for it when it comes back
GONE = f"""state = {MISSING}, mtime = CASE WHEN state IN ({PENDING}, {UNREADABLE}) AND
    (SELECT hash FROM photos WHERE id = photo_id) NOTNULL THEN NULL ELSE mtime END"""
# The files 'f' that a backup keeps
KEPT = f"(f.state != {MISSING} OR f.id IN (SELECT file_id FROM concealed))"
# A face this much smaller than the people searched is just someone passing by
BACKGROUND = 0.4
PART = 4096  # vectors that are compared at once
TURN = 30  # seconds waiting for the others to write
VERSION = 3

# faces.source: 'manual' (set by the user, never changed), 'reference' (trusted
# example used to recognise others) or 'auto' (assigned by the program).
# Photos and faces use AUTOINCREMENT because the names of the thumbnails depend on
# their ids, so an id must never be used twice.
# Added in version 3
NEW_COLUMNS = {
    "photos": ("duration REAL", "lat REAL", "lon REAL", "place TEXT"),
    "files": ("video INTEGER NOT NULL DEFAULT 0",),
    "faces": ("second REAL", "seconds TEXT"),
}

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,   -- 'Grupo N' until the user names them
    hidden INTEGER NOT NULL DEFAULT 0,
    cover_id INTEGER,                           -- face shown as portrait
    cover_fixed INTEGER NOT NULL DEFAULT 0,     -- whether the user chose it
    born TEXT                                   -- the day or the month may be missing
);
CREATE TABLE IF NOT EXISTS folders (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,      -- the only absolute path: it changes between computers
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS ignored (  -- what the user leaves out of a folder
    folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
    path TEXT NOT NULL,             -- relative to it, with forward slashes
    PRIMARY KEY (folder_id, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS photos ( -- a picture, wherever its files are
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash BLOB UNIQUE,               -- SHA-256 of the file, once processed
    year INTEGER,
    taken TEXT,                     -- '2018-12-26', or without the day or the month
    fingerprint BLOB,               -- 256 bits, to find photos almost equal
    stack INTEGER,                  -- id of the main photo among those almost equal
    duration REAL,                  -- seconds; only videos have it
    lat REAL, lon REAL,
    place TEXT                      -- 'Alp, Gerona, España'
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
    path TEXT NOT NULL,             -- relative to its folder, with forward slashes
    size INTEGER,
    mtime INTEGER,
    photo_id INTEGER NOT NULL REFERENCES photos(id),
    state INTEGER NOT NULL DEFAULT {PENDING},
    video INTEGER NOT NULL DEFAULT 0,
    UNIQUE (folder_id, path)
);
CREATE TABLE IF NOT EXISTS concealed ( -- files that the user hid in Windows. They are MISSING, so
                                    -- they are not seen anywhere, but they go into the backup
    file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    changed INTEGER NOT NULL        -- whether it is not the photo that is known, or not yet
);
CREATE TABLE IF NOT EXISTS faces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id INTEGER REFERENCES photos(id) ON DELETE CASCADE,
    x INTEGER, y INTEGER, w INTEGER, h INTEGER,
    embedding BLOB,                 -- 512 float16 values, normalised
    quality REAL,                   -- higher for sharp faces that look at the camera
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    source TEXT CHECK (source IN ('manual', 'reference', 'auto')),
    score REAL,
    second REAL,                    -- in a video, when it is seen best
    seconds TEXT                    -- in a video, all the moments, as a JSON list
);
CREATE TABLE IF NOT EXISTS ratings (  -- how good a portrait a face is: see portraits.py
    face_id INTEGER PRIMARY KEY REFERENCES faces(id) ON DELETE CASCADE,
    cut REAL NOT NULL,              -- how much of it is beyond the edge of the photo, from 0 to 1
    charm REAL NOT NULL             -- smiling, with the eyes open and sharp, from 0 to 1
);
CREATE TABLE IF NOT EXISTS looks (  -- what is seen, to find it with words
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    second REAL,                    -- in a video, when
    vector BLOB NOT NULL            -- 768 float16 values, normalised
);
CREATE INDEX IF NOT EXISTS looks_photo ON looks(photo_id);
CREATE TABLE IF NOT EXISTS rejections (  -- "this face is not this person"
    face_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (face_id, person_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS examples (  -- faces that another computer of the house knows
    origin TEXT NOT NULL,           -- which one
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    year INTEGER NOT NULL,          -- 0 if nobody knows
    hash BLOB NOT NULL,             -- of its photo, which may be here too
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS examples_person ON examples(person_id);
CREATE TABLE IF NOT EXISTS different (  -- "these two are not the same person", with a < b
    a INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    b INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (a, b)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS suggestions (  -- pairs that may be the same person
    source INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    target INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    score REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS trip_photos (  -- in which trip the user has put a photo
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    trip TEXT NOT NULL              -- its key, or nothing if it is in none
);
CREATE TABLE IF NOT EXISTS hours (  -- when, only for those of just after a night: see feasts.py
    photo_id INTEGER PRIMARY KEY,
    hour INTEGER NOT NULL           -- or -1 if the photo does not say it
);
CREATE TABLE IF NOT EXISTS told_days (  -- of which day the user says that a photo is
    photo_id INTEGER PRIMARY KEY,
    day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value);
CREATE TABLE IF NOT EXISTS kept_here (  -- what another computer told only to this one: see sync.py
    kind TEXT,    -- 'photo', by its contents, or 'person', by the name that all of them use
    key TEXT,
    origin TEXT,  -- the only computer that can hear about it
    PRIMARY KEY (kind, key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS files_photo ON files(photo_id, state);
CREATE INDEX IF NOT EXISTS faces_photo ON faces(photo_id);
DROP INDEX IF EXISTS faces_person;
-- With all that is asked of the faces, as reading them one by one also reads their embeddings
CREATE INDEX IF NOT EXISTS faces_light ON faces(person_id, photo_id, w, h, quality, score, second);
CREATE INDEX IF NOT EXISTS photos_stack ON photos(stack);
-- The photos that can be seen, each with one of its files
CREATE VIEW IF NOT EXISTS album AS
    SELECT p.*, f.path, f.size, d.path AS folder
    FROM photos p JOIN files f ON f.id = (
        SELECT f.id FROM files f JOIN folders d ON d.id = f.folder_id AND d.active
        WHERE f.photo_id = p.id AND f.state != {MISSING} ORDER BY f.state != {DONE}, f.id LIMIT 1)
    JOIN folders d ON d.id = f.folder_id;
-- The same, and those that only other computers of the house have
CREATE VIEW IF NOT EXISTS house AS
    SELECT * FROM album UNION ALL
    SELECT p.*, f.path, f.size, d.path AS folder
    FROM photos p JOIN files f ON f.id = (
        SELECT MIN(id) FROM files WHERE photo_id = p.id AND state = {HOUSE})
    JOIN folders d ON d.id = f.folder_id
    WHERE NOT EXISTS (SELECT 1 FROM files f JOIN folders d ON d.id = f.folder_id AND d.active
                      WHERE f.photo_id = p.id AND f.state != {MISSING});
"""


class Connection(sqlite3.Connection):
    """One of several that write at once: the pages, the television, the processing and the others.

    In a 'with' block it takes its turn to write from the beginning, waiting for it. Otherwise it
    could read, somebody else write, and then it would be told at once that the database is locked,
    as what it had read is not true any more. No wait helps with that.
    """

    def __enter__(self) -> "Connection":
        if not self.in_transaction:
            waiting = object()
            _waiting.add(waiting)
            try:
                self.execute("BEGIN IMMEDIATE")
            finally:
                _waiting.discard(waiting)
        return super().__enter__()


_waiting: set[object] = set()  # those that want to write, in any thread


def give_turn() -> None:
    """Let the others write, between two parts of a long work.

    SQLite does not have a queue: who waits only tries now and then, so whoever writes one time
    after another would always be first.
    """
    end = time.monotonic() + 1
    while _waiting and time.monotonic() < end:
        time.sleep(0.005)


def is_busy(error: Exception) -> bool:
    """Tell whether somebody else was writing for too long, so that it may go well later."""
    codes = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF in codes


def join(path: Path, any_thread: bool = False) -> sqlite3.Connection:
    """Open a database that is already created."""
    return sqlite3.connect(path, timeout=TURN, factory=Connection, check_same_thread=not any_thread)


def use_wal(con: sqlite3.Connection) -> None:
    """Let the others read while one writes. It is written in the file, so only the first one does.

    To change it needs the file for itself, and SQLite does not wait for its turn there.
    """
    end = time.monotonic() + TURN
    while True:
        try:
            if con.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                con.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            if not is_busy(error) or time.monotonic() > end:
                raise
            time.sleep(0.02)


def connect(path: Path) -> sqlite3.Connection:
    """Open the database, creating it if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = join(path)
    con.execute("PRAGMA foreign_keys = ON")
    use_wal(con)  # searches keep working while photos are indexed
    if con.execute("PRAGMA user_version").fetchone()[0] == 2:
        with con:
            con.execute("DROP VIEW IF EXISTS house")
            con.execute("DROP VIEW album")  # it is created again with the new columns
            for table, columns in NEW_COLUMNS.items():
                for column in columns:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
            con.execute(f"PRAGMA user_version = {VERSION}")
    con.executescript(SCHEMA)
    if con.execute("PRAGMA user_version").fetchone()[0] != VERSION:  # to say it again is to write
        con.execute(f"PRAGMA user_version = {VERSION}")
    return con


def is_whole(path: Path) -> bool:
    """Tell whether a copy of a database, which nobody is using, can be read to the end."""
    try:
        con = sqlite3.connect(path.resolve().as_uri() + "?immutable=1", uri=True)
        try:
            return con.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        finally:
            con.close()
    except sqlite3.DatabaseError:
        return False


def backup(database: Path, folder: Path) -> bool:
    """Copy the database to another drive. The last seven weekdays are kept.

    A damaged one never takes the place of a good copy. Return whether it was whole.
    """
    folder.mkdir(parents=True, exist_ok=True)
    partial = folder / "faces.part"
    partial.unlink(missing_ok=True)
    source, target = sqlite3.connect(database, timeout=TURN), sqlite3.connect(partial)
    try:
        source.backup(target)
    except sqlite3.DatabaseError as error:
        if is_busy(error):
            raise
        log.error("The database cannot be copied: %s", error)
        return False
    finally:
        source.close()
        target.close()
    if not is_whole(partial):
        log.error("The database is damaged: the copies of the other days stay as they are")
        partial.unlink()
        return False
    partial.replace(folder / f"faces-{time.localtime().tm_wday}.db")
    database.with_name(COPIES).write_text(str(folder), "utf-8")  # to find them without opening it
    return True


def recover(database: Path) -> float | None:
    """Put the last good copy in the place of a damaged database, which is kept next to it.

    Return when the copy is from, or None if there is none.
    """
    try:
        folder = Path(database.with_name(COPIES).read_text("utf-8"))
    except OSError:
        return None
    copies = sorted(folder.glob("faces-[0-6].db"), key=lambda p: p.stat().st_mtime, reverse=True)
    good = next((path for path in copies if is_whole(path)), None)
    if not good:
        return None
    partial = database.with_name("faces.part")
    shutil.copyfile(good, partial)
    now = f"{time.time():.0f}"
    for end in ("", "-wal", "-shm"):  # what was not in the file yet belongs to the damaged one
        old = database.with_name(database.name + end)
        if old.exists():
            old.replace(database.with_name(f"faces-damaged-{now}.db{end}"))
    partial.replace(database)
    log.warning("The database was damaged, and a copy has taken its place")
    return good.stat().st_mtime


def read_setting(con: sqlite3.Connection, key: str, usual):
    """Return something kept as JSON or, if it is damaged or missing, the usual."""
    row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    try:
        value = json.loads(row[0]) if row else usual
    except (TypeError, ValueError):
        value = None
    if isinstance(value, type(usual)):
        return value
    log.warning("The setting '%s' was damaged, and starts again", key)
    return usual


def library(con: sqlite3.Connection) -> str:
    """Return the folder of the cache for this database, which has none if it is the first one."""
    row = con.execute("SELECT value FROM settings WHERE key = 'library'").fetchone()
    return row[0] if row else ""


def to_blob(embedding: np.ndarray) -> bytes:
    """Pack an embedding for storage."""
    return embedding.astype(np.float16).tobytes()


def from_blobs(blobs: Sequence[bytes], length: int = 512) -> np.ndarray:
    """Unpack stored embeddings into one float32 matrix."""
    return np.frombuffer(b"".join(blobs), np.float16).reshape(-1, length).astype(np.float32)


def compare(vectors: np.ndarray, one: np.ndarray) -> np.ndarray:
    """Return how much each row looks like a vector. They are kept in half the memory: see looks."""
    one = one.astype(np.float32)
    parts = [vectors[i : i + PART].astype(np.float32) @ one for i in range(0, len(vectors), PART)]
    return np.concatenate(parts) if parts else np.empty(0, np.float32)


def person_id(con: sqlite3.Connection, name: str, create: bool = False) -> int:
    """Return the id of a person by name."""
    if create:
        con.execute("INSERT OR IGNORE INTO people(name) VALUES (?)", (name,))
    row = con.execute("SELECT id FROM people WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise SystemExit(f"Unknown person: {name}. Run 'faces people' to see the names.")
    return row[0]


class Photo(NamedTuple):
    """A photo found in a search."""

    id: int
    folder: str
    path: str
    year: int | None
    taken: str | None
    stack: int | None
    size: int
    duration: float | None
    lat: float | None
    lon: float | None
    place: str | None

    @property
    def file(self) -> Path:
        """Where it is in this computer."""
        return Path(self.folder, self.path)

    @property
    def is_away(self) -> bool:
        """Whether only other computers of the house have it."""
        return self.folder.startswith(HOUSE_FOLDER)


PHOTO = "id, folder, path, year, taken, stack, COALESCE(size, 0), duration, lat, lon, place"


def find_photos(
    con: sqlite3.Connection,
    people: Sequence[int],
    match_any: bool = False,
    year_from: int | None = None,
    year_to: int | None = None,
    alone: bool = False,
) -> list[Photo]:
    """Return the photos with all the given people, or with any of them.

    With alone, nobody else may be in the photo. That is only known for the photos
    already processed, and people far away in the background do not count.
    """
    rows = con.execute(
        f"""SELECT {PHOTO} FROM (
             SELECT p.*, MIN(f.w) AS face FROM faces f JOIN house p ON p.id = f.photo_id
             WHERE f.person_id IN (SELECT value FROM json_each(:people))
               AND (:first IS NULL OR p.year >= :first) AND (:last IS NULL OR p.year <= :last)
             GROUP BY p.id HAVING COUNT(DISTINCT f.person_id) >= :needed) found
           WHERE NOT :alone OR (hash IS NOT NULL AND NOT EXISTS (
             SELECT 1 FROM faces o WHERE o.photo_id = found.id AND o.w > :background * face
               AND (o.person_id IS NULL
                    OR o.person_id NOT IN (SELECT value FROM json_each(:people)))))
           ORDER BY year DESC, path""",
        {
            "people": json.dumps(list(people)),
            "needed": 1 if match_any else len(set(people)),
            "first": year_from,
            "last": year_to,
            "alone": alone,
            "background": BACKGROUND,
        },
    )
    photos = [Photo(*row) for row in rows]
    if match_any or len(set(people)) < 2:
        return photos
    return [photo for photo in photos if not photo.duration or _meet(con, photo.id, people)]


def _meet(con: sqlite3.Connection, video: int, people: Sequence[int]) -> bool:
    """Tell whether people are seen at the same moment of a video."""
    rows = con.execute(
        """SELECT person_id, seconds FROM faces
           WHERE photo_id = ? AND person_id IN (SELECT value FROM json_each(?))""",
        (video, json.dumps(list(people))),
    )
    moments: dict[int, set[int]] = {}
    for person, seconds in rows:
        near = {round(second) + d for second in json.loads(seconds or "[]") for d in (-1, 0, 1)}
        moments.setdefault(person, set()).update(near)
    return len(moments) == len(set(people)) and bool(set.intersection(*moments.values()))


def has_photos(con: sqlite3.Connection) -> bool:
    """Tell whether there is any photo to show, without reading them all."""
    rows = con.execute("SELECT path, hash IS NULL FROM house")
    return any(not (waits and is_video(path)) for path, waits in rows)


def all_photos(con: sqlite3.Connection, waiting: bool = False) -> list[Photo]:
    """Return everything that has been processed, the latest first.

    waiting adds the photos that have not been opened yet, with what their names tell. Not the
    videos: how long they last is needed to show them.
    """
    which = "1" if waiting else "hash IS NOT NULL"
    rows = con.execute(f"SELECT {PHOTO}, hash IS NULL FROM house WHERE {which}"
                       " ORDER BY year DESC, path")  # fmt: skip
    return [Photo(*row[:-1]) for row in rows if not (row[-1] and is_video(row[2]))]


def years(con: sqlite3.Connection) -> Counter[int]:
    """Count what has been processed of each year."""
    rows = con.execute(
        "SELECT year, COUNT(*) FROM house WHERE hash IS NOT NULL AND year > 0 GROUP BY year"
    )
    return Counter(dict(rows.fetchall()))


def group_copies(photos: Sequence[Photo]) -> list[Photo]:
    """Keep one photo of each stack: the main one or, if it is not there, the largest."""
    best: dict[int, Photo] = {}
    for photo in photos:
        key = photo.stack or photo.id
        old = best.get(key)
        if old is None or old.id != key and (photo.id == key or photo.size > old.size):
            best[key] = photo
    kept = {photo.id for photo in best.values()}
    return [photo for photo in photos if photo.id in kept]


def copies(con: sqlite3.Connection, photo: int) -> list[int]:
    """Return the photos in the same stack, the main one first."""
    rows = con.execute(
        """SELECT id FROM album WHERE stack = (SELECT stack FROM photos WHERE id = ?)
           ORDER BY id != stack, path""",
        (photo,),
    ).fetchall()
    return [row[0] for row in rows] or [photo]


def stack_sizes(con: sqlite3.Connection) -> dict[int, int]:
    """Count the photos of each stack that has more than one."""
    return dict(
        con.execute(
            "SELECT stack, COUNT(*) FROM album WHERE stack IN"
            " (SELECT stack FROM photos GROUP BY stack HAVING COUNT(*) > 1)"
            " GROUP BY stack HAVING COUNT(*) > 1"
        )
    )


def files_of(con: sqlite3.Connection, photo: int) -> list[Path]:
    """Return every place where a photo is, the one in use first."""
    rows = con.execute(
        """SELECT d.path, f.path FROM files f JOIN folders d ON d.id = f.folder_id AND d.active
           WHERE f.photo_id = ? AND f.state != ? ORDER BY f.state != ?, f.id""",
        (photo, MISSING, DONE),
    )
    return [Path(*row) for row in rows]


@dataclass
class Person:
    """Someone in the collection, or a group that still has no name."""

    id: int
    name: str
    hidden: bool
    cover: int | None
    born: str | None
    photos: int


def list_people(con: sqlite3.Connection) -> list[Person]:
    """Return everyone who appears in some photo, most frequent first."""
    rows = con.execute(
        """SELECT n.id, n.name, n.hidden, n.cover_id, n.born, COUNT(DISTINCT p.id) AS photos
           FROM people n JOIN faces f ON f.person_id = n.id
           JOIN house p ON p.id = f.photo_id
           GROUP BY n.id ORDER BY photos DESC, n.name"""
    )
    return [Person(*row) for row in rows]


RECENT = 3  # years, counting back from the last photo of a person
BEST = 40  # faces of each person among which the portrait is chosen
IS_CUT = "COALESCE(r.cut, 0) > 0.03"  # a face that reaches the edge of its photo
# The quality goes from about 18 to 26, so a smile can win, but not with a face that is not clear
APPEAL = "COALESCE(f.quality, 0) + 8 * COALESCE(r.charm, 0)"
# Every face of somebody with its place, from the best portrait to the worst
RANKED = f"""WITH candidates AS (
      SELECT f.id, f.person_id, f.w, f.score, {APPEAL} AS appeal, {IS_CUT} AS cut, p.year,
             r.face_id IS NOT NULL AS rated, p.folder LIKE 'casa:%' AS away,
             MAX(CASE WHEN f.w >= 90 AND NOT {IS_CUT} THEN p.year END)
                 OVER (PARTITION BY f.person_id) AS last
      FROM faces f JOIN house p ON p.id = f.photo_id LEFT JOIN ratings r ON r.face_id = f.id
      WHERE f.person_id IS NOT NULL),
    ranked AS (
      SELECT id, person_id, rated, ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY
          away, w < 50, cut, w < 90, COALESCE(year, 0) <= last - {RECENT}, appeal DESC,
          score DESC) AS place
      FROM candidates)"""


def unrated_faces(con: sqlite3.Connection) -> list[int]:
    """Return the best faces of everyone that nobody has rated yet."""
    rows = con.execute(f"{RANKED} SELECT id FROM ranked WHERE place <= ? AND NOT rated", (BEST,))
    return [face for (face,) in rows]


def save_ratings(con: sqlite3.Connection, ratings: Sequence[tuple[int, float, float]]) -> None:
    """Save how much of each face is cut, and its charm."""
    with con:
        con.executemany(  # the face may have gone while it was being rated
            "INSERT OR REPLACE INTO ratings SELECT id, ?2, ?3 FROM faces WHERE id = ?1", ratings
        )


def choose_covers(con: sqlite3.Connection) -> None:
    """Give everyone a portrait: a whole face, clear and smiling, among their most recent ones.

    The one chosen by the user stays for as long as it is still theirs.
    """
    with con:
        con.execute(
            """UPDATE people SET cover_fixed = 0
               WHERE cover_fixed AND (SELECT person_id FROM faces WHERE id = cover_id) IS NOT id"""
        )
    # It looks at every face, so it is not done while nobody else can write
    best = con.execute(
        f"""{RANKED} SELECT ranked.id, person_id FROM ranked JOIN people n ON n.id = person_id
            WHERE place = 1 AND NOT cover_fixed AND cover_id IS NOT ranked.id"""
    ).fetchall()
    if not best:
        return
    with con:
        con.executemany(
            """UPDATE people SET cover_id = ?1 WHERE id = ?2 AND NOT cover_fixed
               AND (SELECT person_id FROM faces WHERE id = ?1) = ?2""",
            best,
        )


def portraits(con: sqlite3.Connection, person: int, limit: int) -> list[int]:
    """Return the clearest faces of a person, at most a few per year, the latest first."""
    rows = con.execute(
        f"""SELECT id FROM (
             SELECT f.id, p.year, ROW_NUMBER() OVER (
                 PARTITION BY p.year ORDER BY p.folder LIKE 'casa:%', {IS_CUT}, f.w < 90,
                     {APPEAL} DESC, f.score DESC) AS place
             FROM faces f JOIN house p ON p.id = f.photo_id
             LEFT JOIN ratings r ON r.face_id = f.id WHERE f.person_id = ?)
           WHERE place <= 6 ORDER BY year DESC, place LIMIT ?""",
        (person, limit),
    )
    return [row[0] for row in rows]


def ages_of(con: sqlite3.Connection, person: int, limit: int = 4) -> list[int]:
    """Return a few clear faces of a person from different years, the latest first."""
    rows = con.execute(
        f"""SELECT id, year, clear, ROW_NUMBER() OVER (
               PARTITION BY year ORDER BY NOT clear, appeal DESC, score DESC) AS place
           FROM (SELECT f.id, COALESCE(p.year, 0) AS year, {APPEAL} AS appeal, f.score,
                        f.w >= 60 AND COALESCE(f.score, 1) >= 0.6 AND NOT {IS_CUT} AS clear
                 FROM faces f JOIN house p ON p.id = f.photo_id
                 LEFT JOIN ratings r ON r.face_id = f.id WHERE f.person_id = ?)
           ORDER BY NOT clear, place, year DESC""",
        (person,),
    ).fetchall()
    years = [row for row in rows if row[2] and row[3] == 1]
    if len(years) > limit:  # closer together near the present, where people look like now
        last = len(years) - 1
        rows = [years[round(last * (i / (limit - 1)) ** 1.5)] for i in range(limit)]
    return [row[0] for row in sorted(rows[:limit], key=lambda row: -row[1])]


def together(con: sqlite3.Connection, photos: Sequence[int]) -> dict[int, int]:
    """Count in how many of the given photos each person appears."""
    return dict(
        con.execute(
            """SELECT person_id, COUNT(DISTINCT photo_id) FROM faces
               WHERE photo_id IN (SELECT value FROM json_each(?)) AND person_id IS NOT NULL
               GROUP BY person_id""",
            (json.dumps(list(photos)),),
        )
    )


def in_company(con: sqlite3.Connection) -> dict[int, int]:
    """Count the people with a name who are in the photos of each group without one."""
    rows = con.execute(
        """WITH seen AS (SELECT DISTINCT f.photo_id, f.person_id,
                                n.name GLOB 'Grupo [0-9]*' AS unnamed
                         FROM faces f JOIN people n ON n.id = f.person_id
                         WHERE f.photo_id IS NOT NULL AND NOT n.hidden),
                known AS (SELECT photo_id, COUNT(*) AS people FROM seen
                          WHERE NOT unnamed GROUP BY photo_id)
           SELECT s.person_id, SUM(k.people) FROM seen s JOIN known k USING (photo_id)
           WHERE s.unnamed GROUP BY s.person_id"""
    )
    return dict(rows.fetchall())


def of_no_interest(con: sqlite3.Connection, least: float = 0.6) -> list[int]:
    """Return the groups without a name who are nearly always with people of no interest.

    They are the classmates of a child, or the guests of a wedding. Whoever is often with
    somebody who has a name is left out.
    """
    rows = con.execute(
        """WITH seen AS (SELECT DISTINCT f.photo_id, f.person_id, n.hidden,
                                n.name NOT GLOB 'Grupo [0-9]*' AS named
                         FROM faces f JOIN people n ON n.id = f.person_id
                         WHERE f.photo_id IS NOT NULL),
                photo AS (SELECT photo_id, SUM(hidden) AS away FROM seen GROUP BY photo_id)
           SELECT s.person_id FROM seen s JOIN photo p USING (photo_id)
           WHERE NOT s.named AND NOT s.hidden GROUP BY s.person_id
           HAVING COUNT(*) >= 3 AND AVG(p.away > 0) >= ? ORDER BY COUNT(*) DESC""",
        (least,),
    )
    return [person for (person,) in rows]


def share_named(con: sqlite3.Connection) -> float:
    """Return how many of the photos with somebody already have a person with a name."""
    named, total = con.execute(
        # Person by person, as then it is all in an index: ten times faster than photo by photo
        """SELECT COUNT(DISTINCT CASE WHEN n.known THEN f.photo_id END), COUNT(DISTINCT f.photo_id)
           FROM (SELECT id, name NOT GLOB 'Grupo [0-9]*' AND NOT hidden AS known FROM people
                 WHERE NOT (hidden AND name GLOB 'Grupo [0-9]*')) n
           CROSS JOIN faces f ON f.person_id = n.id"""
    ).fetchone()
    return (named or 0) / total if total else 0.0


def faces_of(con: sqlite3.Connection, person: int) -> list[tuple]:
    """Return (face, photo, year, score, path, second), the clearest matches first."""
    return con.execute(
        """SELECT f.id, p.id, p.year, f.score, p.path, f.second FROM faces f
           JOIN album p ON p.id = f.photo_id
           WHERE f.person_id = ? ORDER BY f.score IS NULL, f.score DESC""",
        (person,),
    ).fetchall()


def faces_in(con: sqlite3.Connection, photo: int) -> list[tuple]:
    """Return (face, x, y, w, h, seconds, born, name) for a photo, the people that matter first."""
    return con.execute(
        """SELECT f.id, f.x, f.y, f.w, f.h, f.seconds, n.born, n.name FROM faces f
           LEFT JOIN people n ON n.id = f.person_id WHERE f.photo_id = ?
           ORDER BY n.id IS NULL OR n.name GLOB 'Grupo [0-9]*', f.w * f.h DESC""",
        (photo,),
    ).fetchall()
