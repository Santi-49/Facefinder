"""Use what this computer already knows of the photos that others of the house processed.

With the decisions of the others came whose each face is, and where, in photos that may not have
been here. When some of them come, in a disk for example, it is enough to read each file to know
which photo it is. It is much faster than to process it, and nobody has to be connected.

What is missing is what only the networks say: how each face is, and what is seen. That comes from
the others when they answer, and meanwhile the file is left as KNOWN.
"""

import hashlib
import logging
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np

from . import sync
from .dates import best_date, folder_date
from .db import DONE, KNOWN, PENDING
from .duplicates import fingerprint
from .engine import decode
from .index import Later, Reader, Stopped, same_face
from .media import THUMB_SIDE, Media, thumbnail
from .metadata import Position, read_photo
from .places import name_place

log = logging.getLogger(__name__)

AT_ONCE = 32  # files, which are saved together
NAMES_EVERY = 1500  # photos found until they are given their names, which takes a few seconds
READ = """CREATE TABLE IF NOT EXISTS recalled (  -- files that no other computer had processed
    file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE, known INTEGER)"""


class Found(NamedTuple):
    """A photo that another computer of the house processed."""

    hash: bytes
    taken: str | None
    position: Position
    thumb: bytes


def _look(path: Path, known: dict[str, list], reader: Reader) -> Found | bool | None:
    """Return a photo if it is known, False if it is not, or None if it could not be read."""
    try:
        data = reader.read(path)
        digest = hashlib.sha256(data)
        if digest.hexdigest() not in known:
            return False
        # A quarter of its size is enough for the small copy, and takes much less
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_REDUCED_COLOR_4)
        if image is None or min(image.shape[:2]) < THUMB_SIDE:
            image = decode(data)
        return Found(digest.digest(), *read_photo(data), thumbnail(image))
    except (Later, Stopped):
        return None
    except Exception as error:  # it is said when it is processed
        log.info("Not recalled %s: %s", path, error)
        return None


def _keep(con: sqlite3.Connection, file: int, path: str, found: Found, boxes: list) -> int | None:
    """Note which photo a file is, and its faces. Return the photo if it is new here."""
    photo = con.execute("SELECT photo_id FROM files WHERE id = ?", (file,)).fetchone()[0]
    twin = con.execute(
        "SELECT p.id, EXISTS (SELECT 1 FROM files WHERE photo_id = p.id AND state = ?)"
        " FROM photos p WHERE hash = ? AND id != ?",
        (DONE, found.hash, photo),
    ).fetchone()
    if twin:
        state = DONE if twin[1] else KNOWN
        con.execute("UPDATE files SET photo_id = ?, state = ? WHERE id = ?", (twin[0], state, file))
        con.execute(
            "DELETE FROM photos WHERE id = ?1"
            " AND NOT EXISTS (SELECT 1 FROM files WHERE photo_id = ?1)",
            (photo,),
        )
        return None
    taken = best_date(folder_date(path), found.taken)
    latitude, longitude = found.position or (None, None)
    con.execute(
        "UPDATE photos SET hash = ?, year = COALESCE(year, ?), taken = ?, lat = ?, lon = ?,"
        " place = ?, fingerprint = ? WHERE id = ?",
        (found.hash, taken and int(taken[:4]), taken, latitude, longitude,
         name_place(*found.position) if found.position else None, fingerprint(found.thumb), photo),
    )  # fmt: skip
    there = con.execute("SELECT x, y, w, h FROM faces WHERE photo_id = ?", (photo,)).fetchall()
    for box in boxes:
        if not any(same_face(box, other) for other in there):
            there.append(tuple(box))
            con.execute(
                "INSERT INTO faces(photo_id, x, y, w, h) VALUES (?, ?, ?, ?, ?)", (photo, *box)
            )
    con.execute("UPDATE files SET state = ? WHERE id = ?", (KNOWN, file))
    return photo


def recall(
    con: sqlite3.Connection,
    media: Media,
    stop: threading.Event,
    going: Callable[[int, int], None] = lambda done, total: None,
) -> int:
    """Find the pending photos that the others had processed. Return how many there were.

    It can be stopped, and goes on where it was. The newest folders go first.
    """
    known = sync.known_faces(con) if sync.is_on(con) else {}
    if not known:
        return 0
    with con:
        con.execute(READ)
    files = con.execute(
        """SELECT f.id, d.path, f.path FROM files f
           JOIN folders d ON d.id = f.folder_id AND d.active
           LEFT JOIN recalled r ON r.file_id = f.id AND r.known = ?
           WHERE f.state = ? AND NOT f.video AND r.file_id IS NULL ORDER BY f.path DESC""",
        (len(known), PENDING),
    ).fetchall()
    reader, found, unnamed = Reader(stop), 0, 0
    with ThreadPoolExecutor(4) as pool:

        def begin(at: int) -> list:
            some = files[at : at + AT_ONCE]
            return [pool.submit(_look, Path(root, path), known, reader) for _, root, path in some]

        ahead = begin(0)
        for at in range(0, len(files), AT_ONCE):
            now, ahead = ahead, begin(at + AT_ONCE)
            looked = [task.result() for task in now]
            if stop.is_set():
                break
            reader.trouble.clear()  # what is next to a damaged part is left to be processed
            thumbs = []
            with con:
                con.execute("INSERT INTO sync_quiet VALUES (1)")
                for (file, _, path), one in zip(files[at : at + AT_ONCE], looked, strict=True):
                    if one:
                        photo = _keep(con, file, path, one, known[one.hash.hex()])
                        thumbs += [(photo, one.thumb)] if photo else []
                        unnamed += 1
                    elif one is False:
                        con.execute(
                            "INSERT OR REPLACE INTO recalled VALUES (?, ?)", (file, len(known))
                        )
                con.execute("DELETE FROM sync_quiet")
            for photo, thumb in thumbs:
                media.save("thumb", photo, thumb)
            if unnamed >= NAMES_EVERY:
                sync.name_faces(con)
                found, unnamed = found + unnamed, 0
            going(at + len(looked), len(files))
    if unnamed:
        sync.name_faces(con)
    return found + unnamed
