"""What is not connected now, and how to say it so that nobody thinks that something is broken."""

import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from . import cloud
from .externals import External, find_only_in
from .share import Sharing

MOST = 3  # that are told one by one. All of them are in Dispositivos


@dataclass(frozen=True)
class Far:
    """A computer or a disk that has photos that are seen here, and that is not connected."""

    name: str
    photos: int
    is_disk: bool = False


def look(con: sqlite3.Connection, sharing: Sharing | None, disks: Iterable[External]) -> list[Far]:
    """Return what is not connected. Of the disks, only if some photos need them."""
    far, photos = [], Counter()
    if sharing:
        place_of = sharing.place_of(con)
        for folder in cloud.list_house_folders(con):
            photos[place_of(folder.path)] += folder.photos
        far += [
            Far(pair["name"], photos[computer])
            for computer, pair in sharing.pairs().items()
            if sharing.is_off(computer)
        ]
    for disk in disks:
        if not disk.here and not (disk.uid and sharing and sharing.computer_with(disk.uid)):
            many = photos[disk.place] + len(find_only_in(con, set(disk.folders)))
            far += [Far(disk.name, many, True)] if many else []
    return far


def _count(photos: int) -> str:
    return f"{photos:,} fotos".replace(",", ".") if photos != 1 else "1 foto"


def list_near(sharing: Sharing | None) -> list[str]:
    """Return the names of the computers of the house that are connected."""
    pairs = sharing.pairs() if sharing else {}
    return [pair["name"] for computer, pair in pairs.items() if not sharing.is_off(computer)]


def _name(names: list[str]) -> str:
    rest = len(names) - MOST
    return ", ".join(names[:MOST]) + (f" y {rest} más" if rest > 0 else "")


def say(far: list[Far], near: Iterable[str] = ()) -> tuple[str, str]:
    """Return what is seen, in few words, and what is explained to whoever asks."""
    if not far:
        return "", ""
    far = sorted(far, key=lambda one: -one.photos)  # first those that are missed more
    if near := list(near):  # only two lines: how to connect them is known, or is in Dispositivos
        names = [one.name + (f" ({_count(one.photos)})" if one.photos else "") for one in far]
        on = "Conectado" if len(near) == 1 else "Conectados"
        return f"{on}: {_name(near)}", f"Sin conectar: {_name(names)}"
    first = far[0]
    if len(far) == 1:
        what = (
            f"{_count(first.photos)} en este disco. Conéctalo para verlas enteras."
            if first.is_disk
            else f"{_count(first.photos)} en ese ordenador. Para verlas, enciéndelo y abre"
            " Facefinder allí."
            if first.photos
            else "Abre Facefinder allí para sincronizar."
        )
        return f"{first.name} no está conectado", what
    lines = [one.name + (f": {_count(one.photos)}" if one.photos else "") for one in far[:MOST]]
    if rest := far[MOST:]:
        photos = sum(one.photos for one in rest)
        lines.append(f"Y {len(rest)} más" + (f": {_count(photos)}" if photos else ""))
    disks = sum(one.is_disk for one in far)
    computers = len(far) - disks
    if not disks:
        why = "verlas" if any(one.photos for one in far) else "sincronizar"
        how = f"Abre Facefinder allí para {why}."
    elif not computers:
        how = "Conéctalos para verlas enteras."
    else:
        how = "Conecta el disco o abre Facefinder allí."
    kinds = [(computers, "ordenador", "ordenadores"), (disks, "disco", "discos")]
    told = " y ".join(f"{many} {one if many == 1 else more}" for many, one, more in kinds if many)
    return f"{told} sin conectar", "\n".join([*lines, how])
