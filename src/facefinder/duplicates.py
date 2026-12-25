"""Put together the photos that are copies of each other, or taken one after another."""

import sqlite3

import cv2
import numpy as np

# Bits out of 256 that may differ. In this collection, pairs below 60 are always the
# same scene, and unrelated photos start at about 80.
ALIKE = 60


def fingerprint(jpeg: bytes) -> bytes:
    """Describe a thumbnail in 256 bits that barely change with its size or quality."""
    grey = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    small = cv2.resize(grey, (17, 16), interpolation=cv2.INTER_AREA)
    return np.packbits(small[:, 1:] > small[:, :-1]).tobytes()


def stack_photos(con: sqlite3.Connection) -> None:
    """Assign each new photo to a stack, named after its main photo: the largest one."""
    rows = con.execute(
        """SELECT id, year, stack, fingerprint FROM album WHERE fingerprint IS NOT NULL
           ORDER BY year, stack IS NOT id, size DESC"""
    ).fetchall()
    bits = np.frombuffer(b"".join(row[3] for row in rows), np.uint64).reshape(-1, 4)
    updates = []
    leads: list[int] = []
    for i, (photo, year, stack, _) in enumerate(rows):
        if leads and rows[leads[0]][1] != year:
            leads = []
        if stack == photo:
            leads.append(i)
        elif stack is None:
            distance = np.bitwise_count(bits[leads] ^ bits[i]).sum(axis=1)
            if len(leads) and distance.min() <= ALIKE:
                stack = rows[leads[int(distance.argmin())]][0]
            else:
                stack = photo
                leads.append(i)
            updates.append((stack, photo))
    with con:
        con.executemany("UPDATE photos SET stack = ? WHERE id = ?", updates)


def set_main(con: sqlite3.Connection, photo: int) -> None:
    """Make a photo the one shown for its stack."""
    with con:
        con.execute(
            "UPDATE photos SET stack = ?1 WHERE stack = (SELECT stack FROM photos WHERE id = ?1)",
            (photo,),
        )
