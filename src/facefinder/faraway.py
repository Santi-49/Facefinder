"""What is not connected now, and how to say it so that nobody thinks that something is broken."""

import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from . import cloud
from .externals import External, find_only_in
from .share import Sharing

MOST = 3  # that are told one by one. All of them are in Biblioteca


@dataclass(frozen=True)
class Far:
    """A computer or a disk that has photos that are seen here, and that is not connected."""

    name: str
    photos: int
    is_disk: bool = False


def look(con: sqlite3.Connection, sharing: Sharing | None, disks: Iterable[External]) -> list[Far]:
    """Return what is not connected. Of the disks, only if some photos need them."""
    far = []
    if sharing:
        photos = Counter()
        for folder in cloud.list_house_folders(con):
            photos[folder.computer] += folder.photos
        far += [
            Far(pair["name"], photos[computer])
            for computer, pair in sharing.pairs().items()
            if sharing.is_off(computer)
        ]
    for disk in disks:
        if not disk.here and disk.folders:
            many = len(find_only_in(con, set(disk.folders)))
            far += [Far(disk.name, many, True)] if many else []
    return far


def _count(photos: int) -> str:
    return f"{photos:,} fotos".replace(",", ".") if photos != 1 else "1 foto"


def say(far: list[Far]) -> tuple[str, str]:
    """Return what is seen, in few words, and what is explained to whoever asks."""
    if not far:
        return "", ""
    far = sorted(far, key=lambda one: -one.photos)  # first those that are missed more
    first, end = far[0], "Lo demás funciona igual."
    if len(far) == 1:
        what = (
            f"{_count(first.photos)} en este disco. Conéctalo para verlas enteras."
            if first.is_disk
            else f"{_count(first.photos)} en ese ordenador. Para verlas, enciéndelo y abre"
            " Facefinder allí."
            if first.photos
            else "Para sincronizar, enciéndelo y abre Facefinder allí."
        )
        return f"{first.name} no está conectado", f"{what}\n{end}"
    lines = [one.name + (f": {_count(one.photos)}" if one.photos else "") for one in far[:MOST]]
    if rest := far[MOST:]:
        photos = sum(one.photos for one in rest)
        lines.append(f"Y {len(rest)} más" + (f": {_count(photos)}" if photos else ""))
    how = "Para verlas, conecta el disco o enciende el ordenador con Facefinder abierto."
    if all(one.is_disk for one in far):
        how = "Conecta el disco para verlas enteras."
    elif not any(one.is_disk for one in far):
        how = "Para verlas, enciende el ordenador y abre Facefinder allí."
    return f"{first.name} y {len(far) - 1} más, sin conectar", "\n".join([*lines, how, end])
