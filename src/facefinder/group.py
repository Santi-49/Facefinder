"""Gather the faces that nobody has named yet into groups of the same person."""

import sqlite3
from collections.abc import Callable

import numpy as np

from .db import from_blobs
from .people import new_group

SAME = 0.5  # similarity between two faces of one person
MERGE = 0.55  # similarity between the averages of two groups of one person
MIN_FACES = 4
MIN_WIDTH = 40
# Quality below which there is no face to recognise: from the side, masked, or not even a face.
# Those are alike for the model, so they would end up together whoever they are
CLEAR = 17.5


def cluster(
    vectors: np.ndarray,
    min_faces: int = MIN_FACES,
    going: Callable[[float], None] = lambda share: None,
) -> list[np.ndarray]:
    """Group similar vectors, starting from those with most neighbours.

    Faces only join a group through its first face, so two people never end up
    together because of a chain of lookalikes.
    """
    counts = np.zeros(len(vectors), int)
    for i in range(0, len(vectors), 1000):
        going(i / len(vectors))
        counts[i : i + 1000] = (vectors[i : i + 1000] @ vectors.T >= SAME).sum(axis=1)
    free = np.ones(len(vectors), bool)
    groups = []
    for seed in np.argsort(-counts, kind="stable"):
        if counts[seed] < min_faces:
            break
        if free[seed]:
            members = np.flatnonzero(free & (vectors @ vectors[seed] >= SAME))
            if len(members) >= min_faces:
                free[members] = False
                groups.append(members)

    merged: list[np.ndarray] = []
    centres = np.zeros((0, vectors.shape[1]), np.float32)
    for members in sorted(groups, key=len, reverse=True):
        centre = _centre(vectors[members])
        closest = int((centres @ centre).argmax()) if merged else -1
        if merged and centres[closest] @ centre >= MERGE:
            merged[closest] = np.concatenate([merged[closest], members])
            centres[closest] = _centre(vectors[merged[closest]])
        else:
            merged.append(members)
            centres = np.vstack([centres, centre])
    return merged


def _centre(vectors: np.ndarray) -> np.ndarray:
    mean = vectors.mean(axis=0)
    return mean / np.linalg.norm(mean)


def group_unnamed(
    con: sqlite3.Connection, going: Callable[[float], None] = lambda share: None
) -> int:
    """Create a group for each unknown person seen several times. Return how many."""
    with con:
        con.execute(
            """UPDATE faces SET person_id = NULL, source = NULL, score = NULL
               WHERE person_id IN (
                 SELECT n.id FROM people n JOIN faces f ON f.person_id = n.id
                 WHERE n.name GLOB 'Grupo [0-9]*' AND NOT n.hidden
                 GROUP BY n.id HAVING AVG(f.quality) < ? AND NOT SUM(f.source = 'manual'))""",
            (CLEAR,),
        )
    rows = con.execute(
        """SELECT id, embedding FROM faces
           WHERE person_id IS NULL AND embedding IS NOT NULL AND photo_id IS NOT NULL AND w >= ?
             AND COALESCE(quality, ?) >= ?""",
        (MIN_WIDTH, CLEAR, CLEAR),
    ).fetchall()
    groups = cluster(from_blobs([row[1] for row in rows]), going=going) if rows else []
    with con:
        con.execute(
            "DELETE FROM people WHERE name GLOB 'Grupo [0-9]*'"
            " AND id NOT IN (SELECT person_id FROM faces WHERE person_id IS NOT NULL)"
        )
        for members in groups:
            person = new_group(con)
            con.executemany(
                "UPDATE faces SET person_id = ?, source = 'reference'"
                " WHERE id = ? AND person_id IS NULL",
                [(person, rows[i][0]) for i in members],
            )
    return len(groups)
