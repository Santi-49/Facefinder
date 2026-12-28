"""Find people who may be the same, to ask the user."""

import sqlite3
from itertools import groupby

import numpy as np

from .db import from_blobs
from .group import CLEAR
from .people import is_named

LIKELY = 0.35
# What is worth asking: with less than this, somebody with many photos hardly gains anything
FEWEST = 4
SHARE = 0.01
ENOUGH = 20
TOGETHER = 0.05  # part of the photos where both are: more than mirrors, collages and mistakes
SAMPLE = 60  # faces compared per person
PEOPLE = 300  # the most frequent people
NEIGHBOURS = 5


def likeness(similarity: np.ndarray) -> float:
    """Score two people from the similarities between their faces.

    Each face is compared with the closest ones of the other person, because someone
    only looks like themselves at a similar age.
    """
    k = min(NEIGHBOURS, similarity.shape[1])
    closest = np.partition(similarity, -k, axis=1)[:, -k:].mean(axis=1)
    return float(np.median(closest))


def suggest(con: sqlite3.Connection) -> int:
    """Save the pairs that may be the same person. Return how many."""
    rows = con.execute(
        """SELECT f.person_id, f.photo_id, f.embedding FROM faces f
           JOIN people n ON n.id = f.person_id
           WHERE f.embedding IS NOT NULL AND f.photo_id IS NOT NULL AND NOT n.hidden
             AND f.source IN ('manual', 'reference') AND COALESCE(f.quality, ?) >= ?
           ORDER BY f.person_id""",
        (CLEAR, CLEAR),
    ).fetchall()
    names = dict(con.execute("SELECT id, name FROM people"))
    answered = set(con.execute("SELECT a, b FROM different"))
    groups = [(person, list(group)) for person, group in groupby(rows, key=lambda r: r[0])]
    # The one that keeps its name comes first: named people, then the largest groups
    groups.sort(key=lambda g: (not is_named(names[g[0]]), -len(g[1])))
    groups = groups[:PEOPLE]
    photos = [{row[1] for row in group} for _, group in groups]
    faces = [
        from_blobs([row[2] for row in group[:: max(1, len(group) // SAMPLE)][:SAMPLE]])
        for _, group in groups
    ]
    pairs = []
    for j, (source, _) in enumerate(groups):
        if is_named(names[source]):
            continue  # the user already told them apart
        for i, (target, _) in enumerate(groups[:j]):
            # Two people in the same photo cannot be one
            together = len(photos[i] & photos[j]) > TOGETHER * len(photos[j])
            if together or (min(source, target), max(source, target)) in answered:
                continue
            if is_named(names[target]) and len(photos[j]) < min(
                ENOUGH, max(FEWEST, SHARE * len(photos[i]))
            ):
                continue
            similarity = faces[j] @ faces[i].T
            score = max(likeness(similarity), likeness(similarity.T))
            if score >= LIKELY:
                pairs.append((source, target, score))
    with con:
        con.execute("DELETE FROM suggestions")
        con.executemany(
            """INSERT INTO suggestions SELECT ?1, ?2, ?3
               WHERE (SELECT COUNT(*) FROM people WHERE id IN (?1, ?2)) = 2""",
            pairs,
        )
    return len(pairs)


def next_pair(con: sqlite3.Connection, skipped: set[tuple[int, int]]) -> tuple[int, int] | None:
    """Return the pair that settles most photos: who would go, and who would stay."""
    rows = con.execute(
        """SELECT source, target FROM suggestions s
           ORDER BY (SELECT COUNT(*) FROM faces WHERE person_id = s.source) DESC, score DESC"""
    )
    return next((row for row in rows if row not in skipped), None)
