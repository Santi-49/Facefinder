"""Everything the user can correct: naming, moving, separating, removing and merging.

Each function returns a Change that can be given to undo().
"""

import json
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import families
from .places import fold

GROUP = re.compile(r"Grupo \d.*", re.IGNORECASE)  # as in the queries, with GLOB


@dataclass
class Change:
    """What the database held before a correction."""

    person: int  # the person the user ends up with
    face_ids: list[int]
    people: list[tuple]
    faces: list[tuple]
    rejections: list[tuple]
    different: list[tuple]
    created: int | None = None
    replaced: tuple[int, int] | None = None  # who took the place of whom, and where
    places: dict[str, bool] = field(default_factory=dict)
    examples: list[int] = field(default_factory=list)  # those that change person


def is_named(name: str) -> bool:
    """Tell people apart from the groups that still have no name."""
    return not GROUP.fullmatch(name)


def new_group(con: sqlite3.Connection) -> int:
    """Create an empty group with the next free number."""
    last = con.execute(
        "SELECT MAX(CAST(SUBSTR(name, 7) AS INTEGER)) FROM people WHERE name GLOB 'Grupo [0-9]*'"
    ).fetchone()[0]
    return con.execute(
        "INSERT INTO people(name) VALUES (?)", (f"Grupo {(last or 0) + 1:02}",)
    ).lastrowid


def _snapshot(con: sqlite3.Connection, person: int, faces: Sequence[int], *others: int) -> Change:
    ids, people = json.dumps(list(faces)), json.dumps([person, *others])
    return Change(
        person,
        list(faces),
        con.execute(
            "SELECT id, name, hidden, cover_id, cover_fixed, born FROM people"
            " WHERE id IN (SELECT value FROM json_each(?))", (people,),
        ).fetchall(),
        con.execute(
            "SELECT person_id, source, id FROM faces"
            " WHERE id IN (SELECT value FROM json_each(?))", (ids,),
        ).fetchall(),
        con.execute(
            "SELECT face_id, person_id FROM rejections"
            " WHERE face_id IN (SELECT value FROM json_each(?1))"
            " OR person_id IN (SELECT value FROM json_each(?2))", (ids, people),
        ).fetchall(),
        con.execute(
            "SELECT a, b FROM different WHERE a IN (SELECT value FROM json_each(?1))"
            " OR b IN (SELECT value FROM json_each(?1))", (people,),
        ).fetchall(),
    )  # fmt: skip


def _assign(con: sqlite3.Connection, faces: Sequence[int], person: int | None) -> None:
    """Give faces to a person for good, and remember who they are not."""
    ids = json.dumps(list(faces))
    con.execute(
        """INSERT OR IGNORE INTO rejections SELECT id, person_id FROM faces
           WHERE id IN (SELECT value FROM json_each(?)) AND person_id IS NOT NULL
             AND person_id IS NOT ?""",
        (ids, person),
    )
    con.execute(
        "DELETE FROM rejections WHERE person_id = ?"
        " AND face_id IN (SELECT value FROM json_each(?))",
        (person, ids),
    )
    con.execute(
        "UPDATE faces SET person_id = ?, source = ? WHERE id IN (SELECT value FROM json_each(?))",
        (person, "manual" if person else None, ids),
    )


def move(con: sqlite3.Connection, faces: Sequence[int], name: str) -> Change:
    """Move faces to a person, creating them if the name is new."""
    with con:
        row = con.execute("SELECT id FROM people WHERE name = ?", (name,)).fetchone()
        person = row[0] if row else con.execute(
            "INSERT INTO people(name) VALUES (?)", (name,)
        ).lastrowid  # fmt: skip
        change = _snapshot(con, person, faces)
        change.created = None if row else person
        _assign(con, faces, person)
    return change


def separate(con: sqlite3.Connection, faces: Sequence[int]) -> Change:
    """Take faces out of a person and into a new group of their own."""
    with con:
        person = new_group(con)
        change = _snapshot(con, person, faces)
        change.created = person
        _assign(con, faces, person)
    return change


def remove(con: sqlite3.Connection, person: int, faces: Sequence[int]) -> Change:
    """Take faces out of a person. They will not be given to that person again."""
    with con:
        change = _snapshot(con, person, faces)
        _assign(con, faces, None)
    return change


def refuse(con: sqlite3.Connection, person: int, faces: Sequence[int]) -> Change:
    """Say that some faces are not of a person, without saying whose they are."""
    with con:
        change = _snapshot(con, person, faces)
        con.executemany(
            "INSERT OR IGNORE INTO rejections VALUES (?, ?)", [(face, person) for face in faces]
        )
    return change


def merge(con: sqlite3.Connection, source: int, target: int) -> Change:
    """Join two people. The target keeps its name."""
    faces = [r[0] for r in con.execute("SELECT id FROM faces WHERE person_id = ?", (source,))]
    with con:
        change = _snapshot(con, target, faces, source)
        con.execute("UPDATE OR IGNORE rejections SET person_id = ? WHERE person_id = ?",
                    (target, source))  # fmt: skip
        con.execute(
            "DELETE FROM rejections WHERE person_id = ?"
            " AND face_id IN (SELECT value FROM json_each(?))",
            (target, json.dumps(faces)),
        )
        con.execute("UPDATE faces SET person_id = ? WHERE person_id = ?", (target, source))
        # Whoever is not the source is not the target either
        con.execute(
            """INSERT OR IGNORE INTO different
               SELECT MIN(other, ?1), MAX(other, ?1) FROM (
                   SELECT CASE a WHEN ?2 THEN b ELSE a END AS other FROM different
                   WHERE a = ?2 OR b = ?2) WHERE other != ?1""",
            (target, source),
        )
        con.execute(
            "UPDATE people SET born = COALESCE(born, (SELECT born FROM people WHERE id = ?))"
            " WHERE id = ?",
            (source, target),
        )
        rows = con.execute("SELECT rowid FROM examples WHERE person_id = ?", (source,))
        change.examples = [row for (row,) in rows]
        con.execute("UPDATE examples SET person_id = ? WHERE person_id = ?", (target, source))
        change.replaced = source, target
        change.places = families.replace(con, source, target)
        if _is_shared(con):
            con.execute("INSERT INTO sync_joined VALUES (?1, ?2, ?1)", (source, target))
        con.execute("DELETE FROM people WHERE id = ?", (source,))
    return change


def _is_shared(con: sqlite3.Connection) -> bool:
    """Tell whether the other computers have to know who was joined: see sync.py."""
    query = "SELECT 1 FROM sqlite_master WHERE name = 'sync_joined'"
    return con.execute(query).fetchone() is not None


def same_name(con: sqlite3.Connection, person: int, name: str) -> int | None:
    """Return who else has a name, even without its accents."""
    same = [
        (known != name, other)
        for other, known in con.execute("SELECT id, name FROM people WHERE id != ?", (person,))
        if fold(known) == fold(name)
    ]
    return min(same)[1] if same else None


def rename(con: sqlite3.Connection, person: int, name: str) -> Change:
    """Name a person. If the name already exists, even without its accents, they become one."""
    if (same := same_name(con, person, name)) is not None:
        return merge(con, person, same)
    with con:
        change = _snapshot(con, person, [])
        con.execute("UPDATE people SET name = ?, hidden = 0 WHERE id = ?", (name, person))
    return change


def hide(con: sqlite3.Connection, person: int, hidden: bool = True) -> Change:
    """Put away someone of no interest. Their new faces are put away too."""
    with con:
        change = _snapshot(con, person, [])
        con.execute("UPDATE people SET hidden = ? WHERE id = ?", (hidden, person))
    return change


def set_cover(con: sqlite3.Connection, person: int, face: int) -> Change:
    """Choose the portrait of a person."""
    with con:
        change = _snapshot(con, person, [])
        con.execute(
            "UPDATE people SET cover_id = ?, cover_fixed = 1 WHERE id = ?",
            (face, person),
        )
    return change


def set_born(con: sqlite3.Connection, person: int, born: str | None) -> None:
    """Save when a person was born."""
    with con:
        con.execute("UPDATE people SET born = ? WHERE id = ?", (born, person))


def tell_apart(con: sqlite3.Connection, one: int, other: int) -> Change:
    """Note that two people are not the same, so as not to ask again."""
    with con:
        change = _snapshot(con, other, [], one)
        con.execute("INSERT OR IGNORE INTO different VALUES (?, ?)", sorted((one, other)))
        con.execute("DELETE FROM suggestions WHERE ? IN (source, target) AND ? IN (source, target)",
                    (one, other))  # fmt: skip
    return change


def undo(con: sqlite3.Connection, change: Change) -> None:
    """Put everything back as it was before a change."""
    people = json.dumps([row[0] for row in change.people])
    with con:
        con.executemany(
            """INSERT INTO people(id, name, hidden, cover_id, cover_fixed, born)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET name = excluded.name, hidden = excluded.hidden,
                   cover_id = excluded.cover_id, cover_fixed = excluded.cover_fixed,
                   born = excluded.born""",
            change.people,
        )
        con.executemany("UPDATE faces SET person_id = ?, source = ? WHERE id = ?", change.faces)
        con.execute(
            "DELETE FROM rejections WHERE face_id IN (SELECT value FROM json_each(?))"
            " OR person_id IN (SELECT value FROM json_each(?))",
            (json.dumps(change.face_ids), people),
        )
        if change.created:
            con.execute("DELETE FROM people WHERE id = ?", (change.created,))
        con.executemany("INSERT OR IGNORE INTO rejections VALUES (?, ?)", change.rejections)
        con.execute(
            "DELETE FROM different WHERE a IN (SELECT value FROM json_each(?1))"
            " OR b IN (SELECT value FROM json_each(?1))", (people,),
        )  # fmt: skip
        con.executemany("INSERT OR IGNORE INTO different VALUES (?, ?)", change.different)
        if change.replaced:
            con.executemany(
                "UPDATE examples SET person_id = ? WHERE rowid = ?",
                [(change.replaced[0], row) for row in change.examples],
            )
        if change.replaced and _is_shared(con):
            _part(con, *change.replaced)
        if change.places:
            families.put_back(con, *change.replaced, change.places)


def _part(con: sqlite3.Connection, source: int, target: int) -> None:
    """Forget that two people were joined, if the other computers do not know it yet."""
    row = con.execute(
        "SELECT person FROM sync_joined WHERE was = ? AND into_ = ? ORDER BY rowid DESC",
        (source, target),
    ).fetchone()
    if row:
        con.execute("UPDATE sync_people SET person_id = ? WHERE person_id = ?", (source, *row))
        con.execute("DELETE FROM sync_dirty WHERE kind = 'person' AND id = ?", row)
        con.execute("DELETE FROM sync_joined WHERE person = ?", row)


def apply_corrections(con: sqlite3.Connection, path: Path) -> bool:
    """Do the corrections written in a file, once. Return whether there were any.

    'move' has the faces of each person, 'name' the name for the group of a face, and
    'release' the faces that were examples of a group and have to be recognised again.
    """
    if not path.exists():
        return False
    wanted = json.loads(path.read_text(encoding="utf-8"))
    for name, faces in wanted.get("move", {}).items():
        move(con, faces, name)
    for face, name in wanted.get("name", {}).items():
        row = con.execute(
            "SELECT n.id, n.name FROM people n JOIN faces f ON f.person_id = n.id WHERE f.id = ?",
            (int(face),),
        ).fetchone()
        if row and not is_named(row[1]):
            rename(con, row[0], name)
    with con:
        con.execute(
            "UPDATE faces SET source = NULL WHERE source = 'reference'"
            " AND id IN (SELECT value FROM json_each(?))",
            (json.dumps(wanted.get("release", [])),),
        )
    path.replace(path.with_suffix(".done"))
    return True
