"""Commands for the AI agents of the user: search, name and copy photos, answering with JSON.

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
from .media import Media
from .search import TextSearch
from .trips import Trips

CHANGES = "agent_changes"  # in the settings, what can be undone
KEPT = 50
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
    undo = commands.add_parser("undo", help="undo the last name given by an agent")
    for command in (export, name, undo):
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
    return {
        "trips": [
            {
                "key": trip.key,
                "title": trip.title,
                "place": trip.place,
                "first": trip.first,
                "last": trip.last,
                "photos": len(trip.photos),
            }
            for trip in Trips().list(con)
        ]
    }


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
                "file": str(photo.file),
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
    photos = _find(args, con)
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
