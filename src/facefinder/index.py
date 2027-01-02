"""Find the photos in the folders and store the faces in them."""

import hashlib
import json
import logging
import os
import re
import sqlite3
import stat as modes
import sys
import threading
import time
from collections import defaultdict, deque
from collections.abc import Container, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import numpy as np

from . import video
from .config import CACHE_DIR, EXPORT_DIR, ROOT
from .dates import best_date, folder_date
from .db import BACK, DONE, GONE, KNOWN, MISSING, PENDING, UNREADABLE, to_blob
from .drives import is_folder, is_left, is_there
from .duplicates import fingerprint
from .engine import Engine, Face, decode
from .folders import list_ignored
from .look import Looker, shrink_view
from .media import Media, face_crop, thumbnail
from .metadata import Position, read_photo
from .places import name_place

log = logging.getLogger(__name__)

PHOTOS = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
EXTENSIONS = PHOTOS | video.EXTENSIONS
SKIPPED = {"$RECYCLE.BIN", "System Volume Information", "node_modules", "_cache"}
SKIPPED.add("es.facefinder.tv")  # the copies for the television: see disk.py
OURS = {ROOT, CACHE_DIR, EXPORT_DIR}  # the program and its copies, if they are among the photos
JUMP = 4  # batches left for later when the disk is damaged, doubled each time
CHUNK = 4  # photos saved at once: the most that a power cut can lose
MOST_VIEWS = 40  # moments of a video that can be found with words
SLOW = 3  # seconds to read a photo that mean that the disk is damaged there
TOO_SLOW = 10  # seconds after which a photo is given up
SAME = 0.5  # likeness between two faces of one person in a video


def is_concealed(entry: os.DirEntry) -> bool:
    """Tell whether the user hid a file or a folder with the file explorer of Windows."""
    if sys.platform != "win32":
        return False
    return bool(entry.stat(follow_symlinks=False).st_file_attributes & modes.FILE_ATTRIBUTE_HIDDEN)


def list_files(
    root: Path,
    ignored: Container[str] = (),
    whole: bool = False,
    concealed: set[str] | None = None,
) -> tuple[dict[str, tuple[int, int]], bool]:
    """Return the size and date of every photo, and whether all the folders could be read.

    Those hidden with a dot, as the ones in the bin of a phone, only if the whole folder is wanted.
    Those hidden in Windows, or inside a folder that is, are also noted in 'concealed'.
    """
    found: dict[str, tuple[int, int]] = {}
    # Each one, how its files begin, and whether it is hidden
    folders, complete = [(root, "", False)], True
    while folders:
        place, before, inside = folders.pop()
        try:
            entries = list(os.scandir(place))
        except OSError as error:
            log.warning("Skipped a folder: %s", error)
            complete = False
            continue
        for entry in entries:
            path = before + entry.name  # not with Path, which takes longer than the disk
            try:
                hidden = not whole and entry.name.startswith(".")
                if entry.is_dir(follow_symlinks=False):
                    skipped = hidden or entry.name in SKIPPED
                    if not skipped and Path(entry.path) not in OURS and path not in ignored:
                        away = concealed is not None and (inside or is_concealed(entry))
                        folders.append((entry.path, f"{path}/", away))
                elif not hidden and os.path.splitext(entry.name)[1].lower() in EXTENSIONS:
                    stat = entry.stat()
                    found[path] = stat.st_size, int(stat.st_mtime)
                    if concealed is not None and (inside or is_concealed(entry)):
                        concealed.add(path)
            except OSError as error:  # the disk is damaged there
                log.warning("Skipped %s: %s", entry.name, error)
                complete = False
    return found, complete


def scan_folders(con: sqlite3.Connection) -> None:
    """Note the photos that are new, changed, moved or gone. It does not open them."""
    new: list[tuple[int, str, tuple[int, int], bool]] = []  # the last, whether it is hidden
    gone: list[tuple[int, str, tuple[int, int]]] = []
    for folder, root in con.execute("SELECT id, path FROM folders WHERE active").fetchall():
        if not is_folder(Path(root)):
            continue  # a drive that is not connected: its photos are not gone
        hidden: set[str] = set()
        found, complete = list_files(Path(root), list_ignored(con, folder), concealed=hidden)
        kept = dict(con.execute("SELECT file_id, changed FROM concealed"))
        known = {
            path: (file, (size, mtime), state)
            for file, path, size, mtime, state in con.execute(
                "SELECT id, path, size, mtime, state FROM files WHERE folder_id = ?", (folder,)
            )
        }
        # Nothing at all where a drive goes is a drive that fails. In a folder, it was emptied
        complete = complete and (bool(found) or not os.path.ismount(root))
        new += [
            (folder, path, stat, path in hidden)
            for path, stat in found.items()
            if path not in known
        ]
        with con:
            for path, (file, stat, state) in known.items():
                if path in hidden:
                    if found[path] != stat or file not in kept:
                        unread = found[path] != stat or state in (PENDING, UNREADABLE)
                        con.execute(
                            "UPDATE files SET size = ?, mtime = ?, state = ? WHERE id = ?",
                            (*found[path], MISSING, file),
                        )
                        con.execute(
                            "INSERT OR REPLACE INTO concealed VALUES (?, ?)", (file, unread)
                        )
                elif path in found:
                    if file in kept:
                        con.execute("DELETE FROM concealed WHERE file_id = ?", (file,))
                    if found[path] != stat or kept.get(file):
                        con.execute(
                            "UPDATE files SET size = ?, mtime = ?, state = ? WHERE id = ?",
                            (*found[path], PENDING, file),
                        )
                    elif state == MISSING:
                        con.execute(f"UPDATE files SET state = {BACK} WHERE id = ?", (file,))
                elif state == MISSING and file not in kept:
                    gone.append((file, path, stat))
                elif complete and state == MISSING:
                    con.execute("DELETE FROM concealed WHERE file_id = ?", (file,))
                    if kept[file]:
                        con.execute("UPDATE files SET mtime = NULL WHERE id = ?", (file,))
                    else:
                        gone.append((file, path, stat))
                elif complete:  # otherwise the drive is failing
                    con.execute(f"UPDATE files SET {GONE} WHERE id = ?", (file,))
                    stat = con.execute(
                        "SELECT size, mtime FROM files WHERE id = ?", (file,)
                    ).fetchone()
                    gone.append((file, path, stat))
    _add_files(con, new, gone)


def _add_files(con: sqlite3.Connection, new: list[tuple], gone: list[tuple]) -> None:
    """Add new files. One that disappeared elsewhere with the same name was just moved."""

    def key(path: str, stat: tuple[int, int]) -> tuple:
        return path.rsplit("/", 1)[-1], stat

    moved: dict[tuple, list[int]] = {}
    for file, path, stat in gone:
        moved.setdefault(key(path, stat), []).append(file)
    twins: dict[tuple, int] = {}
    for _, path, stat, _ in new:
        twins[key(path, stat)] = twins.get(key(path, stat), 0) + 1
    with con:
        for folder, path, stat, hidden in new:
            before = moved.get(key(path, stat), [])
            if len(before) == 1 and twins[key(path, stat)] == 1:
                con.execute(
                    "UPDATE files SET folder_id = ?, path = ?, state ="
                    f" CASE WHEN ? THEN {MISSING} ELSE {BACK} END WHERE id = ?",
                    (folder, path, hidden, before[0]),
                )
                if hidden:
                    con.execute("INSERT INTO concealed VALUES (?, 0)", (before[0],))
                continue
            photo = new_photo(con, path)
            file = con.execute(
                "INSERT INTO files(folder_id, path, size, mtime, photo_id, state, video)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (folder, path, *stat, photo, MISSING if hidden else PENDING, video.is_video(path)),
            ).lastrowid
            if hidden:
                con.execute("INSERT INTO concealed VALUES (?, 1)", (file,))


def new_photo(con: sqlite3.Connection, path: str) -> int:
    """Create a photo with what its name tells. Return its id."""
    taken = folder_date(path)
    # The year in the name of the top folder is how the collection is sorted
    year = re.match(r"(19|20)\d\d", path)
    return con.execute(
        "INSERT INTO photos(year, taken) VALUES (?, ?)",
        (int(year[0]) if year else taken and int(taken[:4]), taken),
    ).lastrowid


def progress(con: sqlite3.Connection) -> dict[int, int]:
    """Count the files in each state."""
    counts = dict(
        con.execute(
            "SELECT state, COUNT(*) FROM files JOIN folders d ON d.id = folder_id AND d.active"
            " GROUP BY state"
        )
    )
    found = {state: counts.get(state, 0) for state in (PENDING, DONE, UNREADABLE)}
    found[DONE] += counts.get(KNOWN, 0)  # there is nothing to do with them here
    return found


def count_known(con: sqlite3.Connection) -> int:
    """Count the files of which only is known who is in them, until who processed them answers."""
    return con.execute(
        "SELECT COUNT(*) FROM files JOIN folders d ON d.id = folder_id AND d.active"
        " WHERE state = ?", (KNOWN,),
    ).fetchone()[0]  # fmt: skip


def pending_work(con: sqlite3.Connection) -> tuple[int, int, int]:
    """Return how many photos and videos are pending, and the size of those videos."""
    photos, videos, size = con.execute(
        """SELECT SUM(NOT video), SUM(video), SUM(video * size) FROM files f
           JOIN folders d ON d.id = f.folder_id AND d.active WHERE state = ?""",
        (PENDING,),
    ).fetchone()
    return photos or 0, videos or 0, size or 0


def same_face(old: tuple[int, ...], new: tuple[int, ...]) -> bool:
    """Tell whether two boxes in one photo are around the same face."""
    dx = (old[0] + old[2] / 2) - (new[0] + new[2] / 2)
    dy = (old[1] + old[3] / 2) - (new[1] + new[3] / 2)
    return (dx * dx + dy * dy) ** 0.5 < 0.5 * max(old[2], new[2])


@dataclass
class Loaded:
    """What was read from a file. A photo already known only needs its hash."""

    hash: bytes
    taken: str | None = None
    position: Position = None
    duration: float | None = None
    thumb: bytes = b""
    faces: list[Face] = field(default_factory=list)
    portraits: list[bytes] = field(default_factory=list)
    views: list[tuple[float | None, np.ndarray]] = field(default_factory=list)


@dataclass
class Seen:
    """What the networks say about a file: its people, and what is in it."""

    faces: list[Face]
    portraits: list[bytes]
    vectors: np.ndarray
    quality: np.ndarray
    moments: list[list[float]]
    looks: list[tuple[float | None, np.ndarray]]


class Later(Exception):
    """A photo next to a damaged part of the disk, which is better left for the end."""


class Stopped(Exception):
    """The user paused in the middle of a file, which will be done again."""


class Reader:
    """Reads the photos one at a time from each drive, noticing where it is damaged."""

    def __init__(self, stop: threading.Event):
        self.stop = stop
        self.trouble = threading.Event()  # what is next to a damaged part is left for later
        self._drives: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)

    def read(self, path: Path) -> bytes:
        if is_left(path):
            raise FileNotFoundError(path)
        with self._drives[path.anchor]:
            if self.trouble.is_set():
                raise Later
            began = time.monotonic()
            pieces = []
            try:
                with path.open("rb", buffering=0) as file:
                    while piece := file.read(1 << 18):
                        pieces.append(piece)
                        if self.stop.is_set():
                            raise Stopped
                        if time.monotonic() - began > TOO_SLOW:
                            raise TimeoutError("the disk takes too long to read it")
            finally:
                if time.monotonic() - began > SLOW:
                    self.trouble.set()
        return b"".join(pieces)


def load_photo(engine: Engine, path: Path, known: dict[bytes, int], reader: Reader) -> Loaded:
    """Read a photo and find its faces."""
    data = reader.read(path)
    digest = hashlib.sha256(data).digest()
    if digest in known:
        return Loaded(digest)
    image = decode(data)
    faces = engine.detect(image)
    portraits = [face_crop(image, face.box) for face in faces]
    views = [(None, shrink_view(image))]
    return Loaded(digest, *read_photo(data), None, thumbnail(image), faces, portraits, views)


def until(stop: threading.Event, items: Iterable) -> Iterator:
    """Go through some items, giving up as soon as the user pauses."""
    for item in items:
        if stop.is_set():
            raise Stopped
        yield item


def load_video(
    engine: Engine, path: Path, known: dict[bytes, int], stop: threading.Event
) -> Loaded:
    """Read a video and find the faces in some of its frames."""
    digest = video.content_hash(path)
    if digest in known:
        return Loaded(digest)
    info = video.read_info(path)
    duration = max(info.duration, 0.1)
    item = Loaded(digest, info.taken, info.position, duration)
    views: list[tuple[float, np.ndarray]] = []
    previous = None
    last = time.monotonic()
    for second, image in until(stop, video.frames(path)):
        if time.monotonic() - last > TOO_SLOW:
            raise TimeoutError("the disk takes too long to read it")
        last = time.monotonic()
        view = shrink_view(image)
        if not item.thumb or second <= duration / 2:
            item.thumb = thumbnail(image)
        if not video.looks_new(view, previous):
            continue
        previous = view
        views.append((second, view))
        for face in engine.detect(image):
            face.second = second
            item.faces.append(face)
            item.portraits.append(face_crop(image, face.box))
    if not item.thumb:
        raise ValueError("not a readable video")
    item.views = views[:: len(views) // MOST_VIEWS + 1]
    return item


def load(
    engine: Engine, path: Path, known: dict[bytes, int], reader: Reader
) -> Loaded | Later | None:
    """Read a file. Return None if it cannot be read, or Later if it should not be tried yet."""
    try:
        if is_left(path):
            raise FileNotFoundError(path)
        if video.is_video(path):
            return load_video(engine, path, known, reader.stop)
        return load_photo(engine, path, known, reader)
    except Stopped:
        raise
    except Later as later:
        return later
    except Exception as error:  # one bad file must not stop the rest
        log.warning("Skipped %s: %s", path, error)
        return None


def look_at(engine: Engine, looker: Looker, item: Loaded, stop: threading.Event) -> Seen:
    """Run the networks on a file. In a video, each person is kept once, at their best."""
    vectors, quality = engine.embed(face.crop for face in until(stop, item.faces))
    looks = [(second, looker.describe(view)) for second, view in until(stop, item.views)]
    if item.duration is None:
        return Seen(item.faces, item.portraits, vectors, quality, [[] for _ in vectors], looks)
    chosen: list[int] = []
    moments: list[list[float]] = []
    for i in np.argsort(-quality):
        likeness = vectors[chosen] @ vectors[i]
        if chosen and likeness.max() >= SAME:
            moments[int(likeness.argmax())].append(item.faces[i].second)
        else:
            chosen.append(int(i))
            moments.append([item.faces[i].second])
    # Someone seen only once in a long video is just passing by
    kept = [n for n, times in enumerate(moments) if len(times) > 1 or item.duration < 10]
    chosen = [chosen[n] for n in kept]
    return Seen(
        [item.faces[i] for i in chosen],
        [item.portraits[i] for i in chosen],
        vectors[chosen],
        quality[chosen],
        [sorted(moments[n]) for n in kept],
        looks,
    )


def _read_named(con: sqlite3.Connection, photo: int) -> list[tuple]:
    """Return the faces of a photo that the user named, with their place and whose they are."""
    return con.execute(
        "SELECT x, y, w, h, person_id FROM faces WHERE photo_id = ? AND source = 'manual'",
        (photo,),
    ).fetchall()


def _name_again(con: sqlite3.Connection, photo: int, named: Iterable[tuple]) -> None:
    """Give to the faces of a photo the names that the user gave them in another one."""
    here = con.execute("SELECT x, y, w, h, id FROM faces WHERE photo_id = ?", (photo,)).fetchall()
    for *box, person in named:
        match = next((face for face in here if same_face(face[:4], box)), None)
        if match:
            con.execute(
                "UPDATE faces SET source = 'manual', person_id = ("
                " SELECT id FROM people WHERE id = ?) WHERE id = ?",
                (person, match[4]),
            )


def link_file(con: sqlite3.Connection, file: int, photo: int) -> None:
    """Point a file to the photo it holds, which was already processed."""
    old, digest = con.execute(
        "SELECT p.id, p.hash FROM files f JOIN photos p ON p.id = f.photo_id WHERE f.id = ?",
        (file,),
    ).fetchone()
    con.execute("UPDATE files SET photo_id = ?, state = ? WHERE id = ?", (photo, DONE, file))
    if old == photo or con.execute("SELECT 1 FROM files WHERE photo_id = ?", (old,)).fetchone():
        return
    if not digest:  # the user may have corrected it before knowing that it was a copy
        _name_again(con, photo, _read_named(con, old))
    con.execute("DELETE FROM photos WHERE id = ?", (old,))


def store_photo(
    con: sqlite3.Connection, file: int, item: Loaded, seen: Seen
) -> tuple[int, list[int]]:
    """Save a photo or video. Return its id and its faces'. Known faces keep their id and name."""
    photo, path, old_hash = con.execute(
        "SELECT p.id, f.path, p.hash FROM files f JOIN photos p ON p.id = f.photo_id"
        " WHERE f.id = ?", (file,),
    ).fetchone()  # fmt: skip
    others = "SELECT 1 FROM files WHERE photo_id = ? AND id != ? AND state = ?"
    if old_hash and con.execute(others, (photo, file, DONE)).fetchone():
        photo = new_photo(con, path)  # only one of its copies was edited
        con.execute("UPDATE files SET photo_id = ? WHERE id = ?", (photo, file))
    elif old_hash and old_hash != item.hash:  # its copies that are gone still have what it was
        con.execute(
            "UPDATE files SET mtime = NULL WHERE photo_id = ? AND id != ? AND state = ?"
            " AND id NOT IN (SELECT file_id FROM concealed)",
            (photo, file, MISSING),
        )
        con.execute(
            "UPDATE concealed SET changed = 1 WHERE file_id IN"
            " (SELECT id FROM files WHERE photo_id = ? AND id != ?)",
            (photo, file),
        )
    twin = con.execute(
        "SELECT id FROM photos WHERE hash = ? AND id != ?", (item.hash, photo)
    ).fetchone()
    if twin:  # another computer told who is in it, and now it is processed
        link_file(con, file, twin[0])
        photo = twin[0]
    con.execute(
        "UPDATE files SET state = ? WHERE id = ? OR photo_id = ? AND state = ?",
        (DONE, file, photo, KNOWN),
    )

    taken = best_date(folder_date(path), item.taken)
    # Two different videos may start with the same image
    mark = None if item.duration or not item.thumb else fingerprint(item.thumb)
    latitude, longitude = item.position or (None, None)
    con.execute(
        """UPDATE photos SET hash = ?, year = COALESCE(year, ?), taken = ?, duration = ?,
               lat = ?, lon = ?, place = ?,
               stack = CASE WHEN fingerprint IS ? THEN stack END, fingerprint = ? WHERE id = ?""",
        (item.hash, taken and int(taken[:4]), taken, item.duration, latitude, longitude,
         name_place(*item.position) if item.position else None, mark, mark, photo),
    )  # fmt: skip
    con.execute("DELETE FROM looks WHERE photo_id = ?", (photo,))
    con.execute(
        "DELETE FROM ratings WHERE face_id IN (SELECT id FROM faces WHERE photo_id = ?)", (photo,)
    )
    con.executemany(
        "INSERT INTO looks VALUES (?, ?, ?)",
        [(photo, second, to_blob(vector)) for second, vector in seen.looks],
    )
    known = con.execute(
        "SELECT x, y, w, h, id FROM faces WHERE photo_id = ? ORDER BY source IS NOT 'manual'",
        (photo,),
    ).fetchall()
    ids = []
    for face, vector, clarity, times in zip(
        seen.faces, seen.vectors, seen.quality, seen.moments, strict=True
    ):
        old = next((k for k in known if same_face(k[:4], face.box)), None)
        moments = json.dumps([round(time, 1) for time in times]) if times else None
        values = (*face.box, to_blob(vector), float(clarity), face.second, moments)
        if old:
            known.remove(old)
            # Names given without an embedding come from an older, less reliable program
            con.execute(
                """UPDATE faces SET
                       person_id = CASE WHEN source = 'manual' OR embedding IS NOT NULL
                                   THEN person_id END,
                       source = CASE WHEN source = 'manual' OR embedding IS NOT NULL
                                THEN source END,
                       x = ?, y = ?, w = ?, h = ?, embedding = ?, quality = ?,
                       second = ?, seconds = ? WHERE id = ?""",
                (*values, old[4]),
            )
            ids.append(old[4])
        else:
            ids.append(
                con.execute(
                    "INSERT INTO faces(photo_id, x, y, w, h, embedding, quality, second,"
                    " seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (photo, *values),
                ).lastrowid
            )  # fmt: skip
    con.executemany(
        "DELETE FROM faces WHERE id = ? AND source IS NOT 'manual'", [(k[4],) for k in known]
    )
    return photo, ids


def _is_damaged(path: Path) -> bool:
    """Tell whether a file that cannot be read is a bad one, and not of an unplugged drive."""
    if is_left(path):
        return False
    try:
        return path.exists()
    except OSError:  # the disk is damaged there, and Windows does not even tell whether it exists
        return is_there(path.parent) or is_there(Path(path.anchor))


class Step(NamedTuple):
    """What was handled in a batch. The size is only given for videos."""

    files: int
    video_bytes: int
    later: int  # photos next to damaged parts of the disk, left for the end


def index_photos(
    con: sqlite3.Connection,
    engine: Engine,
    looker: Looker,
    media: Media,
    limit: int | None = None,
    stop: threading.Event | None = None,
) -> Iterator[Step]:
    """Process the pending files, first the photos, telling what was handled after each batch.

    Every batch is saved, so nothing is lost by pausing, closing the program or switching
    the computer off: only the batch in progress is done again.
    """
    stop = stop or threading.Event()
    pending = con.execute(
        """SELECT f.id, d.path, f.path, f.video, f.size FROM files f
           JOIN folders d ON d.id = f.folder_id AND d.active
           WHERE f.state = ? ORDER BY f.video, d.id, f.path LIMIT ?""",
        (PENDING, -1 if limit is None else limit),
    ).fetchall()
    known = dict(
        con.execute(
            "SELECT hash, id FROM photos WHERE hash IS NOT NULL"
            " AND id NOT IN (SELECT photo_id FROM files WHERE state = ?)", (KNOWN,)
        )
    )  # fmt: skip
    photos = [(row[0], Path(row[1], row[2])) for row in pending if not row[3]]
    videos = [([(row[0], Path(row[1], row[2]))], row[4] or 0) for row in pending if row[3]]
    waiting = deque([(photos[i : i + CHUNK], 0) for i in range(0, len(photos), CHUNK)] + videos)
    later: list[tuple[list, int]] = []
    reader, jump = Reader(stop), JUMP
    # The names of what a file had before, as it may be now in another one: two were exchanged, or
    # the original was kept with another name
    named: dict[bytes, list[tuple]] = {}

    with ThreadPoolExecutor(4) as pool:

        def begin() -> list:
            files = waiting[0][0] if waiting else []
            return [pool.submit(load, engine, path, known, reader) for _, path in files]

        ahead = begin()
        while waiting:
            files, video_bytes = waiting.popleft()
            try:
                loaded = [task.result() for task in ahead]
                if reader.trouble.is_set():
                    # Jump further each time, until the disk can be read again
                    reader.trouble.clear()
                    left = [f for f, i in zip(files, loaded, strict=True) if isinstance(i, Later)]
                    if left:
                        later.append((left, 0))
                    files = [file for file in files if file not in left]
                    loaded = [item for item in loaded if not isinstance(item, Later)]
                    for _ in range(jump):
                        if waiting and not waiting[0][1]:
                            later.append(waiting.popleft())
                    jump = min(2 * jump, 64)
                else:
                    jump = JUMP
                if not waiting:
                    waiting.extend(later)
                    later.clear()
                # The next files are read while these are being recognised
                ahead = begin()
                seen = [item and look_at(engine, looker, item, stop) for item in loaded]
            except Stopped:
                return
            stored, again, edited = [], [], []
            with con:
                for (file, path), item, found in zip(files, loaded, seen, strict=True):
                    if item is None:
                        state = UNREADABLE if _is_damaged(path) else PENDING
                        con.execute("UPDATE files SET state = ? WHERE id = ?", (state, file))
                        continue
                    if item.hash not in known and not item.thumb:
                        again.append((file, path))  # it was known, but that photo has changed
                        continue
                    old, before = con.execute(
                        "SELECT p.id, p.hash FROM files f JOIN photos p ON p.id = f.photo_id"
                        " WHERE f.id = ?", (file,),
                    ).fetchone()  # fmt: skip
                    names = _read_named(con, old) if before and before != item.hash else []
                    if item.hash in known:
                        link_file(con, file, known[item.hash])
                    else:
                        photo, faces = store_photo(con, file, item, found)
                        _name_again(con, photo, named.pop(item.hash, []))
                        known[item.hash] = photo
                        stored.append((photo, item.thumb, faces, found.portraits))
                        if before != item.hash:
                            edited.append(photo)
                    if (
                        before
                        and before != item.hash
                        and not con.execute(
                            "SELECT 1 FROM photos WHERE id = ? AND hash = ?", (old, before)
                        ).fetchone()
                    ):
                        known.pop(before, None)
                        named[before] = names
            if again:
                waiting.append((again, 0))
                if len(waiting) == 1:
                    ahead = begin()
            for photo in edited:
                media.forget(photo)
            for photo, thumb, faces, portraits in stored:
                media.save("thumb", photo, thumb)
                for face, portrait in zip(faces, portraits, strict=True):
                    media.save("face", face, portrait)
            yield Step(len(files), video_bytes, sum(len(batch) for batch, _ in later))
