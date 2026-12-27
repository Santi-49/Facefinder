"""Copy photos and faces out to ordinary folders."""

import logging
import shutil
import sqlite3
from collections.abc import Callable, Iterable
from itertools import count
from pathlib import Path

import cv2

from .db import Photo
from .engine import decode
from .folders import clean_name

log = logging.getLogger(__name__)


def export_gallery(con: sqlite3.Connection, folder: Path) -> int:
    """Save the largest face of each person and year. Existing files are kept."""
    rows = con.execute(
        """SELECT n.name, p.year, p.folder, p.path, f.x, f.y, f.w, f.h, MAX(f.w)
           FROM faces f JOIN people n ON n.id = f.person_id JOIN album p ON p.id = f.photo_id
           WHERE f.source IN ('manual', 'reference')
           GROUP BY n.id, p.year ORDER BY n.name, p.year"""
    ).fetchall()
    saved = 0
    for name, year, root, path, x, y, w, h, _ in rows:
        target = folder / clean_name(name) / f"{year}.jpg"
        if target.exists():
            continue
        try:
            image = decode(Path(root, path).read_bytes())
        except (OSError, ValueError) as error:
            log.warning("Skipped %s: %s", path, error)
            continue
        margin = int(0.35 * h)
        crop = image[max(0, y - margin) : y + h + margin, max(0, x - margin) : x + w + margin]
        if not crop.size:
            continue
        crop = cv2.resize(crop, (240, int(240 * crop.shape[0] / crop.shape[1])))
        target.parent.mkdir(parents=True, exist_ok=True)
        cv2.imencode(".jpg", crop)[1].tofile(target)
        saved += 1
    return saved


def copied_name(photo: Photo) -> str:
    """Name a copy. The subfolders become part of it, so equal names do not clash."""
    return photo.path.replace("/", " - ")


def place_copy(photo: Photo, folder: Path) -> Path | None:
    """Return where to copy a photo without replacing anything, or None if it is there already."""
    first = folder / copied_name(photo)
    for number in count(1):
        place = first if number == 1 else first.with_stem(f"{first.stem} ({number})")
        if not place.exists():
            return place
        if place.stat().st_size == photo.size:
            return None


def copy_photos(
    photos: Iterable[Photo], folder: Path,
    bring: Callable[[str, int, Path], object] = lambda kind, photo, to: None,
) -> int:  # fmt: skip
    """Copy photos to one folder, bringing those of other computers. Return how many failed."""
    folder.mkdir(parents=True, exist_ok=True)
    failed = 0
    for photo in photos:
        try:
            if (place := place_copy(photo, folder)) and photo.is_away:
                partial = place.with_name(f"{place.name}.part")
                if bring("file", photo.id, partial) is None:
                    partial.unlink(missing_ok=True)
                    raise FileNotFoundError(photo.file)
                partial.rename(place)
            elif place:
                shutil.copy2(photo.file, place)
        except OSError as error:
            log.warning("Not copied %s: %s", photo.file, error)
            failed += 1
    return failed
