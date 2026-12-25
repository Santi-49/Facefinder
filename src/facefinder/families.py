"""The families, or any other group of people, and who appears with whom."""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

import numpy as np

HOME = "De casa"


@dataclass
class Family:
    """Some people that the user has put together."""

    name: str
    people: list[int]
    home: bool = False  # those who live in the house, who go first and in no other family
    away: list[int] = field(default_factory=list)  # of these people, who is not chosen with them


def _read(con: sqlite3.Connection, key: str) -> list | dict | None:
    row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def list_families(con: sqlite3.Connection) -> list[Family]:
    """Return the families, first the one of the house, without those who no longer exist."""
    families = [Family(**item) for item in _read(con, "families") or []]
    if not any(family.home for family in families):
        # Until the user says who lives there, those of the screensaver
        usual = (_read(con, "saver") or {}).get("family", [])
        families.append(Family(HOME, usual, home=True))
    alive = {person for (person,) in con.execute("SELECT id FROM people")}
    left = []
    for family in sorted(families, key=lambda family: not family.home):
        people = [person for person in family.people if person in alive]
        alive -= set(people)
        if people:
            away = [person for person in family.away if person in people]
            left.append(Family(family.name, people, family.home, away))
    return left


def save_family(con: sqlite3.Connection, old: str, new: Family) -> None:
    """Create a family or change the one called 'old'. Without people it is removed.

    Each person is only in one, so they leave the family where they were.
    """
    new = Family(new.name, sorted(new.people), new.home, sorted(new.away))
    families = [new if family.name == old else family for family in list_families(con)]
    if new not in families:
        families.append(new)
    for family in families:
        if family is not new:
            family.people = [person for person in family.people if person not in new.people]
    _write(con, families)


def _write(con: sqlite3.Connection, families: list[Family]) -> None:
    text = json.dumps([asdict(family) for family in families if family.people])
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('families', ?)", (text,))


def move(con: sqlite3.Connection, person: int, name: str | None) -> None:
    """Put someone in the family with this name, or in none."""
    families = list_families(con)
    for family in families:
        family.people = [other for other in family.people if other != person]
        if family.name == name:
            family.people.append(person)
    _write(con, families)


def set_away(con: sqlite3.Connection, person: int, away: bool) -> None:
    """Say whether someone is left out when their family is chosen."""
    families = list_families(con)
    for family in families:
        family.away = [other for other in family.away if other != person]
        if away and person in family.people:
            family.away.append(person)
    _write(con, families)


def by_company(con: sqlite3.Connection, people: Iterable[int]) -> list[int]:
    """Sort some people so that those who appear in the same photos are next to each other."""
    people = list(people)
    if len(people) < 3:
        return people
    row = {person: i for i, person in enumerate(people)}
    photos: dict[int, set[int]] = {}
    marks = json.dumps(people)
    for photo, person in con.execute(
        "SELECT photo_id, person_id FROM faces WHERE photo_id IS NOT NULL"
        " AND person_id IN (SELECT value FROM json_each(?))",
        (marks,),
    ):
        photos.setdefault(photo, set()).add(row[person])
    together = np.zeros((len(people), len(people)))
    for some in photos.values():
        rows = list(some)
        together[np.ix_(rows, rows)] += 1
    size = np.sqrt(np.maximum(np.diag(together), 1))
    close = together / size / size[:, None]
    # The two closest groups are joined, again and again, by the ends that are most alike
    groups = [[i] for i in range(len(people))]
    while len(groups) > 1:
        _, a, b = max(
            (close[np.ix_(groups[a], groups[b])].mean(), -a, -b)
            for a in range(len(groups))
            for b in range(a + 1, len(groups))
        )
        second, first = groups.pop(-b), groups.pop(-a)
        ways = [(x, y) for x in (first, first[::-1]) for y in (second, second[::-1])]
        x, y = max(ways, key=lambda way: close[way[0][-1], way[1][0]])
        groups.insert(0, x + y)
    return [people[i] for i in groups[0]]


def split(con: sqlite3.Connection, people: Iterable[int]) -> list[tuple[Family | None, list[int]]]:
    """Put each person in their family and, at the end, the others. All of them by company."""
    left = list(people)
    parts: list[tuple[Family | None, list[int]]] = []
    for family in list_families(con):
        here = [person for person in family.people if person in left]
        some = by_company(con, [person for person in here if person not in family.away])
        some += [person for person in here if person in family.away]
        if some:
            parts.append((family, some))
            left = [person for person in left if person not in some]
    return [*parts, (None, by_company(con, left))] if left else parts


def in_order(con: sqlite3.Connection, people: Iterable[int]) -> list[int]:
    """Sort some people like that, in only one list. Who left a family goes after everyone."""
    away = {person for family in list_families(con) for person in family.away}
    found = [person for _, some in split(con, people) for person in some]
    return sorted(found, key=lambda person: person in away)
