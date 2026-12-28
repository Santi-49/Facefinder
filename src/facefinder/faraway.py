"""What is not connected now, and how to say it so that nobody thinks that something is broken."""

import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from . import cloud
from .externals import External, find_only_in
from .share import Sharing


@dataclass(frozen=True)
class Far:
    """A computer or a disk that has photos that are seen here, and that is not connected."""

    name: str
    photos: int
    is_disk: bool = False


def look(con: sqlite3.Connection, sharing: Sharing | None, disks: Iterable[External]) -> list[Far]:
    """Return what is not connected, and only if some photos need it."""
    far = []
    if sharing:
        photos = Counter()
        for folder in cloud.list_house_folders(con):
            photos[folder.computer] += folder.photos
        far += [
            Far(pair["name"], photos[computer])
            for computer, pair in sharing.pairs().items()
            if photos[computer] and sharing.is_off(computer)
        ]
    for disk in disks:
        if not disk.here and disk.folders:
            many = len(find_only_in(con, set(disk.folders)))
            far += [Far(disk.name, many, True)] if many else []
    return far


def say(far: list[Far]) -> tuple[str, str]:
    """Return what is seen, in few words, and what is explained to whoever asks."""
    if not far:
        return "", ""
    parts = []
    for one in far:
        many = f"{one.photos:,}".replace(",", ".")
        photos = f"{many} fotos" if one.photos > 1 else "1 foto"
        parts.append(
            f"{photos} están en el disco «{one.name}». Conéctalo para verlas enteras."
            if one.is_disk
            else f"{photos} están en {one.name}. Para verlas, enciéndelo y abre Facefinder allí."
        )
    text = f"{far[0].name} no está conectado"
    if len(far) > 1:
        text = f"{far[0].name} y {len(far) - 1} más, sin conectar"
    return text, "\n".join([*parts, "Lo demás funciona igual."])
