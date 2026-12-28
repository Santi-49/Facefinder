"""Give the unnamed groups to the person they clearly are, without asking.

The same person makes several groups, one for each age, before anybody names them. Measured on
1249 groups of people already named, hiding who they were: one was given to somebody else.
"""

import logging
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from .db import from_blobs
from .group import CLEAR, MIN_WIDTH
from .identify import (
    LEARN,
    NEIGHBOURS,
    THRESHOLD,
    Yearbook,
    choose_examples,
    choose_finalists,
    read_told,
    score_finalists,
    score_people,
)
from .people import is_named

log = logging.getLogger(__name__)

SAMPLE = 40  # faces compared per group
MARGIN = 0.1  # how much less the next person has to look like them
AGREE = 0.7  # part of the faces that have to be of that person one by one
# Nobody is twice in a photo, but there are mirrors, collages and mistakes
TOGETHER = 0.05


def absorb(con: sqlite3.Connection, going: Callable[[float], None] = lambda share: None) -> int:
    """Move the faces of the groups that are clearly somebody known. Return how many groups."""
    rows = con.execute(
        """SELECT f.id, f.person_id, f.photo_id, f.embedding, COALESCE(p.year, 0), f.source,
                  COALESCE(f.score, 0) >= ? AND p.duration IS NULL, COALESCE(f.quality, ?) >= ?
           FROM faces f JOIN people n ON n.id = f.person_id AND NOT n.hidden
           LEFT JOIN photos p ON p.id = f.photo_id WHERE f.embedding IS NOT NULL""",
        (LEARN, CLEAR, CLEAR),
    ).fetchall()
    names = dict(con.execute("SELECT id, name FROM people"))
    faces: defaultdict[int, list[int]] = defaultdict(list)
    photos: defaultdict[int, set[int]] = defaultdict(set)
    for i, row in enumerate(rows):
        faces[row[1]].append(i)
        photos[row[1]].add(row[2])
    by_hand = {row[1] for row in rows if row[5] == "manual"}  # the user has set them apart
    groups = [p for p in faces if not is_named(names[p]) and p not in by_hand]
    known = [
        (row[1], row[3], row[4], row[5] != "auto")
        for row in rows
        if row[7] and is_named(names[row[1]]) and (row[5] != "auto" or row[6])
    ]
    hidden = {person for (person,) in con.execute("SELECT id FROM people WHERE hidden")}
    known += [(*one, True) for one in read_told(con) if one[0] not in hidden]
    if not groups or not known:
        return 0
    owners = np.array([one[0] for one in known])
    chosen = choose_examples(
        owners, np.array([one[2] for one in known]), np.array([one[3] for one in known])
    )
    owners = owners[chosen]
    people = [int(p) for p in np.unique(owners) if (owners == p).sum() >= NEIGHBOURS]
    if not people:
        return 0
    chosen, owners = chosen[here := np.isin(owners, people)], owners[here]
    examples = from_blobs([known[i][1] for i in chosen])
    starts = np.unique(owners, return_index=True)[1]
    members = [slice(*ends) for ends in pairwise([*starts, len(owners)])]
    book = Yearbook(examples, owners, np.array([known[i][2] for i in chosen]))
    different = set(con.execute("SELECT a, b FROM different"))
    rejected = set(con.execute("SELECT face_id, person_id FROM rejections"))

    given = 0
    for i, group in enumerate(groups):
        going(i / len(groups))
        here = faces[group]
        some = here[:: max(1, len(here) // SAMPLE)][:SAMPLE]
        vectors = from_blobs([rows[i][3] for i in some])
        worth = choose_finalists(book.score(vectors).mean(axis=0, keepdims=True))
        scores = score_finalists(vectors, examples, members, np.repeat(worth, len(some), axis=0))
        typical = np.median(scores, axis=0)
        order = np.argsort(-typical)
        best = order[0]
        person = people[best]
        rival = typical[order[1]] if len(order) > 1 else -1
        both = photos[group] & photos[person]
        if (
            typical[best] < THRESHOLD
            or typical[best] - rival < MARGIN
            or (scores[:, best] >= THRESHOLD).mean() < AGREE
            or len(both) > TOGETHER * len(photos[group])
            or (min(group, person), max(group, person)) in different
        ):
            continue
        moved = [
            (person, float(typical[best]), rows[i][0], group)
            for i in here
            if rows[i][2] not in both and (rows[i][0], person) not in rejected
        ]
        with con:  # the user may have named the group in the meantime
            con.executemany(
                """UPDATE faces SET person_id = ?1, source = 'auto', score = ?2
                   WHERE id = ?3 AND person_id = ?4 AND source IS NOT 'manual'
                     AND EXISTS (SELECT 1 FROM people WHERE id = ?1)
                     AND (SELECT name FROM people WHERE id = person_id) GLOB 'Grupo [0-9]*'""",
                moved,
            )
        photos[person] |= photos[group]
        given += 1
    log.info("%s groups were somebody known", given)
    return given


@dataclass
class Candidate:
    """Some faces without a name that may be of a person."""

    faces: list[int]
    group: int | None  # nobody has said anything of a face alone
    likeness: float


LEAST = 0.25  # below this, they are never the same person


def candidates(con: sqlite3.Connection, person: int, many: int = 60) -> list[Candidate]:
    """Return the faces without a name that look most like a person, the closest first."""
    examples = con.execute(
        """SELECT f.embedding FROM faces f LEFT JOIN photos p ON p.id = f.photo_id
           WHERE f.person_id = ? AND f.embedding IS NOT NULL
             AND (f.source != 'auto' OR (f.score >= ? AND p.duration IS NULL))
             AND COALESCE(f.quality, ?) >= ?
           ORDER BY f.source = 'auto', f.quality DESC LIMIT 400""",
        (person, LEARN, CLEAR, CLEAR),
    ).fetchall()
    examples += [(blob,) for one, blob, _ in read_told(con) if one == person]
    rows = con.execute(
        """SELECT f.id, f.person_id, f.embedding FROM faces f
           LEFT JOIN people n ON n.id = f.person_id
           WHERE f.embedding IS NOT NULL AND f.photo_id IS NOT NULL AND f.w >= ?
             AND COALESCE(f.quality, ?) >= ?
             AND (n.id IS NULL OR (n.name GLOB 'Grupo [0-9]*' AND NOT n.hidden AND n.id != ?4))
             AND f.photo_id NOT IN (SELECT photo_id FROM faces WHERE person_id = ?4
                                    AND photo_id IS NOT NULL)
             AND f.id NOT IN (SELECT face_id FROM rejections WHERE person_id = ?4)
             AND NOT EXISTS (SELECT 1 FROM different WHERE (a = ?4 AND b = f.person_id)
                             OR (b = ?4 AND a = f.person_id))""",
        (MIN_WIDTH, CLEAR, CLEAR, person),
    ).fetchall()
    if not examples or not rows:
        return []
    scores = score_people(
        from_blobs([row[2] for row in rows]),
        from_blobs([row[0] for row in examples]),
        [np.arange(len(examples))],
    )[:, 0]
    groups: defaultdict[int, list[int]] = defaultdict(list)
    found = []
    for i, (face, group, _) in enumerate(rows):
        if group:
            groups[group].append(i)
        elif scores[i] >= LEAST:
            found.append(Candidate([face], None, float(scores[i])))
    for group, members in groups.items():
        members.sort(key=lambda i: -scores[i])
        likeness = float(np.median(scores[members]))
        if likeness >= LEAST:
            found.append(Candidate([rows[i][0] for i in members[:4]], group, likeness))
    return sorted(found, key=lambda one: -one.likeness)[:many]
