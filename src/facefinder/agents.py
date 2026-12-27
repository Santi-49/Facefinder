"""Commands for the AI agents of the user: search, name, copy and arrange trips, in JSON.

What changes something only says what it would do, unless it is told to apply it. The photos of
the user are never touched: they are copied out to a folder that is not among them.
"""

import argparse
import json
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from . import config, db, people
from .folders import is_theirs
from .gallery import copy_photos, place_copy
from .labels import Labels, set_labels
from .media import Media
from .search import TextSearch
from .trips import Trip, Trips, find_again, make_trip, put_photos, rename, set_wrong

CHANGES = "agent_changes"  # in the settings, what can be undone
KEPT = 50
TRIPS = ("trip_names", "trip_labels", "not_trips", "trips_made")  # what is said about the trips
MOST = 100  # photos in an answer, unless more are asked for


class AgentError(Exception):
    """Something that the agent asked for and cannot be done."""


def add_commands(parser: argparse.ArgumentParser) -> None:
    """Describe what an agent can ask for."""
    commands = parser.add_subparsers(dest="ask", required=True)
    commands.add_parser("people", help="the people, and the groups of faces without a name")
    commands.add_parser("trips", help="the trips and the days out")

    search = commands.add_parser("search", help="find photos")
    export = commands.add_parser("export", help="copy photos to a new folder")
    for command in (search, export):
        command.add_argument("--person", type=int, action="append", default=[], metavar="ID")
        command.add_argument("--any", action="store_true", help="any of them, not all together")
        command.add_argument("--text", help="what is seen, a place or a name: 'nieve', 'Burgos'")
        command.add_argument("--trip", metavar="KEY", help="as 'trips' gives it")
        command.add_argument("--from", dest="year_from", type=int, metavar="YEAR")
        command.add_argument("--to", dest="year_to", type=int, metavar="YEAR")
    search.add_argument("--limit", type=int, default=MOST)
    export.add_argument("folder", type=Path)

    name = commands.add_parser("name", help="name a group, or join it to somebody with that name")
    name.add_argument("id", type=int)
    name.add_argument("name")
    undo = commands.add_parser("undo", help="undo the last change made by an agent")

    join = commands.add_parser("trip-join", help="put all the photos of some trips in the first")
    join.add_argument("key")
    join.add_argument("others", nargs="+", metavar="key")
    put = commands.add_parser("trip-put", help="put photos in another trip, a new one or none")
    put.add_argument("--photo", type=int, action="append", default=[], metavar="ID")
    put.add_argument("--trip", metavar="KEY", help="the photos of this one, all or of some days")
    put.add_argument("--from-day", metavar="YYYY-MM-DD", default="")
    put.add_argument("--to-day", metavar="YYYY-MM-DD", default="")
    where = put.add_mutually_exclusive_group(required=True)
    where.add_argument("--into", metavar="KEY")
    where.add_argument("--new", metavar="NAME")
    where.add_argument("--none", action="store_true", help="in no trip")
    call = commands.add_parser("trip-name", help="change the name of a trip")
    call.add_argument("key")
    call.add_argument("name")
    tag = commands.add_parser("trip-labels", help="change the labels of a trip, for these ones")
    tag.add_argument("key")
    tag.add_argument("labels", nargs="*")
    remove = commands.add_parser("trip-remove", help="say that it is not a trip")
    remove.add_argument("key")
    for command in (export, name, undo, join, put, call, tag, remove):
        command.add_argument("--apply", action="store_true", help="do it, not only say it")


def answer(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    """Return the answer to a command."""
    asks: dict[str, Callable[[argparse.Namespace, sqlite3.Connection], dict]] = {
        "people": _people,
        "trips": _trips,
        "search": _search,
        "export": _export,
        "name": _name,
        "undo": _undo,
        "trip-join": _join_trips,
        "trip-put": _put_in_trip,
        "trip-name": _name_trip,
        "trip-labels": _label_trip,
        "trip-remove": _remove_trip,
    }
    try:
        return asks[args.ask](args, con)
    except (AgentError, OSError) as error:
        return {"error": str(error)}


def _people(_: argparse.Namespace, con: sqlite3.Connection) -> dict:
    media = Media(config.DB_PATH, config.CACHE_DIR / db.library(con))
    found: dict[str, list[dict]] = {"people": [], "groups": []}
    for person in db.list_people(con):
        named = people.is_named(person.name)
        faces = [media.path("face", face) for face in db.portraits(con, person.id, 6)]
        found["people" if named else "groups"].append(
            {
                "id": person.id,
                "name": person.name,
                "photos": person.photos,
                "faces": [str(face) for face in faces if face.exists()],
            }
        )
    return found


def _trips(_: argparse.Namespace, con: sqlite3.Connection) -> dict:
    trips = Trips().list(con)
    labels = Labels().of(con, trips)
    return {"trips": [_describe(trip) | {"labels": labels[trip.key]} for trip in trips]}


def _describe(trip: Trip) -> dict:
    return {
        "key": trip.key,
        "title": trip.title,
        "place": trip.place,
        "first": trip.first,
        "last": trip.last,
        "photos": len(trip.photos),
    }


def _pick(trips: list[Trip], key: str) -> Trip:
    trip = find_again(key, trips)
    if not trip:
        raise AgentError(f"There is no trip {key!r}. See 'trips'.")
    return trip


def _change_trips(
    args: argparse.Namespace, con: sqlite3.Connection, plan: dict, change: Callable[[], object]
) -> dict:
    """Do something with the trips, if it is to be applied, and keep how to undo it."""
    if args.apply:
        before = _about_trips(con)
        change()
        after = _about_trips(con)
        names = [name for name in after if before.get(name) != after[name]]
        names += [name for name in before if name not in after]
        kept = {name: [before.get(name), after.get(name)] for name in names}
        _keep(con, [*_changes(con), {"trips": kept}])
    return plan | {"applied": args.apply}


def _about_trips(con: sqlite3.Connection) -> dict[str, str]:
    """Return all that was said about the trips: the settings, and by its id where a photo is."""
    marks = ", ".join("?" * len(TRIPS))
    found = dict(con.execute(f"SELECT key, value FROM settings WHERE key IN ({marks})", TRIPS))
    rows = con.execute("SELECT photo_id, trip FROM trip_photos")
    return found | {str(photo): trip for photo, trip in rows}


def _undo_trips(con: sqlite3.Connection, kept: dict[str, list], apply: bool) -> dict:
    now = _about_trips(con)
    if any(now.get(name) != after for name, (_, after) in kept.items()):
        raise AgentError("The trips have changed since then. The user can correct them.")
    if apply:
        with con:
            for name, (before, _) in kept.items():
                table, column = (
                    ("settings", "key") if name in TRIPS else ("trip_photos", "photo_id")
                )
                con.execute(f"DELETE FROM {table} WHERE {column} = ?", (name,))
                if before is not None:
                    con.execute(f"INSERT INTO {table} VALUES (?, ?)", (name, before))
        _keep(con, _changes(con)[:-1])
    photos = sum(name not in TRIPS for name in kept)
    return {"back_to": "the trips as they were", "photos": photos, "applied": apply}


def _join_trips(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    trips = Trips().list(con)
    trip = _pick(trips, args.key)
    others = [other for key in args.others if (other := _pick(trips, key)) != trip]
    if not others:
        raise AgentError("They are the same trip.")
    photos = [photo for other in others for photo in other.photos]
    plan = {"into": _describe(trip), "joins": [_describe(other) for other in others]}
    return _change_trips(args, con, plan, lambda: put_photos(con, photos, trip.key))


def _put_in_trip(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    trips = Trips().list(con)
    days = args.from_day or args.to_day
    if bool(args.photo) == bool(args.trip) or days and not args.trip:
        raise AgentError("Say which photos, with --photo, or with --trip and maybe some days.")
    known = {photo.id: photo for photo in db.all_photos(con)}
    if strange := set(args.photo) - known.keys():
        raise AgentError(f"There is no photo {min(strange)}. See 'search'.")
    photos = args.photo or _pick(trips, args.trip).photos
    if days:
        first, last = args.from_day or "0", args.to_day or "9"
        photos = [i for i in photos if i in known and first <= (known[i].taken or "")[:10] <= last]
    into = _pick(trips, args.into) if args.into else None
    photos = [photo for photo in photos if not into or photo not in into.photos]
    name = " ".join((args.new or "").split())
    if not photos or args.new is not None and not name:
        raise AgentError("There are no photos like that to move." if name or not args.new
                         else "A trip needs a name.")  # fmt: skip
    leave = [
        {"key": trip.key, "title": trip.title, "photos": many, "of": len(trip.photos)}
        for trip in trips
        if (many := len(set(photos) & set(trip.photos)))
    ]
    plan = {"photos": len(photos), "leave": leave}
    plan["into"] = _describe(into) if into else {"new": name} if name else None

    def change() -> None:
        key = into.key if into else make_trip(con, name) if name else ""
        put_photos(con, photos, key)
        if name:
            plan["into"] = {"new": name, "key": key}

    return _change_trips(args, con, plan, change)


def _name_trip(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    trips = Trips().list(con)
    trip, name = _pick(trips, args.key), " ".join(args.name.split())
    if not name:
        raise AgentError("A trip needs a name.")
    plan = {"trip": _describe(trip), "after": name}
    return _change_trips(args, con, plan, lambda: rename(con, trip, name, trips))


def _label_trip(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    trips = Trips().list(con)
    trip = _pick(trips, args.key)
    labels = list(dict.fromkeys(one for text in args.labels if (one := " ".join(text.split()))))
    plan = {"trip": _describe(trip), "before": Labels().of(con, trips)[trip.key], "after": labels}
    return _change_trips(args, con, plan, lambda: set_labels(con, trip, labels, trips))


def _remove_trip(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    trip = _pick(Trips().list(con), args.key)
    plan = {"trip": _describe(trip)}
    return _change_trips(args, con, plan, lambda: set_wrong(con, trip.key))


def _find(args: argparse.Namespace, con: sqlite3.Connection) -> list[db.Photo]:
    known = {person.id for person in db.list_people(con)}
    if strange := set(args.person) - known:
        raise AgentError(f"Nobody has the id {min(strange)}. See 'people'.")
    photos = db.find_photos(con, args.person, args.any) if args.person else db.all_photos(con)
    if args.trip:
        chosen = Trips().photos(con, [args.trip])
        if not chosen:
            raise AgentError(f"There is no trip {args.trip!r}. See 'trips'.")
        photos = [photo for photo in photos if photo.id in chosen]
    if args.year_from:
        photos = [photo for photo in photos if (photo.year or 0) >= args.year_from]
    if args.year_to:
        photos = [photo for photo in photos if photo.year and photo.year <= args.year_to]
    if args.text:
        groups = TextSearch(config.MODELS_DIR).find(con, args.text, photos)
        photos = [photo for group in groups for photo in group.photos]
    return photos


def _search(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    photos = _find(args, con)
    return {
        "total": len(photos),
        "photos": [
            {
                "id": photo.id,
                # Without a file it is only in another computer of the house
                "file": None if photo.is_away else str(photo.file),
                "date": photo.taken or photo.year,
                "place": photo.place,
                "seconds": photo.duration,
            }
            for photo in photos[: max(0, args.limit)]
        ],
    }


def _export(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    folder = args.folder.expanduser().resolve()
    if folder.exists() and not folder.is_dir():
        raise AgentError(f"{folder} is a file.")
    if is_theirs(con, folder):
        raise AgentError(f"{folder} has the photos of the user, and nothing is written there.")
    photos = [photo for photo in _find(args, con) if not photo.is_away]
    if not photos:
        raise AgentError("There are no photos like that.")
    # What is already there stays as it is
    new = [photo for photo in photos if place_copy(photo, folder)]
    size = sum(photo.size for photo in new)
    there = next((parent for parent in (folder, *folder.parents) if parent.exists()), None)
    if not there:
        raise AgentError(f"{folder} is in a drive that is not connected.")
    plan = {
        "folder": str(folder),
        "photos": len(photos),
        "to_copy": len(new),
        "megabytes": round(size / 1e6, 1),
        "applied": args.apply,
    }
    if size > shutil.disk_usage(there).free:
        raise AgentError(f"They take {plan['megabytes']} MB and there is no room for them.")
    if args.apply:
        plan["failed"] = copy_photos(new, folder)
    return plan


def _name(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    name = " ".join(args.name.split())
    known = {person.id: person for person in db.list_people(con)}
    if args.id not in known:
        raise AgentError(f"Nobody has the id {args.id}. See 'people'.")
    if not name or not people.is_named(name):
        raise AgentError("That is not the name of a person.")
    joined = people.same_name(con, args.id, name)
    plan = {
        "id": args.id,
        "before": known[args.id].name,
        "after": name,
        "joins": joined,  # the id of whoever already has that name
        "photos": known[args.id].photos,
        "applied": args.apply,
    }
    if args.apply:
        change = people.rename(con, args.id, name)
        _keep(con, [*_changes(con), {"change": asdict(change), "left": _names(con, change)}])
    return plan


def _names(con: sqlite3.Connection, change: people.Change) -> list[list]:
    """Return how the people of a change are called now. An id may be given again to another."""
    known = dict(con.execute("SELECT id, name FROM people"))
    return [[row[0], known.get(row[0])] for row in change.people]


def _changes(con: sqlite3.Connection) -> list[dict]:
    row = con.execute("SELECT value FROM settings WHERE key = ?", (CHANGES,)).fetchone()
    return json.loads(row[0]) if row else []


def _keep(con: sqlite3.Connection, changes: list[dict]) -> None:
    with con:
        value = json.dumps(changes[-KEPT:])
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (CHANGES, value))


def _undo(args: argparse.Namespace, con: sqlite3.Connection) -> dict:
    changes = _changes(con)
    if not changes:
        raise AgentError("There is nothing to undo.")
    if kept := changes[-1].get("trips"):
        return _undo_trips(con, kept, args.apply)
    change = people.Change(**changes[-1]["change"])
    if _names(con, change) != changes[-1]["left"]:
        raise AgentError("Those people have changed since then. The user can correct them.")
    if args.apply:
        try:
            people.undo(con, change)
        except sqlite3.IntegrityError:
            raise AgentError("Somebody else has that name now.") from None
        _keep(con, changes[:-1])
    return {"back_to": [row[1] for row in change.people], "applied": args.apply}
