"""Check that sorting many people by company is quick, and the same as doing it by hand."""

import random
import sqlite3
import time

import numpy as np

from facefinder import families


def _photos(people: int, photos: int, seed: int) -> sqlite3.Connection:
    chance = random.Random(seed)
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE faces(photo_id, person_id)")
    for photo in range(photos):
        group = chance.randrange(5)
        for _ in range(chance.randint(1, 5)):
            person = (chance.randrange(people // 5 + 1) * 5 + group) % people + 1
            con.execute("INSERT INTO faces VALUES (?, ?)", (photo, person))
    return con


def _by_hand(con: sqlite3.Connection, people: list[int]) -> list[int]:
    """Join the closest groups by looking at every pair of them, which is slow but plain."""
    seen = {
        person: {photo for (photo,) in con.execute(
            "SELECT photo_id FROM faces WHERE person_id = ?", (person,))}
        for person in people
    }  # fmt: skip
    size = {person: max(1, len(seen[person])) ** 0.5 for person in people}
    close = {(a, b): len(seen[a] & seen[b]) / size[a] / size[b] for a in people for b in people}
    groups = [[person] for person in people]
    while len(groups) > 1:
        _, a, b = max(
            (round(float(np.mean([close[x, y] for x in groups[a] for y in groups[b]])), 12), -a, -b)
            for a in range(len(groups))
            for b in range(a + 1, len(groups))
        )
        second, first = groups.pop(-b), groups.pop(-a)
        ways = [(x, y) for x in (first, first[::-1]) for y in (second, second[::-1])]
        x, y = max(ways, key=lambda way: close[way[0][-1], way[1][0]])
        groups.insert(0, x + y)
    return groups[0]


def test_the_order_is_the_one_of_joining_the_closest_groups():
    for seed in range(4):
        people = list(range(1, 14 + seed))
        con = _photos(len(people), 700, seed)
        assert families.by_company(con, people) == _by_hand(con, people)


def test_two_hundred_people_are_sorted_at_once():
    con, start = _photos(200, 4000, 1), time.perf_counter()
    assert sorted(families.by_company(con, range(1, 201))) == list(range(1, 201))
    assert time.perf_counter() - start < 3
