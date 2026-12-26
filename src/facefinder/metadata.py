"""Read when and where a photo or a video was taken."""

import re
from io import BytesIO

from PIL import Image

from .dates import without_impossible_day

Position = tuple[float, float] | None


def written_date(text: object) -> str | None:
    """Read the date from '2018:12:26 10:30:00' or '2018-12-26T10:30:00Z'."""
    match = re.match(r"((?:19|20)\d\d)[:-](0[1-9]|1[0-2])[:-](0[1-9]|[12]\d|3[01])", str(text))
    return without_impossible_day("-".join(match.groups())) if match else None


def valid(latitude: float, longitude: float) -> Position:
    """Return a position, unless it is one that cameras write when they do not know it."""
    known = abs(latitude) <= 90 and abs(longitude) <= 180 and (latitude or longitude)
    return (round(latitude, 6), round(longitude, 6)) if known else None


def _degrees(parts: tuple, reference: str) -> float:
    degrees, minutes, seconds = (float(part) for part in parts)
    value = degrees + minutes / 60 + seconds / 3600
    return -value if reference in ("S", "W") else value


def read_photo(data: bytes) -> tuple[str | None, Position]:
    """Return the date and the position saved in a photo."""
    try:
        with Image.open(BytesIO(data)) as image:
            exif = image.getexif()
            taken = written_date(exif.get_ifd(0x8769).get(36867) or exif.get(306))
            gps = exif.get_ifd(0x8825)
    except (OSError, ValueError, SyntaxError):
        return None, None
    try:
        position = valid(_degrees(gps[2], gps[1]), _degrees(gps[4], gps[3]))
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        position = None
    return taken, position


def read_turn(data: bytes) -> int:
    """Return how a photo says that it has to be turned: from 1, that is as it is, to 8."""
    try:
        with Image.open(BytesIO(data)) as image:
            turn = image.getexif().get(274, 1)
    except (OSError, ValueError, SyntaxError):
        return 1
    return turn if isinstance(turn, int) and 1 <= turn <= 8 else 1


def read_video(tags: dict[str, str]) -> tuple[str | None, Position]:
    """Return the date and the position in the tags of a video."""
    tags = {key.lower(): value for key, value in tags.items()}
    dates = ("com.apple.quicktime.creationdate", "creation_time", "date")
    taken = next((found for tag in dates if (found := written_date(tags.get(tag)))), None)
    place = tags.get("com.apple.quicktime.location.iso6709") or tags.get("location") or ""
    match = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", place)
    return taken, valid(float(match[1]), float(match[2])) if match else None
