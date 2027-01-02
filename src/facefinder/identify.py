"""Decide who each face is by comparing it with known examples."""

import logging
import sqlite3
import time
from collections.abc import Callable
from itertools import batched, pairwise
from pathlib import Path

import numpy as np

from . import sync
from .db import PHOTO, Photo, from_blobs, give_turn, person_id, to_blob
from .engine import Engine, decode
from .group import CLEAR
from .index import PHOTOS
from .people import is_named

log = logging.getLogger(__name__)

# Measured by hiding people from the program: with 0.4 and no learning, up to 5% of the
# faces of a stranger were taken for someone who looks like them; with these, 0.3%.
THRESHOLD = 0.5
KEEP = 0.4
MARGIN = 0.04
NEIGHBOURS = 5
# Faces this certain are used as examples too. That is how it follows people as they grow:
# the examples of one year recognise the next.
LEARN = 0.6
LEARN_MARGIN = 0.15
ROUNDS = 3
SAME = 0.001  # a score that changes by less is not written again
WRITTEN = 2000  # faces each time: while they are written, nobody else can save anything
MAX_EXAMPLES = 40  # per person and year, so that nobody weighs more for having more photos
# With many people, each face is compared only with the examples of those it looks like, by the
# average of each year. Comparing all with all took minutes and gigabytes, for the same names
FINALISTS = 16
PART = 4000  # faces at once, so that the memory does not grow with the photos


_ALL = [slice(None)]


def score_people(vectors: np.ndarray, refs: np.ndarray, groups: list[np.ndarray]) -> np.ndarray:
    """Score faces against people: mean similarity to their closest examples."""
    scores = np.empty((len(vectors), len(groups)), np.float32)
    for start in range(0, len(vectors), 2000):
        similarity = vectors[start : start + 2000] @ refs.T
        similarity[similarity > 0.999] = -1  # the face itself, or a copy of the same photo
        for column, members in enumerate(groups):
            some = similarity[:, members]
            k = min(NEIGHBOURS, some.shape[1])
            closest = np.partition(some, -k, axis=1)[:, -k:]
            others = closest > -1  # in a small group, the face itself must not lower the mean
            totals = np.where(others, closest, 0).sum(axis=1)
            scores[start : start + 2000, column] = np.where(
                others.any(axis=1), totals / np.maximum(others.sum(axis=1), 1), -1
            )
    return scores


class Yearbook:
    """How each person looks in each year, to know at once who a face can be."""

    def __init__(self, refs: np.ndarray, owners: np.ndarray, years: np.ndarray) -> None:
        """The examples have to be in order: those of a person together, and of each year too."""
        new_person = np.r_[True, owners[1:] != owners[:-1]]
        size = np.diff(np.r_[np.flatnonzero(new_person), len(owners)])
        many = np.repeat(size > MAX_EXAMPLES, size)  # with fewer, one page for all the years
        starts = np.flatnonzero(new_person | many & np.r_[True, years[1:] != years[:-1]])
        pages = np.add.reduceat(refs, starts, axis=0)
        self._pages = pages / np.maximum(np.linalg.norm(pages, axis=1, keepdims=True), 1e-9)
        self._people = np.flatnonzero(new_person[starts])

    def score(self, vectors: np.ndarray) -> np.ndarray:
        """Return how much each face looks like each person in their best year, roughly."""
        return np.maximum.reduceat(vectors @ self._pages.T, self._people, axis=1)


def choose_finalists(rough: np.ndarray) -> np.ndarray:
    """Return which people are worth comparing with each face, one by one."""
    if rough.shape[1] <= FINALISTS:
        return np.ones(rough.shape, bool)
    best = np.argpartition(rough, -FINALISTS, axis=1)[:, -FINALISTS:]
    chosen = np.zeros(rough.shape, bool)
    np.put_along_axis(chosen, best, True, axis=1)
    return chosen


def score_finalists(
    vectors: np.ndarray, refs: np.ndarray, groups: list[np.ndarray], chosen: np.ndarray
) -> np.ndarray:
    """Score faces only against the people chosen for each one. The others have the lowest."""
    scores = np.full(chosen.shape, -1, np.float32)
    for column, members in enumerate(groups):
        rows = np.flatnonzero(chosen[:, column])
        if len(rows):
            scores[rows, column] = score_people(vectors[rows], refs[members], _ALL)[:, 0]
    return scores


def decide(scores: np.ndarray, named: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return who each face looks most like, how much, and by how much the next one loses.

    A doubt between two people counts. One with an unnamed group does not, as it may
    well be the same person waiting to be merged.
    """
    rows = np.arange(len(scores))
    best = scores.argmax(axis=1)
    top = scores[rows, best]
    rivals = np.where(named, scores, -1)
    rivals[rows, best] = -1
    return best, top, top - rivals.max(axis=1)


def choose_examples(owners: np.ndarray, years: np.ndarray, trusted: np.ndarray) -> np.ndarray:
    """Choose some faces of each person and year, those the user or a group vouch for first."""
    order = np.lexsort((np.arange(len(owners)), ~trusted, years, owners))
    order = order[owners[order] > 0]
    pairs = np.stack([owners[order], years[order]])
    starts = np.flatnonzero(np.r_[True, (pairs[:, 1:] != pairs[:, :-1]).any(axis=0)])
    place = np.arange(len(order)) - np.repeat(starts, np.diff(np.r_[starts, len(order)]))
    return order[place < MAX_EXAMPLES]


def read_told(con: sqlite3.Connection) -> list[tuple[int, bytes, int]]:
    """Return the examples told by the other computers of the house: person, embedding and year.

    When the photo is here too, what is said here of its faces counts more.
    """
    return con.execute(
        """SELECT person_id, embedding, year FROM examples e WHERE NOT EXISTS (
               SELECT 1 FROM photos p JOIN faces f ON f.photo_id = p.id
               LEFT JOIN rejections r ON r.face_id = f.id AND r.person_id = e.person_id
               WHERE p.hash = e.hash AND (r.face_id IS NOT NULL
                   OR (f.person_id = e.person_id AND f.source != 'auto')))"""
    ).fetchall() + sync.read_heard(con)


def recognise(con: sqlite3.Connection, vectors: np.ndarray) -> list[int | None]:
    """Return the person each face belongs to, or None if it is nobody known."""
    rows = con.execute(
        """SELECT f.person_id, f.embedding, COALESCE(p.year, 0), f.source != 'auto' FROM faces f
           LEFT JOIN photos p ON p.id = f.photo_id
           WHERE f.embedding IS NOT NULL AND f.person_id IS NOT NULL
             AND (f.source != 'auto' OR (f.score >= ? AND p.duration IS NULL))
             AND COALESCE(f.quality, ?) >= ?""",
        (LEARN, CLEAR, CLEAR),
    ).fetchall()
    rows += [(person, blob, year, 1) for person, blob, year in read_told(con)]
    if not rows or not len(vectors):
        return [None] * len(vectors)
    names = dict(con.execute("SELECT id, name FROM people"))
    owners = np.array([row[0] for row in rows])
    chosen = choose_examples(
        owners, np.array([row[2] for row in rows]), np.array([bool(row[3]) for row in rows])
    )
    owners = owners[chosen]
    people = np.unique(owners)
    scores = score_people(
        vectors,
        from_blobs([rows[i][1] for i in chosen]),
        [np.flatnonzero(owners == p) for p in people],
    )
    best, top, gap = decide(scores, np.array([is_named(names[int(p)]) for p in people]))
    sure = (top >= THRESHOLD) & (gap >= MARGIN)
    return [int(people[b]) if s else None for b, s in zip(best, sure, strict=True)]


def identify(
    con: sqlite3.Connection,
    threshold: float = THRESHOLD,
    going: Callable[[float], None] = lambda share: None,
) -> int:
    """Name every face that looks like a known person. Return how many have a name.

    Those of the photos of other computers were already compared there. What they said is kept, and
    the rest are only compared once, at the end, with what is learnt from the photos of here.
    """
    turns = 0
    settled, away = sync.find_settled(con)
    rows, looks = [], []
    for *row, look in con.execute(
        """SELECT f.id, f.photo_id, f.person_id, f.source, f.score, COALESCE(p.year, 0),
                  p.duration IS NOT NULL, COALESCE(f.quality, ?) >= ?, f.embedding
           FROM faces f LEFT JOIN photos p ON p.id = f.photo_id WHERE f.embedding IS NOT NULL""",
        (CLEAR, CLEAR),
    ):
        rows.append(row)
        looks.append(look)
    turn = [2 if row[0] in settled else 1 if row[1] in away else 0 for row in rows]
    order = sorted(range(len(rows)), key=turn.__getitem__)
    rows, looks = [rows[i] for i in order], [looks[i] for i in order]
    ours, compared = turn.count(0), len(rows) - turn.count(2)
    # Faces that are blurred or lying down look like each other, whoever they are. With one of them
    # as an example, somebody would get all the others
    clear = np.array([bool(row[7]) for row in rows], bool)
    trusted = np.array([row[3] in ("manual", "reference") for row in rows], bool) & clear
    told = read_told(con)
    if not rows or not (trusted.any() or told):
        return 0
    # The examples may be faces of here, or told by another computer. Those go after. They stay as
    # they are kept, in half the memory
    pool = np.frombuffer(b"".join(looks + [row[1] for row in told]), np.float16).reshape(-1, 512)
    del looks
    moving = np.array([bool(row[6]) for row in rows])  # faces of a video are not clear enough
    given = np.array([row[2] or 0 for row in rows]) * trusted
    years = np.array([row[5] for row in rows] + [row[2] for row in told])
    sound = np.r_[trusted, np.ones(len(told), bool)]
    others = np.array([row[0] for row in told], int)
    people = np.unique(np.r_[given[given > 0], others])
    names = dict(con.execute("SELECT id, name FROM people"))
    named = np.array([is_named(names[int(p)]) for p in people])

    # A face the user took away from a person never goes back
    row_of = {row[0]: i for i, row in enumerate(rows)}
    column_of = {int(person): i for i, person in enumerate(people)}
    rejected = np.array(
        [
            (row_of[face], column_of[person])
            for face, person in con.execute("SELECT face_id, person_id FROM rejections")
            if face in row_of and person in column_of
        ],
        int,
    ).reshape(-1, 2)

    def compare(everyone: np.ndarray, start: int, end: int) -> list[np.ndarray]:
        """Return who each face looks most like, how much, and the distance to the next one."""
        examples = choose_examples(everyone, years, sound)
        refs, whose = pool[examples].astype(np.float32), everyone[examples]
        known, starts = np.unique(whose, return_index=True)
        columns = np.searchsorted(people, known)
        groups = [slice(*ends) for ends in pairwise([*starts, len(whose)])]
        book = Yearbook(refs, whose, years[examples])
        told = [(np.zeros(0, int), np.zeros(0, np.float32), np.zeros(0, np.float32))]
        nonlocal turns
        turns += 1
        for first in range(start, end, PART):
            going((turns - 1 + (first - start) / (end - start)) / (ROUNDS + 1))
            last = min(first + PART, end)
            vectors = pool[first:last].astype(np.float32)
            chosen = choose_finalists(book.score(vectors))
            scores = np.full((len(vectors), len(people)), -1, np.float32)
            scores[:, columns] = score_finalists(vectors, refs, groups, chosen)
            here = rejected[(rejected[:, 0] >= first) & (rejected[:, 0] < last)]
            scores[here[:, 0] - first, here[:, 1]] = -1
            told.append(decide(scores, named))
            time.sleep(0)  # the pages may be waiting
        return [np.concatenate(some) for some in zip(*told, strict=True)]

    owners = given
    for _ in range(ROUNDS):
        found = compare(np.r_[owners, others], 0, ours)
        best, top, gap = found
        learnt = (top >= LEARN) & (gap >= LEARN_MARGIN) & (~trusted & ~moving & clear)[:ours]
        now = np.r_[np.where(learnt, people[best], given[:ours]), given[ours:]]
        if (now == owners).all():
            break
        owners = now
    if compared > ours:
        rest = compare(np.r_[owners, others], ours, compared)
        best, top, gap = (np.r_[one, other] for one, other in zip(found, rest, strict=True))
    sure = (top >= threshold) & (gap >= MARGIN)
    # An example only leaves its person when it clearly does not belong there
    sure |= trusted[:compared] & (people[best] == given[:compared]) & (top >= KEEP)
    sure &= clear[:compared]

    # Nobody appears twice in a photo: the best face keeps the name
    taken = {(row[1], row[2]) for row in rows if row[3] == "manual" and row[1]}
    taken |= {(row[1], row[2]) for row in rows[compared:]}
    updates, count = [], len(taken)
    for i in np.argsort(-top):
        face, photo, current, source, before, *_ = rows[i]
        if source == "manual" or photo is None:
            continue
        person = int(people[best[i]]) if sure[i] else None
        if person and (photo, person) in taken:
            person = None
        if person:
            taken.add((photo, person))
            count += 1
        kept = source == "reference" and person == current
        label = "reference" if kept else "auto" if person else None
        score = float(top[i])
        if (person, label) != (current, source) or before is None or abs(score - before) > SAME:
            updates.append((person, label, score, face, person, person))
    for some in batched(updates, WRITTEN, strict=False):
        give_turn()
        with con:
            # The user may have corrected a face, or merged a person, in the meantime
            con.executemany(
                """UPDATE faces SET person_id = ?, source = ?, score = ?
                   WHERE id = ? AND source IS NOT 'manual'
                     AND (? IS NULL OR EXISTS (SELECT 1 FROM people WHERE id = ?))""",
                some,
            )
    return count


def largest_face(engine: Engine, path: Path) -> np.ndarray | None:
    """Return the vector of the largest face in a photo."""
    faces = engine.detect(decode(path.read_bytes()))
    if not faces:
        return None
    return engine.embed([max(faces, key=lambda f: f.box[2]).crop])[0][0]


def add_examples(con: sqlite3.Connection, engine: Engine, name: str, folder: Path) -> int:
    """Learn a person from a folder with photos of them, or from a single photo."""
    paths = [folder] if folder.is_file() else sorted(folder.iterdir())
    vectors = []
    for path in paths:
        if path.suffix.lower() in PHOTOS:
            vector = largest_face(engine, path)
            if vector is None:
                log.warning("No face found in %s", path.name)
            else:
                vectors.append(vector)
    if vectors:
        with con:
            person = person_id(con, name, create=True)
            con.executemany(
                "INSERT INTO faces(embedding, person_id, source) VALUES (?, ?, 'manual')",
                [(to_blob(v), person) for v in vectors],
            )
    return len(vectors)


def similar_photos(
    con: sqlite3.Connection, vector: np.ndarray, limit: int = 50, least: float = -1.0
) -> list[tuple[Photo, float]]:
    """Return (photo, similarity) of the photos with the faces most like a vector."""
    rows = con.execute(
        f"""SELECT {PHOTO}, embedding FROM (
              SELECT p.*, f.embedding FROM faces f JOIN album p ON p.id = f.photo_id
              WHERE f.embedding IS NOT NULL)"""
    ).fetchall()
    if not rows:
        return []
    scores = from_blobs([row[-1] for row in rows]) @ vector.astype(np.float32)
    found: dict[int, tuple[Photo, float]] = {}
    for i in np.argsort(-scores):
        if scores[i] < least or len(found) >= limit:
            break
        found.setdefault(rows[i][0], (Photo(*rows[i][:-1]), float(scores[i])))
    return list(found.values())
