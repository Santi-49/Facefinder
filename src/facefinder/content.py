"""What is inside a file, to know a photo in any computer whatever its name or its folder is."""

import hashlib
from pathlib import Path

from . import video
from .metadata import read_turn

ALONE = {0x01, *range(0xD0, 0xD8)}  # marks of a JPEG that have no length


def hash_file(path: Path) -> tuple[bytes, str]:
    """Return what identifies a file, and what identifies only its picture, if it is a JPEG."""
    if video.is_video(path):
        return video.content_hash(path), ""
    data = path.read_bytes()
    return hashlib.sha256(data).digest(), hash_picture(data)


def hash_picture(data: bytes) -> str:
    """Identify the picture of a JPEG without its labels, or return nothing for other files.

    Windows and others write labels, dates or places inside, and the picture stays the same. How it
    has to be turned is one of those labels, but it changes where the faces are.
    """
    if not data.startswith(b"\xff\xd8"):
        return ""
    digest, at = hashlib.sha256(bytes([read_turn(data)])), 2
    while at + 4 <= len(data):
        mark = data[at + 1]
        if data[at] != 0xFF:
            return ""
        if mark in ALONE or mark == 0xFF:
            at += 1 if mark == 0xFF else 2
            continue
        if mark == 0xDA:  # from here on, the picture
            end = data.rfind(b"\xff\xd9")  # some add more after it
            digest.update(data[at : end if end > at else None])
            return digest.hexdigest()
        length = int.from_bytes(data[at + 2 : at + 4])
        if not (0xE0 <= mark <= 0xEF or mark == 0xFE):  # not the labels
            digest.update(data[at : at + 2 + length])
        at += 2 + length
    return ""
