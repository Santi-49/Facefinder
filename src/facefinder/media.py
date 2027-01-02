"""Small copies of photos and faces, kept on the system drive so that browsing is instant."""

import contextlib
import logging
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np
from av import FFmpegError
from PIL import Image

from . import db
from .arriving import Arriving, Piece
from .drives import is_left, is_there
from .engine import decode
from .video import frame_at, is_video, lost_shape, make_film, plays_anywhere, read_info

log = logging.getLogger(__name__)

THUMB_SIDE = 320  # shortest side of a thumbnail
FACE_SIDE = 200
PREVIEW_SIDE = 2000  # longest side of an enlarged photo
MARGIN = 0.35
GREY = 128  # beyond the edge of the photo
MOST_FILMS = 100  # copies of videos that the window cannot play


def to_jpeg(image: np.ndarray, quality: int = 80) -> bytes:
    """Compress an image."""
    return cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


def shrink(image: np.ndarray, scale: float) -> np.ndarray:
    """Resize an image, never enlarging it."""
    if scale >= 1:
        return image
    return cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


def thumbnail(image: np.ndarray) -> bytes:
    """Return a small JPEG of a photo."""
    return to_jpeg(shrink(image, THUMB_SIDE / min(image.shape[:2])))


def face_crop(image: np.ndarray, box: tuple[int, int, int, int]) -> bytes:
    """Return a square JPEG around a face, with grey where the photo ends."""
    x, y, w, h = box
    side = max(2, int(max(w, h) * (1 + 2 * MARGIN)))
    left, top = x + w // 2 - side // 2, y + h // 2 - side // 2
    square = np.full((side, side, 3), GREY, np.uint8)
    y1, y2 = max(0, top), min(image.shape[0], top + side)
    x1, x2 = max(0, left), min(image.shape[1], left + side)
    if y2 > y1 and x2 > x1:
        square[y1 - top : y2 - top, x1 - left : x2 - left] = image[y1:y2, x1:x2]
    return to_jpeg(shrink(square, FACE_SIDE / side))


class Media:
    """Serves the small copies, making them the first time they are needed."""

    def __init__(self, database: Path, cache: Path) -> None:
        self._database = database
        self._cache = cache
        self._disk = threading.Semaphore(2)  # more readers only make a hard disk slower
        self._unreadable: set[int] = set()
        # Brings a copy of what only another computer of the house has: see share.py
        # The file of a photo in a disk that is here, whichever computer put it there: see disks.py
        self.beside: Callable[[int], Path | None] = lambda photo: None
        self.away: Callable[..., bytes | None] = lambda kind, item, to=None: None
        self.piece: Callable[[int, int], Piece | None] = lambda item, at: None
        self.converting: set[int] = set()  # the videos that are being copied
        self.arriving: dict[int, Arriving] = {}  # the video that is being brought

    def path(self, kind: str, item: int) -> Path:
        """Return where a copy lives. kind is 'thumb', 'face' or 'preview'."""
        return self._cache / kind / str(item // 1000) / f"{item}.jpg"

    def list_kept(self, kind: str) -> set[int]:
        """Return those that have a copy of a kind here, that can be seen without their disk."""
        names = (path.stem for path in (self._cache / kind).glob("*/*.*"))
        return {int(name) for name in names if name.isdecimal()}

    def save(self, kind: str, item: int, data: bytes) -> Path:
        """Store a copy."""
        path = self.path(kind, item)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(f".{threading.get_ident()}")
        partial.write_bytes(data)
        try:
            partial.replace(path)  # never half a copy, even if the computer is switched off
        except PermissionError:  # Windows, while somebody is reading the one that there was
            partial.unlink(missing_ok=True)
            if not path.exists():
                raise
        return path

    def forget(self, photo: int) -> None:
        """Delete the large copies of a photo that was edited, which are made when needed."""
        self._unreadable.discard(photo)
        for kind in ("preview", "disk", "clip", "film"):
            place = self.path(kind, photo).parent
            for old in (*place.glob(f"{photo}.*"), *place.glob(f"{photo}-*")):
                try:
                    old.unlink(missing_ok=True)
                except OSError as error:  # Windows, while somebody is looking at it
                    log.info("Still in use: %s", error)

    def get(self, kind: str, item: int, hurry: bool = False) -> Path | None:
        """Return a copy, or None if the photo cannot be read.

        In a hurry it does not wait for the others that are reading the disk.
        """
        path = self.path(kind, item)
        if not path.exists():
            self._create(kind, item, hurry)
        return path if path.exists() else None

    def original(self, photo: int) -> Path | None:
        """Return the file of a photo or video, if its drive is connected."""
        con = sqlite3.connect(self._database)
        try:
            found = next((file for file in db.files_of(con, photo) if is_there(file)), None)
        finally:
            con.close()
        return found or self.beside(photo)

    def film(self, video: int, going: Callable[[float], bool], fails: bool = False) -> Path | None:
        """Return a file of a video that the window can play, making a copy if needed.

        See make_film. It is None if it was stopped or the video cannot be read. If the window has
        tried and it fails, as some part of it is damaged, it needs a copy too.
        """
        done = 0.0  # when it has to be brought first, that is half of the wait

        def bringing(share: float) -> bool:
            nonlocal done
            done = 0.5
            return going(share / 2)

        copy = self.path("film", video).with_suffix(".mp4")
        kept = copy if copy.exists() else None
        if kept and not lost_shape(kept, self.path("thumb", video)):
            return kept
        source = self.original(video)
        if source is None:
            source, is_coming = self._receive(video, bringing, fails)
            if source is None or is_coming:  # it is seen while it comes
                return source or kept
        partial = copy.with_suffix(f".{threading.get_ident()}")
        try:
            if not fails and plays_anywhere(source):
                return source
            copy.parent.mkdir(parents=True, exist_ok=True)
            self.converting.add(video)
            if not make_film(source, partial, lambda s: going(done + s * (1 - done))):
                return kept
            partial.replace(copy)
        except (OSError, ValueError, LookupError, FFmpegError) as error:  # or has no picture
            log.warning("Cannot copy %s: %s", source, error)
            return kept
        finally:
            self.converting.discard(video)
            partial.unlink(missing_ok=True)
        films = [*copy.parents[1].rglob("*.mp4"), *copy.parents[1].rglob("*-casa.*")]
        films = sorted(set(films), key=lambda path: path.stat().st_mtime)
        for old in films[:-MOST_FILMS]:
            old.unlink(missing_ok=True)
        return copy

    def _receive(
        self, video: int, going: Callable[[float], bool], whole: bool
    ) -> tuple[Path | None, bool]:
        """Bring a video that only another computer has.

        Return also whether it is still coming, if it can already be seen.
        """
        name = self.name_arrived(video)
        if not name or name.exists():
            return name, False
        coming = self.arriving.get(video)
        if not coming:
            first = self.piece(video, 0)
            if not first:
                return self._bring_film(video, name), False  # an older version gives it whole
            for one in list(self.arriving):
                self.arriving.pop(one).forget()
            coming = Arriving(name, first, lambda at: self.piece(video, at))
            self.arriving[video] = coming
        coming.look()
        if coming.plays and not whole:
            coming.follow()
            return name, not coming.is_whole
        return (name if coming.fill(going) else None), False

    def name_arrived(self, video: int) -> Path | None:
        """Return where the video of another computer is kept, once it is here."""
        con = sqlite3.connect(self._database)
        try:
            row = con.execute("SELECT path FROM files WHERE photo_id = ?", (video,)).fetchone()
        finally:
            con.close()
        if not row:
            return None
        return self.path("film", video).with_name(f"{video}-casa{Path(row[0]).suffix.lower()}")

    def _bring_film(self, video: int, copy: Path) -> Path | None:
        copy.parent.mkdir(parents=True, exist_ok=True)
        partial = copy.with_suffix(f".{threading.get_ident()}")
        try:
            if self.away("file", video, partial) is None:
                return None
            partial.replace(copy)
        finally:
            partial.unlink(missing_ok=True)
        return copy

    def size(self, file: Path) -> tuple[int, int]:
        """Return the width and height of a photo as it is meant to be seen."""
        if is_left(file):
            raise FileNotFoundError(file)
        with Image.open(file) as image:
            turned = image.getexif().get(274, 1) >= 5  # the camera was held upright
            return image.size[::-1] if turned else image.size

    def _create(self, kind: str, item: int, hurry: bool = False) -> None:
        con = sqlite3.connect(self._database)
        try:
            photo = item
            if kind == "face":
                row = con.execute("SELECT photo_id FROM faces WHERE id = ?", (item,)).fetchone()
                photo = row and row[0]
            files = db.files_of(con, photo) if photo not in self._unreadable else []
            faces = con.execute(
                "SELECT id, second, x, y, w, h FROM faces WHERE photo_id = ? AND w > 0", (photo,)
            ).fetchall()
        finally:
            con.close()
        near = self.beside(photo) if photo and photo not in self._unreadable else None
        files += [near] if near else []
        if not files:
            if photo and photo not in self._unreadable and (data := self.away(kind, item)):
                self.save(kind, item, data)
            return
        with contextlib.nullcontext() if hurry else self._disk:
            if self.path(kind, item).exists():  # made while waiting
                return
            file = next((file for file in files if is_there(file)), None)
            if file is None:  # the drive may be connected later on, or another computer has it
                if data := self.away(kind, item):
                    self.save(kind, item, data)
                return
            try:
                if is_video(file):
                    self._from_video(file, photo, faces)
                    return
                image = decode(file.read_bytes())
            except (OSError, ValueError, FFmpegError) as error:
                log.warning("Cannot read %s: %s", file, error)
                self._unreadable.add(photo)
                return
        if kind == "preview":
            scale = PREVIEW_SIDE / max(image.shape[:2])
            self.save("preview", photo, to_jpeg(shrink(image, scale), 88))
        # One read of the photo is enough for its thumbnail and all its faces
        self.save("thumb", photo, thumbnail(image))
        for face, _, *box in faces:
            self.save("face", face, face_crop(image, box))

    def _from_video(self, file: Path, video: int, faces: list[tuple]) -> None:
        self.save("thumb", video, thumbnail(frame_at(file, read_info(file).duration / 2)))
        for face, second, *box in faces:
            self.save("face", face, face_crop(frame_at(file, second or 0), box))
