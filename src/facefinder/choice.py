"""Which photos go to a disk: all of them, less what the user takes out.

The same is asked twice, for the copy and for the television, as they are not wanted for the same.
What is new later goes too, unless it is of what was taken out.
"""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from typing import Self

from . import db
from .people import is_named

COPY = "copy_choice"  # in the settings: what the backup keeps. That of the television: see saver.py


@dataclass(frozen=True)
class Choice:
    """What was taken out."""

    # For each computer, 'in', its folders by their id, and 'out', those inside that do not go.
    # Those of a computer that is not here go all, or none in the copy, that is of this one
    folders: dict[str, dict] = field(default_factory=dict)
    without: tuple[int, ...] = ()  # people
    unnamed: bool = True  # those where only people without a name are seen
    nobody: bool = True  # those without anybody
    years: tuple[int, int] | None = None

    @classmethod
    def read(cls, told: dict) -> Self:
        """Make it from what was saved."""
        known = {key: told[key] for key in cls.__dataclass_fields__ if key in told}
        if "without" in known:
            known["without"] = tuple(map(int, known["without"]))
        if known.get("years"):
            known["years"] = tuple(map(int, known["years"][:2]))
        return cls(**known)

    def write(self) -> dict:
        """Return what has to be saved."""
        return asdict(self) | {"without": list(self.without)}

    @property
    def is_by_who(self) -> bool:
        """Whether it matters who is in each photo."""
        return bool(self.without) or not (self.unnamed and self.nobody)

    @property
    def is_all(self) -> bool:
        """Whether nothing was taken out."""
        return not (self.folders or self.is_by_who or self.years)

    def turn_people(self, people: Iterable[int], on: bool) -> Self:
        """Take some people out, or put them back."""
        some = set(people)
        return replace(self, without=tuple(sorted(set(self.without) - some if on
                                                  else set(self.without) | some)))  # fmt: skip


def read_copy(con: sqlite3.Connection) -> Choice:
    """Return what the backup keeps."""
    return Choice.read(db.read_setting(con, COPY, {}))


def keep_copy(con: sqlite3.Connection, choice: Choice) -> None:
    """Remember it, to bring the copy up to date with the same."""
    with con:
        con.execute(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)", (COPY, json.dumps(choice.write()))
        )


def find_by_who(con: sqlite3.Connection, choice: Choice) -> set[int] | None:
    """Return the photos of the years and with the people that go, or None for all.

    With somebody known, only they count: a stranger behind does not bring a photo of who was taken
    out. What is not processed yet has nobody.
    """
    if not (choice.is_by_who or choice.years):
        return None
    first, last = choice.years or (0, 9999)
    found = {
        photo
        for photo, year in con.execute("SELECT id, year FROM photos")
        if not choice.years or first <= (year or 0) <= last
    }
    if not choice.is_by_who:
        return found
    out = set(choice.without)
    named = {
        person
        for person, name, hidden in con.execute("SELECT id, name, hidden FROM people")
        if is_named(name) and not hidden
    }
    known: dict[int, bool] = {}  # whether somebody known who goes is there
    strangers = set()
    for photo, person in con.execute("SELECT DISTINCT photo_id, person_id FROM faces"):
        if person in named:
            known[photo] = known.get(photo, False) or person not in out
        else:
            strangers.add(photo)
    return {
        photo for photo in found
        if known.get(photo, choice.unnamed if photo in strangers else choice.nobody)
    }  # fmt: skip


def find_in_folders(
    con: sqlite3.Connection, choice: Choice, others: bool = False
) -> set[int] | None:
    """Return the photos of the folders that go, or None for all those of this computer."""
    me = db.library(con) or "first"
    paths = {folder: path for folder, path in con.execute("SELECT id, path FROM folders")}
    theirs = [one for one in choice.folders if one != me and choice.folders[one].get("in")]
    if me not in choice.folders and not (others and theirs):
        return None
    ours = choice.folders.get(me)
    chosen, out = set(), {}
    for folder, path in paths.items():
        if path.startswith(db.HOUSE_FOLDER):
            computer, _, number = path.removeprefix(db.HOUSE_FOLDER).partition("/")
            wanted = choice.folders.get(computer, {}).get("in", [])
            if others and number.isdecimal() and int(number) in wanted:
                chosen.add(folder)
        elif ours is None or folder in ours.get("in", []):
            chosen.add(folder)
    for one in (ours or {}).get("out", []):
        folder, _, path = one.partition("/")
        out.setdefault(int(folder), []).append(f"{path}/")
    outside = {folder: tuple(some) for folder, some in out.items()}
    return {
        photo
        for photo, folder, path in con.execute(
            "SELECT photo_id, folder_id, path FROM files WHERE state != ?", (db.MISSING,)
        )
        if folder in chosen and not (folder in outside and path.startswith(outside[folder]))
    }


def find_for_copy(con: sqlite3.Connection, choice: Choice) -> set[int] | None:
    """Return the photos that the backup keeps, or None for all those of this computer."""
    places, who = find_in_folders(con, choice, others=True), find_by_who(con, choice)
    if places is None and who is None:
        return None
    if places is None:
        rows = con.execute(
            "SELECT f.photo_id FROM files f JOIN folders d ON d.id = f.folder_id AND d.active"
            " WHERE f.state != ?", (db.MISSING,),
        )  # fmt: skip
        places = {photo for (photo,) in rows}
    return places if who is None else places & who


def weigh_copy(con: sqlite3.Connection, choice: Choice) -> tuple[int, int]:
    """Return how many photos and videos the backup keeps, and their bytes."""
    found = find_for_copy(con, choice)
    rows = con.execute(
        "SELECT photo_id, MAX(f.size) FROM files f JOIN folders d ON d.id = f.folder_id"
        " WHERE f.state != ? AND (d.active OR ?) GROUP BY photo_id",
        (db.MISSING, found is not None),
    )
    sizes = [size or 0 for photo, size in rows if found is None or photo in found]
    return len(sizes), sum(sizes)
