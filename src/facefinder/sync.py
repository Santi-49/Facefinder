"""Share the names and the corrections among the computers of the house, with none in charge.

See share.py for how two computers of the house do it by themselves. Until it is turned on there is
nothing of this in the database.

Each decision is a record: how a person is called, that two people are the same, or whose a face
is. A face is known by the contents of its photo and where it is in it, so each computer may have
its own folders. When two computers meet, they exchange the records that the other has not seen.
What a person decided wins over what the program did. Between two people, the last one wins. 'Last'
does not depend only on the clocks: whoever had already seen a decision always comes after it.

The tables of the program are written again from all the records, never from the order in which they
arrived. That is why everybody ends with the same, whoever met whom and whatever was cut.
"""

import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from base64 import b64decode, b64encode
from collections.abc import Callable, Iterable
from functools import lru_cache
from itertools import batched
from pathlib import Path
from typing import NamedTuple

import numpy as np

from . import safe
from .db import HOUSE, from_blobs, give_turn, read_setting, to_blob
from .families import replace
from .folders import is_theirs
from .group import CLEAR
from .people import is_named
from .places import fold

log = logging.getLogger(__name__)

VERSION = 1
SHARED = 3  # faces of each person and year that are told, as examples to recognise them
HEARD = 10  # the same, of those that another computer recognised by itself
HEARD_LEAST = 3  # with fewer in a year, a mistake would look as typical as the rest
NAME = "facefinder-"  # of the files in the shared folder
MOST_LATE = 3600_000  # milliseconds between two clocks. Beyond that, 'last' means nothing
ALIKE = 0.5  # two people with the same name and faces at least this alike are the same
MORE = (
    "families",
    "trips",
    "unwanted",
    "saver",
    "television",
    "trip_name",
    "trip_label",
    "trip_cover",
    "trip_made",
    "trip_photo",
    "disk_name",
)  # what is not about one person or face
# What is said of a trip: where it is in the settings, by trip, and how its card calls it
OF_PHOTOS = ("face", "unwanted", "trip_photo")  # the kinds that are about one photo
ABOUT_TRIPS = {
    "trip_name": ("trip_names", "name"),
    "trip_label": ("trip_labels", "is"),
    "trip_cover": ("trip_covers", "photo"),
    "trip_made": ("trips_made", "name"),
}
# What was chosen for the television, the same from any computer. Not the folders, nor the keys
CHOICES = (
    "years", "trips", "everything", "seconds", "memory", "calm", "pairs", "pairs_every",
    "birthdays", "birthdays_every", "place", "date", "clock", "scenery", "videos", "volume",
    "guest_scenery", "all_photos", "screens_control", "usual_asked", "pin",
)  # fmt: skip
CHOSEN = ("family", "avoid")  # the same, with people
# What changes when the guests come, and how it was, so that any computer does it and undoes it
VISIT = ("later", "before_visit")
TELEVISION = ("tv_ip", "cast_id", "house")  # in the settings of the program
# The disk of the television, which is of all the house, and who is in it
DISK = (
    "disk",
    "disk_most",
    "disk_original",
    "disk_show",
    "disk_folders",
    "disk_search",
    "tv_originals",
)
TEXTS = (*DISK, "label_names", "tv_resting")  # what is copied as it is
DISK_PEOPLE = ("disk_people", "disk_family", "disk_who", "disk_out")
KEPT = 20  # exchanges that can be undone
AT_ONCE = 1000  # records each time: while they are written, nobody else can save anything
PRIVATE = "private_folders"  # in the settings, those that are not shared with all the house
HERE = "here"  # who told it, when it was this computer: see kept_here in db.py
SOME = "folder_for"  # and, of those, the computers that do know of each one
OVERLAP = 0.5  # of two boxes, to be the same face

NOW = "CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)"
SEEN = "COALESCE((SELECT value FROM settings WHERE key = 'sync_seen'), 0)"
QUIET = "NOT EXISTS (SELECT 1 FROM sync_quiet)"
TABLES = f"""
CREATE TABLE IF NOT EXISTS sync_people (uid TEXT PRIMARY KEY, person_id INTEGER);
CREATE TABLE IF NOT EXISTS sync_records (
    kind TEXT, key TEXT, value TEXT, manual INTEGER, stamp INTEGER, origin TEXT,
    PRIMARY KEY (kind, key)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sync_dirty (  -- what was changed here since the last time
    kind TEXT, id INTEGER, manual INTEGER, time INTEGER, seen INTEGER,
    PRIMARY KEY (kind, id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sync_joined (  -- who was joined to whom here: see people.merge
    person INTEGER, into_ INTEGER, was INTEGER  -- was: the id before it was gone
);
CREATE TABLE IF NOT EXISTS sync_quiet (on_ INTEGER);  -- while what others did is written
CREATE TABLE IF NOT EXISTS sync_undo (batch INTEGER, kind TEXT, key TEXT, value TEXT);
CREATE TABLE IF NOT EXISTS sync_asks (uid TEXT PRIMARY KEY, other TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS sync_looks (uid TEXT PRIMARY KEY, look TEXT);
-- Never 'OR REPLACE' here: the sentence that starts a trigger may say something else, and wins
CREATE TRIGGER IF NOT EXISTS sync_face AFTER UPDATE OF person_id, source ON faces
WHEN {QUIET} AND (OLD.person_id IS NOT NEW.person_id OR OLD.source IS NOT NEW.source) BEGIN
    DELETE FROM sync_dirty WHERE kind = 'face' AND id = NEW.id;
    INSERT INTO sync_dirty VALUES (
        'face', NEW.id, NEW.source IS 'manual' OR OLD.source IS 'manual', {NOW}, {SEEN});
END;
CREATE TRIGGER IF NOT EXISTS sync_new_face AFTER INSERT ON faces WHEN {QUIET} BEGIN
    DELETE FROM sync_dirty WHERE kind = 'face' AND id = NEW.id;
    INSERT INTO sync_dirty VALUES ('face', NEW.id, NEW.source IS 'manual', {NOW}, {SEEN});
END;
CREATE TRIGGER IF NOT EXISTS sync_person AFTER UPDATE OF name, born, hidden ON people
WHEN {QUIET} BEGIN
    DELETE FROM sync_dirty WHERE kind = 'person' AND id = NEW.id;
    INSERT INTO sync_dirty VALUES ('person', NEW.id, 1, {NOW}, {SEEN});
END;
CREATE TRIGGER IF NOT EXISTS sync_named AFTER UPDATE OF name ON people
WHEN {QUIET} AND OLD.name GLOB 'Grupo [0-9]*' BEGIN  -- nobody knew yet whose those faces are
    INSERT INTO sync_dirty SELECT 'face', id, source IS 'manual', {NOW}, {SEEN} FROM faces
        WHERE person_id = NEW.id AND id NOT IN (SELECT id FROM sync_dirty WHERE kind = 'face');
END;
CREATE TRIGGER IF NOT EXISTS sync_new_person AFTER INSERT ON people WHEN {QUIET} BEGIN
    DELETE FROM sync_dirty WHERE kind = 'person' AND id = NEW.id;
    INSERT INTO sync_dirty VALUES ('person', NEW.id, 1, {NOW}, {SEEN});
END;
CREATE TRIGGER IF NOT EXISTS sync_gone AFTER DELETE ON people WHEN {QUIET} BEGIN
    -- The id may be given again to another person, so who is gone keeps a negative one
    DELETE FROM sync_dirty WHERE kind = 'person' AND id = OLD.id;
    INSERT INTO sync_dirty SELECT 'person', MIN(0, COALESCE(MIN(id), 0)) - 1, 1, {NOW}, {SEEN}
        FROM sync_dirty WHERE kind = 'person';
    UPDATE sync_joined SET person = (SELECT MIN(id) FROM sync_dirty WHERE kind = 'person')
        WHERE person = OLD.id;
    UPDATE sync_joined SET into_ = (SELECT MIN(id) FROM sync_dirty WHERE kind = 'person')
        WHERE into_ = OLD.id;
    UPDATE sync_people SET person_id = (SELECT MIN(id) FROM sync_dirty WHERE kind = 'person')
        WHERE person_id = OLD.id;
END;
"""
TRIGGERS = (
    "sync_face",
    "sync_new_face",
    "sync_person",
    "sync_named",
    "sync_new_person",
    "sync_gone",
)


class SyncError(Exception):
    """What went wrong, told to the user."""


class Record(NamedTuple):
    """A decision, and what decides whether it wins over another about the same."""

    kind: str
    key: str
    value: dict | None
    manual: bool
    stamp: int
    origin: str

    @property
    def rank(self) -> tuple:
        """What is compared. The origin only breaks a tie, equally in every computer."""
        return (self.manual, self.stamp, self.origin)


class Ask(NamedTuple):
    """Two people with the same name who do not look the same."""

    uid: str
    name: str
    other: str


def identity(con: sqlite3.Connection) -> str:
    """Return what this computer is called in the cards. It is another one if it begins again."""
    return _get(con, "sync_id", "")


def turn_on(con: sqlite3.Connection) -> None:
    """Begin to note the changes. What was decided before counts as older than anything else."""
    if is_on(con):
        return
    con.executescript(TABLES)
    with con:
        _set(con, "sync_id", uuid.uuid4().hex)
        con.execute("DELETE FROM settings WHERE key IN ('sync_more', 'sync_saver')")
        con.execute("INSERT OR IGNORE INTO sync_dirty SELECT 'person', id, 1, 0, 0 FROM people")
        con.execute(
            "INSERT OR IGNORE INTO sync_dirty SELECT 'face', id, source IS 'manual', 0, 0"
            " FROM faces WHERE person_id IS NOT NULL OR source IS 'manual'"
        )


def turn_off(con: sqlite3.Connection) -> str:
    """Forget everything about the other computers. What they decided stays.

    Return the name of the file that this one left in the shared folder.
    """
    file = _name_file(con)
    with con:
        for name in TRIGGERS:
            con.execute(f"DROP TRIGGER IF EXISTS {name}")
        for name in ("people", "records", "dirty", "joined", "quiet", "undo", "asks", "looks"):
            con.execute(f"DROP TABLE IF EXISTS sync_{name}")
        con.execute(
            "DELETE FROM settings WHERE key IN ('sync_id', 'sync_seen', 'sync_left', 'sync_more',"
            " 'sync_saver', 'sync_shown')"
        )
    return file


def _name_file(con: sqlite3.Connection) -> str:
    return f"{NAME}{_get(con, 'sync_id', '')}.json"


def is_on(con: sqlite3.Connection) -> bool:
    """Tell whether the changes are being noted."""
    return bool(_get(con, "sync_id", ""))


def write_message(
    con: sqlite3.Connection, computer: str | None = None, decided: bool = False
) -> dict:
    """Return everything that another computer needs, or any of them if it is not said which.

    It can be only what was decided for the house, with nothing of each photo nor of the faces.
    """
    if not is_on(con):
        raise SyncError("Primero hay que encender la sincronización.")
    _catch_up(con)
    with con:
        _collect(con)
        _note_hidden(con)
    rows = con.execute("SELECT kind, key, value, manual, stamp, origin FROM sync_records")
    records = [[kind, key, json.loads(value), *more] for kind, key, value, *more in rows]
    private = find_private(con, computer)
    records = _leave_out(records, *private)
    if decided:
        records = [record for record in records if record[0] not in OF_PHOTOS]
    # Of what it is told, this is not for the others
    photos, others = (sorted(a - b) for a, b in zip(find_private(con), private, strict=True))
    message = {
        "version": VERSION,
        "from": _get(con, "sync_id", ""),
        "now": int(time.time() * 1000),
        "records": records,
    }
    if decided:
        return message
    people = [key for kind, key, *_ in records if kind == "person"]
    return message | {
        "looks": _describe(con, people, private[0]),
        "examples": _tell_examples(con, people, private[0]),
        "only": {"photos": photos, "people": others},
    }


def _note_hidden(con: sqlite3.Connection) -> None:
    """Remember who is only in what is not for everybody, also when they have no photos left."""
    hidden = find_private(con)[1]
    con.executemany(
        "INSERT OR IGNORE INTO kept_here VALUES ('person', ?, ?)", [(uid, HERE) for uid in hidden]
    )
    con.execute(  # until they are in some other photo
        """DELETE FROM kept_here WHERE kind = 'person' AND origin = ?1 AND key NOT IN (
               SELECT value FROM json_each(?2))
           AND EXISTS (SELECT 1 FROM sync_people s JOIN faces f ON f.person_id = s.person_id
                       WHERE s.uid = key)""",
        (HERE, json.dumps(list(hidden))),
    )


def _find_alone(con: sqlite3.Connection) -> set[str]:
    """Return those people who have no photos any more: nobody has to hear their names."""
    if not con.execute("SELECT 1 FROM kept_here LIMIT 1").fetchone():
        return set()
    return {
        uid for (uid,) in con.execute(
            "SELECT key FROM kept_here WHERE kind = 'person' AND origin = ? AND NOT EXISTS ("
            " SELECT 1 FROM sync_people s JOIN faces f ON f.person_id = s.person_id"
            " WHERE s.uid = key)", (HERE,),
        )
    }  # fmt: skip


def keep_here(con: sqlite3.Connection, origin: str, photos: Iterable[str], people=()) -> None:
    """Note what a computer tells only to this one. The caller saves it.

    What was already known here did not come from there, so nothing changes with it.
    """
    con.executemany(
        "INSERT OR IGNORE INTO kept_here SELECT 'photo', ?1, ?2 WHERE NOT EXISTS ("
        " SELECT 1 FROM photos WHERE hash = ?3)",
        [(digest, origin, bytes.fromhex(digest)) for digest in photos],
    )
    con.executemany(
        "INSERT OR IGNORE INTO kept_here SELECT 'person', ?1, ?2 WHERE NOT EXISTS ("
        " SELECT 1 FROM sync_people WHERE uid = ?1)",
        [(str(uid), origin) for uid in people],
    )


def _hear_only(con: sqlite3.Connection, origin: str, message: dict) -> None:
    """Take what is only for this computer, before anything else of a message."""
    only = message.get("only") or {}
    photos, people = set(only.get("photos", [])), set(only.get("people", []))
    keep_here(con, origin, photos, people)
    # What it tells now without saying that, it tells to everybody. What it does not mention may be
    # of a folder that it does not share any more, so it goes on being only for here
    told = {key.partition(":")[0] for kind, key, *_ in message["records"]}
    con.executemany(
        "DELETE FROM kept_here WHERE key = ? AND origin = ?",
        [(key, origin) for key in told - photos - people],
    )


def find_private(con: sqlite3.Connection, computer: str | None = None) -> tuple[set[str], set[str]]:
    """Return the photos and the people that a computer must not know of, or any if it is not said.

    They are those that are only in folders that are not shared with it, and what another one told
    only to this one, which nobody else has to hear from here.
    """
    some = read_setting(con, SOME, {})
    private = [
        folder for folder in read_setting(con, PRIVATE, [])
        if computer is None or computer not in some.get(str(folder), [])
    ]  # fmt: skip
    kept = con.execute(
        "SELECT kind, key FROM kept_here WHERE origin IS NOT ? AND origin != ?", (computer, HERE)
    ).fetchall()
    alone = _find_alone(con)
    if not private and not kept:
        return set(), alone
    with_us = [key.upper() for kind, key in kept if kind == "photo"]
    given = json.dumps(private), json.dumps(with_us)
    # That another computer has it too changes nothing: it is not told from here
    photos = f"""SELECT p.id FROM photos p WHERE EXISTS (
            SELECT 1 FROM files WHERE photo_id = p.id AND state != {HOUSE})
        AND NOT EXISTS (SELECT 1 FROM files WHERE photo_id = p.id AND state != {HOUSE}
                        AND folder_id NOT IN (SELECT value FROM json_each(?1)))
        UNION SELECT id FROM photos WHERE json_array_length(?2) AND HEX(hash) IN (
            SELECT value FROM json_each(?2))"""
    hashes = con.execute(
        f"SELECT hash FROM photos WHERE hash NOTNULL AND id IN ({photos})", given
    ).fetchall()
    people = con.execute(
        f"""SELECT s.uid FROM sync_people s WHERE EXISTS (
                SELECT 1 FROM faces WHERE person_id = s.person_id)
            AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.person_id = s.person_id
                            AND f.photo_id NOT IN ({photos}))""",
        given,
    ).fetchall()
    return (
        {digest.hex() for (digest,) in hashes} | {key for kind, key in kept if kind == "photo"},
        {uid for (uid,) in people} | alone | {key for kind, key in kept if kind == "person"},
    )


def _leave_out(records: list[list], photos: set[str], people: set[str]) -> list[list]:
    """Return the records without what is not shared."""
    if not photos and not people:
        return records
    left = []
    for kind, key, value, *more in records:
        if key.partition(":")[0] in photos or kind in ("person", "same") and key in people:
            continue
        if kind == "face" and value and value["person"] in people:
            continue
        if kind == "trip_cover" and value and value["photo"] in photos:
            continue
        if kind == "families":
            value = [
                family
                | {k: [uid for uid in family[k] if uid not in people] for k in ("people", "away")}
                for family in value or []
            ]
        if kind == "saver" and "people" in (value or {}):
            value = value | {"people": [uid for uid in value["people"] if uid not in people]}
        left.append([kind, key, value, *more])
    return left


class Changes(int):
    """How many decisions of another computer changed something here."""

    decided: bool = False  # whether some were of a person, and not only of the program


def is_behind(con: sqlite3.Connection) -> bool:
    """Tell whether something has changed here since the last time that it was collected."""
    return bool(con.execute("SELECT 1 FROM sync_dirty LIMIT 1").fetchone())


def mark(con: sqlite3.Connection, decided: bool = False) -> str:
    """Return something that changes whenever there is something new to tell.

    It can be only what people decided: what the program recognises changes all the time while there
    are photos being processed, and there is no hurry to tell it.
    """
    if not is_on(con):
        return ""
    only = " WHERE manual" if decided else ""
    known = con.execute(f"SELECT COUNT(*), TOTAL(stamp) FROM sync_records{only}").fetchone()
    dirty = con.execute(f"SELECT COUNT(*) FROM sync_dirty{only}").fetchone()
    private = [read_setting(con, PRIVATE, []), read_setting(con, SOME, {})]
    private.append(con.execute("SELECT COUNT(*) FROM kept_here").fetchone()[0])
    more = _read_more(con)
    seen = 0 if decided else _get(con, "sync_seen", 0)
    text = json.dumps([SHARED, *known, *dirty, seen, private, sorted(more.items())])
    return hashlib.sha1(text.encode()).hexdigest()


def mark_settings(con: sqlite3.Connection) -> str:
    """Return something that changes with what is told when it is only what was decided."""
    people = con.execute(
        "SELECT COUNT(*), TOTAL(stamp) FROM sync_records WHERE kind IN ('person', 'same')"
    ).fetchone()
    dirty = con.execute("SELECT COUNT(*) FROM sync_dirty WHERE kind = 'person'").fetchone()
    private = [read_setting(con, PRIVATE, []), read_setting(con, SOME, {})]
    more = [one for one in _read_more(con).items() if one[0][0] not in OF_PHOTOS]
    text = json.dumps([*people, *dirty, private, sorted(more)])
    return hashlib.sha1(text.encode()).hexdigest()


def read_message(
    con: sqlite3.Connection, message: dict, now: float | None = None, computer: str = ""
) -> Changes:
    """Take the decisions of another computer. Return how many changed something here.

    It is done in parts, for the user to save something meanwhile. If it is cut, the other computer
    tells it all again, and doing it twice changes nothing.
    """
    if not is_on(con):
        raise SyncError("Primero hay que encender la sincronización.")
    if message.get("version") != VERSION:
        raise SyncError("Los dos ordenadores tienen que tener la misma versión de Facefinder.")
    if message["from"] == _get(con, "sync_id", ""):
        raise SyncError("Esto es de este mismo ordenador.")
    now = time.time() * 1000 if now is None else now
    if message["now"] - now > MOST_LATE:  # the other way round, the other computer will notice
        raise SyncError("Los relojes no coinciden. Pon en hora los dos ordenadores.")
    _catch_up(con)
    with con:
        _collect(con)
        batch = con.execute("SELECT COALESCE(MAX(batch), 0) + 1 FROM sync_undo").fetchone()[0]
        _hear_only(con, computer or message["from"], message)
    news = [Record(*record) for record in message["records"]]
    known = {
        (kind, key): Record(kind, key, None, bool(manual), *more).rank
        for kind, key, manual, *more in con.execute(
            "SELECT kind, key, manual, stamp, origin FROM sync_records"
        )
    }
    better = [r for r in news if (r.kind, r.key) not in known or known[r.kind, r.key] < r.rank]
    won = []
    for some in batched(better, AT_ONCE, strict=False):
        give_turn()
        with con:
            new = [record for record in some if _store(con, record, batch)]
            if any(record.kind in MORE for record in new):  # if it is cut here: see _find_unseen
                _set(con, SHOWN, "[]")
            won += new
    with con:
        con.executemany(
            "INSERT OR REPLACE INTO sync_looks VALUES (?, ?)", message.get("looks", {}).items()
        )
        root, here = _show_the_rest(con)
        _set(con, SHOWN, json.dumps(MORE))
        learnt = "examples" in message and _keep_examples(con, message["from"], message["examples"])
        con.execute("DELETE FROM sync_undo WHERE batch <= ?", (batch - KEPT,))
        newest = max([_get(con, "sync_seen", 0), *(record.stamp for record in news)])
        _set(con, "sync_seen", newest)
    _show_faces_in_parts(con, root, here)
    who = [record for record in won if record.kind != "saver"]  # what changes who is who
    changes = Changes(len(who))
    changes.decided = learnt or any(r.manual or r.kind == "person" for r in who)
    return changes


def meet(con: sqlite3.Connection, folder: Path) -> tuple[int, list[str]]:
    """Take what the others left in a shared folder, and leave ours. Return the changes, and
    what could not be read.

    Each computer only writes its own file, so nobody can break what another one left.
    """
    if not is_on(con):
        raise SyncError("Primero hay que encender la sincronización.")
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        raise SyncError(f"No se encuentra {folder}.")
    if is_theirs(con, folder):
        raise SyncError("Esa carpeta es de tus fotos, y ahí no se escribe nada. Elige otra.")
    ours = folder / _name_file(con)
    changes, wrong = 0, []
    try:  # a copy of this database in another computer would write in the same file
        if json.loads(ours.read_text("utf-8")).get("left") != _get(con, "sync_left", None):
            with con:
                _set(con, "sync_id", uuid.uuid4().hex)
            ours = folder / _name_file(con)
    except (OSError, ValueError, AttributeError):
        pass  # there is none yet, or it was cut
    for path in sorted(folder.glob(f"{NAME}*.json")):
        if path == ours:
            continue
        try:
            message = json.loads(path.read_text("utf-8"))
            if message["from"] == _get(con, "sync_id", ""):
                continue  # a second copy of ours, made by the program that shares the folder
            changes += read_message(con, message)
        except SyncError as error:
            wrong.append(str(error))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            log.warning("%s cannot be read: %s", path, error)
            wrong.append(f"{path.name} no se puede leer. Se intentará la próxima vez.")
    part = ours.with_suffix(".part")
    message = write_message(con) | {"left": uuid.uuid4().hex}
    try:
        part.write_text(json.dumps(message, ensure_ascii=False), "utf-8")
        os.replace(part, ours)
        with con:
            _set(con, "sync_left", message["left"])
    except OSError as error:
        raise SyncError(f"No se puede escribir en {folder}: {error.strerror}.") from None
    return changes, wrong


def undo(con: sqlite3.Connection) -> int:
    """Put back what the last exchange changed here. The others will know when they meet again."""
    with con:
        _collect(con)
        row = con.execute("SELECT MAX(batch) FROM sync_undo").fetchone()
        if not row[0]:
            return 0
        rows = con.execute(
            "SELECT kind, key, value FROM sync_undo WHERE batch = ?", (row[0],)
        ).fetchall()
        con.execute("DELETE FROM sync_undo WHERE batch = ?", (row[0],))
        stamp = max(int(time.time() * 1000), _get(con, "sync_seen", 0) + 1)
        me = _get(con, "sync_id", "")
        for kind, key, value in rows:
            _store(con, Record(kind, key, json.loads(value), True, stamp, me))
        _set(con, "sync_seen", stamp)
        _show(con)
    return len(rows)


def questions(con: sqlite3.Connection) -> list[Ask]:
    """Return who is called as somebody else, for the user to say whether they are the same."""
    return [Ask(*row) for row in con.execute("SELECT uid, name, other FROM sync_asks ORDER BY uid")]


def answer(con: sqlite3.Connection, uid: str, same: bool, name: str = "") -> None:
    """Say that two people with the same name are one, or give another name to the second."""
    if not is_on(con):
        raise SyncError("Primero hay que encender la sincronización.")
    row = con.execute(
        "SELECT a.other, s.person_id FROM sync_asks a JOIN sync_people s ON s.uid = a.uid"
        " WHERE a.uid = ?", (uid,),
    ).fetchone()  # fmt: skip
    if not row:
        raise SyncError("Esa pregunta ya está contestada.")
    other, person = row
    if same:
        with con:
            _collect(con)
            _join(con, uid, other)
            _show(con)
        return
    name = " ".join(name.split())
    taken = [n for (n,) in con.execute("SELECT name FROM people WHERE id != ?", (person,))]
    if not name or not is_named(name) or fold(name) in map(fold, taken):
        raise SyncError("Hace falta otro nombre, que no tenga nadie.")
    with con:
        con.execute("DELETE FROM sync_asks WHERE uid = ?", (uid,))
        con.execute("UPDATE people SET name = ? WHERE id = ?", (name, person))


# What is in the settings


def _get(con: sqlite3.Connection, key: str, default):
    row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def _set(con: sqlite3.Connection, key: str, value) -> None:
    con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))


# From the tables of the program to the records


BEHIND = "sync_behind"  # in the settings: whether some older record was not shown yet
SHOWN = "sync_shown"  # the same: the kinds of MORE whose records have all been shown here


def _catch_up(con: sqlite3.Connection) -> None:
    """Write as records most of what was changed here, letting the others write now and then.

    To show the older ones that win reads all the faces, so it is done once, at the end. If it is
    cut before, that is remembered.
    """
    while con.execute("SELECT COUNT(*) FROM sync_dirty").fetchone()[0] > AT_ONCE:
        give_turn()
        with con:
            if _note_changes(con, AT_ONCE):
                _set(con, BEHIND, 1)
    if _get(con, BEHIND, 0):
        with con:
            root, here = _show_the_rest(con)
        _show_faces_in_parts(con, root, here)
        with con:
            _set(con, BEHIND, 0)


def _collect(con: sqlite3.Connection) -> None:
    """Write as records what was changed here, whoever did it."""
    me = _get(con, "sync_id", "")
    again = _note_changes(con)
    con.execute("DELETE FROM sync_joined")
    con.execute(
        "DELETE FROM sync_people WHERE person_id NOT IN (SELECT id FROM people) OR person_id IN"
        " (SELECT id FROM people WHERE name GLOB 'Grupo [0-9]*')"
    )
    if unseen := _find_unseen(con, me):
        _show_the_rest(con, unseen)
    _set(con, SHOWN, json.dumps(MORE))
    again |= _collect_more(con, me)
    if again:
        _show(con)


def _find_unseen(con: sqlite3.Connection, me: str) -> list[str]:
    """Return the kinds of MORE that others told and were never shown here.

    An older version keeps what it does not know, and the program may close in the middle of an
    exchange. What is missing here then was not taken out by the user, and nobody has to lose it.
    """
    if _get(con, SHOWN, ""):
        shown = read_setting(con, SHOWN, [])
        return [kind for kind in MORE if kind not in shown]
    # It was not noted before: nothing of that kind was ever told from here
    rows = con.execute(
        "SELECT kind FROM sync_records GROUP BY kind HAVING TOTAL(origin = ?) = 0", (me,)
    )
    return [kind for (kind,) in rows if kind in MORE and kind != "saver"]


def _note_changes(con: sqlite3.Connection, many: int = -1) -> bool:
    """Do it with some of them, or all. Return whether an older record has to be shown."""
    me = _get(con, "sync_id", "")
    rows = con.execute(
        "SELECT kind, id, manual, MAX(time, CASE WHEN time > 0 THEN seen + 1 ELSE 0 END)"
        " FROM sync_dirty ORDER BY kind DESC, id LIMIT ?", (many,),  # the people first
    ).fetchall()  # fmt: skip
    newest, again = _get(con, "sync_seen", 0), False
    went = _find_joined(con)
    for kind, item, manual, stamp in rows:
        newest = max(newest, stamp)
        key, value = _read_person(con, item) if kind == "person" else _read_face(con, item)
        if not key:
            continue
        old = _known(con, kind, key)
        if kind == "person" and value is None and item in went:
            uid, value = went[item]
            _join(con, key, uid, stamp)
            stays = _find_roots(con)(uid)
            _store(con, Record("person", stays, value, True, stamp, me))  # with its name
            again = True
        elif old and old.value == value and (old.manual or not manual):
            continue
        elif value is not None or manual and old:
            # The program may recognise again a face that somebody had already decided
            new = Record(kind, key, value, bool(manual), stamp, me)
            _store(con, new)
            again |= bool(old and old.rank > new.rank)
        else:
            again |= bool(old and old.value)
    con.executemany(
        "DELETE FROM sync_dirty WHERE kind = ? AND id = ?",
        [(kind, item) for kind, item, *_ in rows],
    )
    _set(con, "sync_seen", newest)
    return again


# The groups of people, the photos taken out of the television and what is not a trip


def _read_more(con: sqlite3.Connection) -> dict[tuple[str, str], object]:
    """Return them as they are here now."""
    uids = dict(con.execute("SELECT person_id, MIN(uid) FROM sync_people GROUP BY person_id"))
    found: dict[tuple[str, str], object] = {}
    families = read_setting(con, "families", [])
    if families:
        found["families", "all"] = [
            {
                "name": family["name"],
                "home": bool(family.get("home")),
                "people": sorted(uids[p] for p in family["people"] if p in uids),
                "away": sorted(uids[p] for p in family.get("away", []) if p in uids),
            }
            for family in families
        ]
    if wrong := read_setting(con, "not_trips", []):
        found["trips", "wrong"] = sorted(wrong)
    for kind, (setting, field) in ABOUT_TRIPS.items():
        some = read_setting(con, setting, {})
        found |= {(kind, key): {field: said} for key, said in some.items()}
    for one in read_setting(con, "televisions", []):
        if not one["id"]:  # it was never seen since they are remembered: only its address is known
            continue
        found["television", one["id"]] = {k: one.get(k, "") for k in ("ip", "name", "network")}
    for key, one in read_setting(con, "disk_names", {}).items():
        found["disk_name", key] = {"name": one["name"], "gone": one["gone"]}
    rows = con.execute(
        "SELECT p.hash, t.trip FROM trip_photos t JOIN photos p ON p.id = t.photo_id"
        " WHERE p.hash NOTNULL"
    )
    found |= {("trip_photo", digest.hex()): {"in": trip} for digest, trip in rows}
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'unwanted'").fetchone():
        rows = con.execute(
            "SELECT p.hash FROM unwanted u JOIN photos p ON p.id = u.photo_id WHERE p.hash NOTNULL"
        )
        found |= {("unwanted", digest.hex()): {"on": True} for (digest,) in rows}
    saver = read_setting(con, "saver", {})
    found |= {("saver", name): {"is": saver[name]} for name in CHOICES if name in saver}
    for name in CHOSEN:
        if name in saver:
            found["saver", name] = {"people": sorted(uids[p] for p in saver[name] if p in uids)}
    if "guests" in saver:
        found["saver", "visit"] = {
            "people": sorted(uids[p] for p in saver["guests"] if p in uids),
            "since": saver.get("since", 0),
            "until": saver.get("until", 0),
        }
    found |= {("saver", name): {"is": one} for name in TELEVISION if (one := _get(con, name, ""))}
    visit = saver.get("later", {}), read_setting(con, "before_visit", {})
    for name, kept in zip(VISIT, visit, strict=True):
        kept = {key: value for key, value in kept.items() if key in CHOICES}
        if kept or _record(con, "saver", name):  # nothing prepared here says nothing of the others
            found["saver", name] = {"is": kept}
    if _get(con, "tv_ip", None) == "":  # it was taken out, and not only never set up
        found["saver", "tv_ip"] = {"is": ""}
    disk = {name: _get(con, name, "") for name in TEXTS}
    found |= {("saver", name): {"is": str(one)} for name, one in disk.items() if one != ""}
    for name in DISK_PEOPLE:
        if _get(con, name, ""):
            some = read_setting(con, name, [])
            found["saver", name] = {"people": sorted(uids[p] for p in some if p in uids)}
    return found


def _as_here(con: sqlite3.Connection, record: Record) -> object:
    """Return a record as it would be read here, where somebody may be missing or joined."""
    people = record.kind == "saver" and "people" in (record.value or {})
    if not record.value or record.kind != "families" and not people:
        return record.value
    root = _find_roots(con)
    here = {
        root(uid): uid
        for (uid,) in con.execute("SELECT MIN(uid) FROM sync_people GROUP BY person_id")
    }

    def known(uids: list[str]) -> list[str]:
        return sorted({here[root(uid)] for uid in uids if root(uid) in here})

    if people:
        return record.value | {"people": known(record.value["people"])}
    return [family | {k: known(family[k]) for k in ("people", "away")} for family in record.value]


def _is_place(ip: object) -> bool:
    """Tell whether a television can be there: what another computer says is asked and obeyed."""
    return not ip or safe.is_in_house(str(ip))


def _collect_more(con: sqlite3.Connection, me: str) -> bool:
    """Write as records what changed in them. Return whether an older one has to be shown."""
    now = _read_more(con)
    known = {(r.kind, r.key): r for kind in MORE for r in _records(con, kind)}
    first = not _get(con, "sync_more", 0)  # what was there before is older than anything else
    stamp = 0 if first else max(int(time.time() * 1000), _get(con, "sync_seen", 0) + 1)
    there = {
        digest.hex() for (digest,) in con.execute("SELECT hash FROM photos WHERE hash NOTNULL")
    }
    changed = [
        key for key, value in now.items() if key not in known or _as_here(con, known[key]) != value
    ]
    changed += [
        key
        for key, record in known.items()
        if record.value and key not in now and key[0] != "saver"
        and (key[0] not in ("unwanted", "trip_photo") or key[1] in there) and _as_here(con, record)
    ]  # fmt: skip
    if first and known:  # those of the others are already here, and were not seen yet
        changed = [key for key in changed if key not in known]
    begins = not _get(con, "sync_saver", 0)
    if begins:  # what counts is how it is in the computer that has the television
        changed = [key for key in changed if key[0] != "saver"]
        prepared = bool(_get(con, "tv_ip", ""))
        for (kind, key), value in now.items():
            if kind == "saver":
                _store(con, Record(kind, key, value, prepared, 0, me))
        _set(con, "sync_saver", 1)
    for kind, key in changed:
        _store(con, Record(kind, key, now.get((kind, key)), True, stamp, me))
    _set(con, "sync_more", 1)
    if changed and not first:
        _set(con, "sync_seen", stamp)
    return begins


def _show_more(con: sqlite3.Connection, here: dict[str, int], kinds: Iterable[str]) -> None:
    """Leave them here as the records say."""
    now = _read_more(con)
    saver = {}
    for record in (r for kind in kinds for r in _records(con, kind)):
        value = _as_here(con, record)
        if value == now.get((record.kind, record.key)):
            continue
        if record.kind == "saver":
            if not value or record.key == "tv_ip" and not _is_place(value["is"]):
                continue
            if record.key in TELEVISION:
                _set(con, record.key, str(value["is"]))
                if record.key == "tv_ip" and value["is"]:
                    _set(con, "tv_new", 1)  # it has to let this computer in
            elif record.key in TEXTS:
                _set(con, record.key, str(value["is"]))
            elif record.key in DISK_PEOPLE:
                some = [here[uid] for uid in value["people"] if uid in here]
                _set(con, record.key, json.dumps(some))
            elif record.key == "visit":
                people = [here[uid] for uid in value["people"] if uid in here]
                saver |= {"guests": people, "since": value["since"], "until": value["until"]}
            elif record.key in CHOSEN:
                saver[record.key] = [here[uid] for uid in value["people"] if uid in here]
            elif record.key in CHOICES:
                saver[record.key] = value["is"]
            elif record.key in VISIT:
                kept = {key: one for key, one in value["is"].items() if key in CHOICES}
                if record.key == "later":
                    saver["later"] = kept
                else:
                    _set(con, record.key, json.dumps(kept))
        elif record.kind == "families":
            old = {f["name"]: f["people"] for f in now.get(("families", "all"), [])}
            private = find_private(con)[1]  # the others do not know them
            ours = {name: [u for u in some if u in private] for name, some in old.items()}
            families = [
                family | {
                    "people": [here[u] for u in dict.fromkeys(
                        [*family["people"], *ours.get(family["name"], [])]
                    ) if u in here],
                    "away": [here[u] for u in family["away"] if u in here],
                }
                for family in value or []
            ]  # fmt: skip
            _set(con, "families", json.dumps([f for f in families if f["people"]]))
        elif record.kind in ABOUT_TRIPS:
            setting, field = ABOUT_TRIPS[record.kind]
            some = read_setting(con, setting, {})
            some.pop(record.key, None)
            if value:
                some[record.key] = value[field]
            _set(con, setting, json.dumps(some))
        elif record.kind == "television":
            if value and not _is_place(value.get("ip")):
                continue
            known = [t for t in read_setting(con, "televisions", []) if t["id"] != record.key]
            if value:
                known.append({"id": record.key} | {k: str(v)[:40] for k, v in value.items()})
            _set(con, "televisions", json.dumps(known))
        elif record.kind == "disk_name":
            if value:
                called = read_setting(con, "disk_names", {})
                called[record.key] = {"name": str(value["name"])[:40], "gone": value["gone"]}
                _set(con, "disk_names", json.dumps(called))
        elif record.kind == "trip_photo":
            where = "photo_id = (SELECT id FROM photos WHERE hash = ?)"
            digest = bytes.fromhex(record.key)
            con.execute(f"DELETE FROM trip_photos WHERE {where}", (digest,))
            if value:
                con.execute(
                    "INSERT INTO trip_photos SELECT id, ? FROM photos WHERE hash = ?",
                    (str(value["in"]), digest),
                )
        elif record.kind == "trips":
            _set(con, "not_trips", json.dumps(value or []))
        elif con.execute("SELECT 1 FROM sqlite_master WHERE name = 'unwanted'").fetchone():
            photo = con.execute(
                "SELECT id FROM photos WHERE hash = ?", (bytes.fromhex(record.key),)
            ).fetchone()
            if photo and value:
                con.execute("INSERT OR IGNORE INTO unwanted VALUES (?)", photo)
            elif photo:
                con.execute("DELETE FROM unwanted WHERE photo_id = ?", photo)
    if saver:  # the open program takes it from there: see Saver._follow
        _set(con, "saver", json.dumps(read_setting(con, "saver", {}) | saver))


def _find_joined(con: sqlite3.Connection) -> dict[int, tuple[str, dict]]:
    """Return who each person that was joined to another is now."""
    into = dict(con.execute("SELECT person, into_ FROM sync_joined"))
    found = {}
    for person in into:
        last = person
        while last in into:  # and that one, to another
            last = into[last]
        uid, value = _read_person(con, last)
        if uid and value:
            found[person] = uid, value
    return found


def _read_person(con: sqlite3.Connection, person: int) -> tuple[str, dict | None]:
    row = con.execute("SELECT name, born, hidden FROM people WHERE id = ?", (person,)).fetchone()
    known = con.execute(
        "SELECT MIN(uid) FROM sync_people WHERE person_id = ?", (person,)
    ).fetchone()[0]
    if not row or not is_named(row[0]):  # the groups are only of each computer
        return known or "", None
    name = row[0]
    asked = con.execute("SELECT name FROM sync_asks WHERE uid = ?", (known,)).fetchone()
    if asked and name.startswith(f"{asked[0]} ("):
        name = asked[0]  # the number is only of here, until the user answers
    if not known:
        known = uuid.uuid4().hex
        con.execute("INSERT INTO sync_people VALUES (?, ?)", (known, person))
    return known, {"name": name, "born": row[1], "hidden": row[2]}


def _read_face(con: sqlite3.Connection, face: int) -> tuple[str, dict | None]:
    row = con.execute(
        "SELECT p.hash, f.x, f.y, f.w, f.h, f.second, s.uid"
        " FROM faces f JOIN photos p ON p.id = f.photo_id"
        " LEFT JOIN people n ON n.id = f.person_id AND n.name NOT GLOB 'Grupo [0-9]*'"
        " LEFT JOIN sync_people s ON s.person_id = n.id"
        " WHERE f.id = ? AND p.hash NOTNULL AND f.w > 0 ORDER BY s.uid",
        (face,),
    ).fetchone()
    if not row:
        return "", None
    digest, *box, uid = row
    return _key(digest, box), {"person": uid} if uid else None


def _record(con: sqlite3.Connection, kind: str, key: str) -> Record | None:
    row = con.execute(
        "SELECT value, manual, stamp, origin FROM sync_records WHERE kind = ? AND key = ?",
        (kind, key),
    ).fetchone()
    return Record(kind, key, json.loads(row[0]), bool(row[1]), *row[2:]) if row else None


def _known(con: sqlite3.Connection, kind: str, key: str) -> Record | None:
    """Return the record that counts: of somebody that was two, or of a face with two boxes."""
    if kind == "person":
        root = _find_roots(con)
        same = [r for r in _records(con, kind) if root(r.key) == root(key)]
        return max(same, key=lambda record: record.rank, default=None)
    if kind != "face":
        return _record(con, kind, key)
    digest = key.partition(":")[0]
    twins = con.execute(
        "SELECT key FROM sync_records WHERE kind = 'face' AND key >= ? AND key < ?",
        (f"{digest}:", f"{digest};"),
    ).fetchall()
    same = [_record(con, kind, k) for (k,) in twins if _overlap(_box(k), _box(key)) >= OVERLAP]
    return max(same, key=lambda record: record.rank, default=None)


def _find_roots(con: sqlite3.Connection) -> Callable[[str], str]:
    """Return a function that tells which one stays of those that are the same person."""
    into = {r.key: r.value["into"] for r in _records(con, "same") if r.value}

    def find(uid: str) -> str:
        while into.get(uid, uid) < uid:  # always to a smaller one, so that it ends
            uid = into[uid]
        return uid

    return find


def _place(box: Iterable) -> list[int]:
    """Return where a face is, and in a video also when: two people may be in the same place."""
    return [round(part) for part in box if part is not None]


def _key(digest: bytes, box: Iterable) -> str:
    """Return how a face is called in all the computers."""
    return f"{digest.hex()}:{','.join(map(str, _place(box)))}"


def _box(key: str) -> list[int]:
    return [int(part) for part in key.partition(":")[2].split(",")]


def _records(con: sqlite3.Connection, kind: str) -> list[Record]:
    rows = con.execute(
        "SELECT kind, key, value, manual, stamp, origin FROM sync_records WHERE kind = ?", (kind,)
    )
    if kind != "face":
        return [Record(k, key, json.loads(v), bool(m), *more) for k, key, v, m, *more in rows]
    read = lru_cache(None)(json.loads)  # they are many, and only say one of a few people
    return [Record(k, key, read(v), bool(m), *more) for k, key, v, m, *more in rows]


def _store(con: sqlite3.Connection, record: Record, batch: int = 0) -> bool:
    """Keep a record if it wins over the one there was. Return whether it did."""
    old = _record(con, record.kind, record.key)
    if old and old.rank >= record.rank:
        return False
    before = _known(con, record.kind, record.key) if batch else None
    if batch and (not before or before.rank < record.rank):
        value = json.dumps(before.value if before else None)
        con.execute(
            "INSERT INTO sync_undo VALUES (?, ?, ?, ?)", (batch, record.kind, record.key, value)
        )
    con.execute(
        "INSERT OR REPLACE INTO sync_records VALUES (?, ?, ?, ?, ?, ?)",
        (record.kind, record.key, json.dumps(record.value), record.manual, record.stamp,
         record.origin),
    )  # fmt: skip
    return True


def _join(con: sqlite3.Connection, one: str, other: str, stamp: int = 0) -> None:
    """Note that two people are one. In every computer the same one of them stays."""
    root = _find_roots(con)
    one, other = root(one), root(other)
    if one != other:
        keep, lose = sorted((one, other))
        stamp = stamp or max(int(time.time() * 1000), _get(con, "sync_seen", 0) + 1)
        me = _get(con, "sync_id", "")
        _store(con, Record("same", lose, {"into": keep}, True, stamp, me))
        _set(con, "sync_seen", max(stamp, _get(con, "sync_seen", 0)))


# From the records to the tables of the program


def _show(con: sqlite3.Connection) -> None:
    """Write the people and the faces as the records say."""
    root, here = _show_the_rest(con)
    con.execute("INSERT INTO sync_quiet VALUES (1)")
    _put_right(con, _find_wrong(con, root, here))
    con.execute("DELETE FROM sync_quiet")


def _show_the_rest(
    con: sqlite3.Connection, kinds: Iterable[str] = MORE
) -> tuple[dict[str, str], dict[str, int]]:
    """Write all but the faces. Return which person stays of each one, and who they are here."""
    con.execute("INSERT INTO sync_quiet VALUES (1)")
    root, alive = _list_people(con)
    while _join_alike(con, alive):
        root, alive = _list_people(con)
    here = _show_people(con, root, alive)
    _show_more(con, here, kinds)
    con.execute("DELETE FROM sync_quiet")
    return root, here


def _show_faces_in_parts(
    con: sqlite3.Connection, root: dict[str, str], here: dict[str, int]
) -> None:
    """Write the faces, which are many. To see which ones change, nobody has to wait."""
    for some in batched(_find_wrong(con, root, here), AT_ONCE, strict=False):
        give_turn()
        with con:
            con.execute("INSERT INTO sync_quiet VALUES (1)")
            _put_right(con, some)
            con.execute("DELETE FROM sync_quiet")


def _list_people(con: sqlite3.Connection) -> tuple[dict[str, str], dict[str, dict]]:
    """Return which one stays of those that are the same, and what is known of each of them."""
    find = _find_roots(con)
    root: dict[str, str] = {}
    best: dict[str, Record] = {}
    for record in _records(con, "person"):
        uid = root[record.key] = find(record.key)
        if uid not in best or record.rank > best[uid].rank:
            best[uid] = record
    return root, {uid: record.value for uid, record in best.items() if record.value}


def _join_alike(con: sqlite3.Connection, alive: dict[str, dict]) -> bool:
    """Make one of those with the same name and the same face. Leave the others as questions."""
    con.execute("DELETE FROM sync_asks")
    first: dict[str, str] = {}
    joined = False
    for uid in sorted(alive):
        name = alive[uid]["name"]
        other = first.setdefault(fold(name), uid)
        if other == uid:
            continue
        parted = _record(con, "same", max(uid, other))  # somebody undid it: now it is asked
        if not parted and _look_alike(con, uid, other):
            _join(con, uid, other)
            joined = True
        else:
            con.execute("INSERT INTO sync_asks VALUES (?, ?, ?)", (uid, other, name))
    return joined


def _show_people(
    con: sqlite3.Connection, root: dict[str, str], alive: dict[str, dict]
) -> dict[str, int]:
    """Leave one person here for each one of the records. Return which one."""
    here: dict[str, int] = {}
    known = con.execute("SELECT uid, person_id FROM sync_people ORDER BY uid").fetchall()
    for uid, person in known:
        stays = root.get(uid, uid)
        if stays in here and here[stays] != person:
            con.execute("UPDATE faces SET person_id = ? WHERE person_id = ?", (here[stays], person))
            con.execute(
                "UPDATE examples SET person_id = ? WHERE person_id = ?", (here[stays], person)
            )
            replace(con, person, here[stays])
        elif stays in alive:
            here[stays] = person
    for person in {person for _, person in known} - set(here.values()):
        replace(con, person, None)
        con.execute("DELETE FROM people WHERE id = ?", (person,))
    now = {p: row for p, *row in con.execute("SELECT id, name, born, hidden FROM people")}
    asked = {uid for (uid,) in con.execute("SELECT uid FROM sync_asks")}
    names: dict[str, str] = {}
    for uid in sorted(alive, key=lambda uid: (uid in asked, uid)):
        name, number = alive[uid]["name"], 1
        while fold(name) in names:
            number += 1
            name = f"{alive[uid]['name']} ({number})"
        names[fold(name)] = uid
        row = [name, alive[uid]["born"], alive[uid]["hidden"]]
        alive[uid] = {"row": row}
    changed = [uid for uid in alive if now.get(here.get(uid)) != alive[uid]["row"]]
    for uid in changed:  # two may be exchanging their names
        if uid in here:
            con.execute("UPDATE people SET name = ? WHERE id = ?", (f"sync {uid}", here[uid]))
        else:
            here[uid] = con.execute(
                "INSERT INTO people(name) VALUES (?)", (f"sync {uid}",)
            ).lastrowid
    for uid in changed:
        con.execute(
            "UPDATE people SET name = ?, born = ?, hidden = ? WHERE id = ?",
            (*alive[uid]["row"], here[uid]),
        )
    con.execute("DELETE FROM sync_people")
    con.executemany("INSERT INTO sync_people VALUES (?, ?)", here.items())
    return here


def known_faces(con: sqlite3.Connection) -> dict[str, list[list[int]]]:
    """Return where the faces of somebody are in each photo, by its hash. Not in the videos."""
    found: dict[str, list[list[int]]] = {}
    rows = con.execute("SELECT key FROM sync_records WHERE kind = 'face' AND value != 'null'")
    for (key,) in rows:
        box = _box(key)
        if len(box) == 4:
            found.setdefault(key.partition(":")[0], []).append(box)
    return found


def name_faces(con: sqlite3.Connection) -> None:
    """Give each face to whom it is said to be, with nobody to ask."""
    _catch_up(con)
    with con:
        _collect(con)
        root, here = _show_the_rest(con)
    _show_faces_in_parts(con, root, here)


def _find_wrong(con: sqlite3.Connection, root: dict[str, str], here: dict[str, int]) -> list[tuple]:
    """Return the faces that are not of whom their records say, and what changes in each one.

    Those of photos that are not here wait.
    """
    # Almost always a face is in the very same place, so its record has the same key. There may be
    # 100,000: those of each photo are only put together if some is not
    rows = con.execute(
        "SELECT p.hash, f.id, f.person_id, f.source, f.x, f.y, f.w, f.h, f.second,"
        " COALESCE(f.quality, ?) < ?"
        " FROM faces f"
        " JOIN photos p ON p.id = f.photo_id WHERE p.hash NOTNULL AND f.w > 0",
        (CLEAR, CLEAR),
    ).fetchall()
    same: dict[str, tuple] = {}
    for digest, *face in rows:
        same.setdefault(_key(digest, face[3:-1]), tuple(face))
    there: dict[str, list[tuple[list[int], tuple]]] = {}

    def find_near(key: str) -> tuple | None:
        """Return the face that is almost in that place, as another version may have found it."""
        if not there:
            for face_key, face in same.items():
                there.setdefault(face_key.partition(":")[0], []).append((_box(face_key), face))
        box, near = _box(key), there.get(key.partition(":")[0], ())
        place, face = max(near, key=lambda one: _overlap(one[0], box), default=((), None))
        return face if face and _overlap(place, box) >= OVERLAP else None

    best: dict[tuple, Record] = {}
    for record in _records(con, "face"):
        uid = record.value["person"] if record.value else None
        if not record.manual and root.get(uid, uid) not in here:
            continue  # a guess of somebody who is not there any more
        if found := same.get(record.key) or find_near(record.key):
            if found[-1] and not record.manual:
                continue  # too blurred to say whose it is, although an older version did
            best[found] = max(best.get(found, record), record, key=lambda record: record.rank)
    named = set(here.values())
    wrong = []
    for (face, person, source, *_), record in best.items():
        uid = record.value["person"] if record.value else None
        wanted = here.get(root.get(uid, uid))
        new = None if wanted is None else "manual" if record.manual else "auto"
        if wanted is None and person not in named:
            continue  # taken out of somebody, and since then in a group of only this computer
        if wanted == person and (new == "manual") == (source == "manual"):
            continue
        reject = record.manual and person is not None and wanted != person
        wrong.append((face, person, source, wanted, new, reject))
    return wrong


def _put_right(con: sqlite3.Connection, faces: Iterable[tuple]) -> None:
    """Give each face to whom it is, unless somebody has changed it since it was looked at."""
    for face, person, source, wanted, new, reject in faces:
        now = con.execute("SELECT person_id, source FROM faces WHERE id = ?", (face,)).fetchone()
        if now != (person, source):
            continue
        if reject:
            con.execute(
                "INSERT OR IGNORE INTO rejections SELECT ?, id FROM people WHERE id = ?",
                (face, person),
            )
        con.execute("DELETE FROM rejections WHERE face_id = ? AND person_id IS ?", (face, wanted))
        con.execute("UPDATE faces SET person_id = ?, source = ? WHERE id = ?", (wanted, new, face))


def _overlap(one: Iterable[int], other: Iterable[int]) -> float:
    (x, y, w, h, *moment), (a, b, c, d, *other_moment) = one, other
    if moment != other_moment:
        return 0.0
    both = max(0, min(x + w, a + c) - max(x, a)) * max(0, min(y + h, b + d) - max(y, b))
    return both / max(1, w * h + c * d - both)


# Whether two people with the same name are the same


def _describe(con: sqlite3.Connection, people: Iterable[str], private: set[str]) -> dict[str, str]:
    """Return the average face of some people, to compare them in another computer."""
    found = {}
    for uid in people:
        look = _average(con, uid, private)
        if look is not None:
            found[uid] = b64encode(to_blob(look)).decode()
    return found


def _average(con: sqlite3.Connection, uid: str, private: Iterable[str] = ()) -> np.ndarray | None:
    """Return the average face of somebody, as it is here or as another computer told."""
    rows = con.execute(
        "SELECT f.embedding FROM faces f JOIN sync_people s ON s.person_id = f.person_id"
        " LEFT JOIN photos p ON p.id = f.photo_id WHERE s.uid = ? AND f.embedding NOTNULL"
        " AND COALESCE(LOWER(HEX(p.hash)), '') NOT IN (SELECT value FROM json_each(?))"
        " ORDER BY f.source = 'manual' DESC, f.quality DESC LIMIT 200",
        (uid, json.dumps(list(private))),
    ).fetchall()
    if rows:
        total = from_blobs([row[0] for row in rows]).mean(axis=0)
        return total / max(1e-6, float(np.linalg.norm(total)))
    row = con.execute("SELECT look FROM sync_looks WHERE uid = ?", (uid,)).fetchone()
    return from_blobs([b64decode(row[0])])[0] if row else None


def _look_alike(con: sqlite3.Connection, one: str, other: str) -> bool:
    ours, theirs = _average(con, one), _average(con, other)
    if ours is None or theirs is None:
        return True  # with no faces to compare, the name is all there is
    return float(ours @ theirs) >= ALIKE


# The faces that teach the other computers who somebody is


def find_settled(con: sqlite3.Connection) -> tuple[set[int], set[int]]:
    """Return the faces that another computer named, and the photos that are only in others."""
    if not is_on(con):
        return set(), set()  # nobody says whose they are, so it has to be seen here
    away = {
        photo
        for (photo,) in con.execute(
            "SELECT photo_id FROM files WHERE photo_id NOTNULL GROUP BY photo_id"
            " HAVING MIN(state = ?)", (HOUSE,),
        )
    }  # fmt: skip
    named = con.execute(
        """SELECT f.id, f.photo_id FROM faces f JOIN photos p ON p.id = f.photo_id
           CROSS JOIN sync_records r ON r.kind = 'face' AND r.key = LOWER(HEX(p.hash))
                || ':' || f.x || ',' || f.y || ',' || f.w || ',' || f.h
           WHERE p.hash NOTNULL AND p.duration IS NULL AND f.person_id NOTNULL
             AND r.value != 'null' AND r.origin != ?""",
        (_get(con, "sync_id", ""),),
    )
    return {face for face, photo in named if photo in away}, away


def read_heard(con: sqlite3.Connection) -> list[tuple[int, bytes, int]]:
    """Return some faces that another computer recognised: person, embedding and year.

    Those that somebody vouches for may all be of when a person was a child. Each person is only
    learnt from the computer that has recognised them most, so that two of them never go on
    convincing each other of a mistake. Of each year, only the faces most like the rest are used.
    """
    if not is_on(con):
        return []
    root = _find_roots(con)
    here = {root(uid): person for uid, person in con.execute("SELECT * FROM sync_people")}
    known = {person for (person,) in con.execute("SELECT id FROM people")}
    told: dict[tuple[int, str], int] = {}
    for uid, origin, many in con.execute(
        "SELECT json_extract(value, '$.person'), origin, COUNT(*) FROM sync_records"
        " WHERE kind = 'face' AND NOT manual AND value != 'null' GROUP BY 1, 2"
    ):
        if (person := here.get(root(uid))) in known:
            told[person, origin] = told.get((person, origin), 0) + many
    leads: dict[int, tuple[int, str]] = {}
    for (person, origin), many in told.items():
        leads[person] = max(leads.get(person, (0, "")), (many, origin))
    me = _get(con, "sync_id", "")
    rejected = set(con.execute("SELECT face_id, person_id FROM rejections"))
    years: dict[tuple[int, int], list[bytes]] = {}
    for face, uid, origin, year, look in con.execute(
        """SELECT f.id, json_extract(r.value, '$.person'), r.origin, COALESCE(p.year, 0),
                  f.embedding
           FROM faces f JOIN photos p ON p.id = f.photo_id CROSS JOIN sync_records r
             ON r.kind = 'face' AND r.key = LOWER(HEX(p.hash)) || ':' || f.x || ',' || f.y
                || ',' || f.w || ',' || f.h
           WHERE p.hash NOTNULL AND p.duration IS NULL AND f.embedding NOTNULL
             AND f.source IS NOT 'manual' AND COALESCE(f.quality, 0) >= ?
             AND NOT r.manual AND r.value != 'null' AND r.origin != ?""",
        (CLEAR, me),
    ):
        person = here.get(root(uid))
        if person in leads and leads[person][1] == origin and (face, person) not in rejected:
            years.setdefault((person, year), []).append(look)
    found = []
    for (person, year), looks in years.items():
        if len(looks) >= HEARD_LEAST:
            faces = from_blobs(looks)
            typical = np.argsort(-(faces @ faces.mean(axis=0)), kind="stable")[:HEARD]
            found += [(person, looks[i], year) for i in typical]
    return found


def _tell_examples(
    con: sqlite3.Connection, people: Iterable[str], private: set[str]
) -> dict[str, list]:
    """Return the best faces of each person and year, from different days if there are.

    Only those of here that somebody vouches for. With what the program recognises, two computers
    could go on convincing each other of a mistake that was already put right.
    """
    rows = con.execute(
        """SELECT uid, year, hash, embedding FROM (
               SELECT *, ROW_NUMBER() OVER (
                   PARTITION BY uid, year ORDER BY again, quality DESC, id) AS place
               FROM (SELECT s.uid, COALESCE(p.year, 0) AS year,
                         COALESCE(LOWER(HEX(p.hash)), '') AS hash, f.embedding, f.quality, f.id,
                         ROW_NUMBER() OVER (
                             PARTITION BY s.uid, p.year, COALESCE(p.taken, p.id)
                             ORDER BY f.quality DESC, f.id) AS again
                     FROM sync_people s JOIN faces f ON f.person_id = s.person_id
                     LEFT JOIN photos p ON p.id = f.photo_id
                     WHERE f.embedding NOTNULL AND f.source != 'auto'
                       AND COALESCE(f.quality, ?4) >= ?4
                       AND s.uid IN (SELECT value FROM json_each(?1)))
               WHERE hash NOT IN (SELECT value FROM json_each(?2)))
           WHERE place <= ?3""",
        (json.dumps(list(people)), json.dumps(list(private)), SHARED, CLEAR),
    )
    told: dict[str, list] = {}
    for uid, year, digest, look in rows:
        told.setdefault(uid, []).append([year, digest, b64encode(look).decode()])
    return told


def _keep_examples(con: sqlite3.Connection, origin: str, told: dict[str, list]) -> bool:
    """Keep the faces told by a computer, instead of those it had told before.

    Return whether there is somebody to recognise better: a person and a year not known before.
    """
    before = set(
        con.execute(
            "SELECT person_id, year FROM examples UNION"
            " SELECT f.person_id, COALESCE(p.year, 0) FROM faces f"
            " LEFT JOIN photos p ON p.id = f.photo_id WHERE f.source != 'auto'"
        )
    )
    root = _find_roots(con)
    here = {root(uid): person for uid, person in con.execute("SELECT * FROM sync_people")}
    con.execute("DELETE FROM examples WHERE origin = ?", (origin,))
    con.executemany(
        "INSERT INTO examples VALUES (?, ?, ?, ?, ?)",
        [
            (origin, here[root(uid)], year, bytes.fromhex(digest), b64decode(look))
            for uid, faces in told.items() if root(uid) in here
            for year, digest, look in faces
        ],
    )  # fmt: skip
    return bool(set(con.execute("SELECT person_id, year FROM examples")) - before)
