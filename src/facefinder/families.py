"""The families, or any other group of people, and who appears with whom."""

import json
import logging
import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

import numpy as np

from .db import read_setting

log = logging.getLogger(__name__)

HOME = "Los de casa"
OLD_HOME = "De casa"  # how it was called before version 1.36
CHOSEN = ("family", "guests", "avoid")  # the people in the settings of the screensaver
IN = "in "  # before the name of a family

AT_ONCE = 8192  # photos whose people are counted together


@dataclass
class Family:
    """Some people that the user has put together."""

    name: str
    people: list[int]
    home: bool = False  # those who live in the house, who go first and in no other family
    away: list[int] = field(default_factory=list)  # of these people, who is not chosen with them


def _saved(con: sqlite3.Connection) -> list[Family]:
    """Return the families as the user left them."""
    families = []
    for item in read_setting(con, "families", []):
        try:
            family = Family(**item)
            if family.home and family.name == OLD_HOME:
                family.name = HOME
            families.append(family)
        except TypeError:
            log.warning("A family was damaged: %s", item)
    return families


def list_families(con: sqlite3.Connection) -> list[Family]:
    """Return the families, first the one of the house, without those who no longer exist."""
    families = _saved(con)
    if not any(family.home for family in families):
        # Until the user says who lives there, those of the screensaver
        usual = read_setting(con, "saver", {}).get("family", [])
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
    """Keep the families. Those of the house are also who is seen when there are no guests."""
    before, now = (
        next((family.people for family in some if family.home), [])
        for some in (list_families(con), families)
    )
    saver = read_setting(con, "saver", {})
    with con:
        _keep(con, "families", [asdict(family) for family in families if family.people])
        if set(before) != set(now) and now and saver.get("family"):  # else everybody is seen
            _keep(con, "saver", saver | {"family": now})


def swap(con: sqlite3.Connection, one: str, other: str) -> None:
    """Put a family in the place of another one. It is the order in which all are shown."""
    families = list_families(con)
    names = [family.name for family in families]
    i, j = names.index(one), names.index(other)
    families[i], families[j] = families[j], families[i]
    _write(con, families)


def move(con: sqlite3.Connection, person: int, name: str | None) -> None:
    """Put someone in the family with this name, or in none."""
    families = list_families(con)
    for family in families:
        family.people = [other for other in family.people if other != person]
        if family.name == name:
            family.people.append(person)
    _write(con, families)


def replace(con: sqlite3.Connection, old: int, new: int | None) -> dict[str, bool]:
    """Put a person in the place of another one who is going to be joined to them.

    It is for the families and for those chosen in the screensaver, inside the caller's
    transaction. Return where it was done, and whether the new one was already there.
    """
    done: dict[str, bool] = {}
    saver = read_setting(con, "saver", {})
    for name in CHOSEN:
        some = saver.get(name) or []
        if old in some:
            done[name] = new in some
            saver[name] = _swap(some, old, new)
    if done:
        _keep(con, "saver", saver)
    families = _saved(con)
    placed = any(new in family.people for family in families)
    for family in families:
        if old in family.people:
            done[IN + family.name] = placed
            family.people = _swap(family.people, old, None if placed else new)
            family.away = _swap(family.away, old, None if placed else new)
            _keep(con, "families", [asdict(family) for family in families if family.people])
    return done


def put_back(con: sqlite3.Connection, old: int, new: int, done: dict[str, bool]) -> None:
    """Undo 'replace', once both exist again."""
    saver, families = read_setting(con, "saver", {}), _saved(con)
    for name, both in done.items():
        if name in CHOSEN:
            some = saver.get(name) or []
            saver[name] = [*(some if both else _swap(some, new, None)), old]
            _keep(con, "saver", saver)
            continue
        name = IN + HOME if name == IN + OLD_HOME else name
        family = next((f for f in families if IN + f.name == name), None)
        if not family:  # it was left without anybody
            family = Family(name.removeprefix(IN), [], home=name == IN + HOME)
            families.append(family)
        family.people = [*(family.people if both else _swap(family.people, new, None)), old]
        family.away = family.away if both else _swap(family.away, new, old)
        _keep(con, "families", [asdict(family) for family in families if family.people])


def _swap(people: list[int], old: int, new: int | None) -> list[int]:
    """Return some people with one in the place of another, and nobody twice."""
    some = [new if person == old else person for person in people]
    return list(dict.fromkeys(person for person in some if person is not None))


def _keep(con: sqlite3.Connection, key: str, value: list | dict) -> None:
    con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))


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
    rows = con.execute(
        "SELECT DISTINCT photo_id, person_id FROM faces WHERE photo_id IS NOT NULL"
        " AND person_id IN (SELECT value FROM json_each(?)) ORDER BY photo_id",
        (json.dumps(people),),
    ).fetchall()
    row = {person: i for i, person in enumerate(people)}
    together = np.zeros((len(people), len(people)))
    if rows:
        _, photo = np.unique([photo for photo, _ in rows], return_inverse=True)
        who = np.array([row[person] for _, person in rows])
        for start in range(0, photo[-1] + 1, AT_ONCE):
            some = slice(*np.searchsorted(photo, (start, start + AT_ONCE)))
            there = np.zeros((len(people), AT_ONCE), np.float32)
            there[who[some], photo[some] - start] = 1
            together += there @ there.T
    size = np.sqrt(np.maximum(np.diag(together), 1))
    close = together / size / size[:, None]
    # The two closest groups are joined, again and again, by the ends that are most alike
    groups = [[i] for i in range(len(people))]
    between, sizes = close.copy(), np.ones(len(people))  # how close all of each two groups are
    while len(groups) > 1:
        mean = np.where(np.tri(len(groups), dtype=bool), -1.0, between / sizes / sizes[:, None])
        a, b = divmod(int(np.argmax(mean)), len(groups))
        second, first = groups.pop(b), groups.pop(a)
        ways = [(x, y) for x in (first, first[::-1]) for y in (second, second[::-1])]
        x, y = max(ways, key=lambda way: close[way[0][-1], way[1][0]])
        groups.insert(0, x + y)
        joined = between[a] + between[b]
        joined[a] += joined[b]  # with itself, although nobody asks for it
        rest = [i for i in range(len(sizes)) if i not in (a, b)]
        order = [a, *rest]
        between[a], between[:, a] = joined, joined
        sizes[a] += sizes[b]
        between, sizes = between[np.ix_(order, order)], sizes[order]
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
