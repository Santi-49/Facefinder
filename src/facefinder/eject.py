"""The button that leaves a drive, so that the user can unplug it."""

from pathlib import Path

from nicegui import run

from . import drives
from .shell import Library, button, tell


def is_copying(lib: Library, path: Path) -> bool:
    """Tell whether something is being written in the drive. To cut it is for the user to say."""
    places = []
    if lib.copier and lib.copier.running:
        places.append(lib.copier.place)
    if lib.filler and lib.filler.running:
        places.append(lib.filler.disk)
    return any(place and place.anchor.upper() == path.anchor.upper() for place in places)


async def leave(lib: Library, path: Path) -> None:
    """Take out a drive, and say how it goes."""
    if not is_copying(lib, path):
        tell("Dejando de usar el disco…")
    tell(await take_out(lib, path))


async def take_out(lib: Library, path: Path) -> str:
    """Stop using a drive, and take it out if Windows wants. Return what to say."""
    if is_copying(lib, path):
        return "Se está copiando en ese disco. Pulsa «Parar» en la copia y vuelve a probar."
    drives.leave(path)
    await run.io_bound(lib.work.let_go)
    out = await run.io_bound(drives.eject, path)
    lib.work.look_again()  # what there is in the others
    if out:
        return "Ya puedes desconectar el disco."
    return (
        "Facefinder ya no usa ese disco. Expúlsalo desde Windows, en la barra de abajo. Si no te"
        " deja, lo está usando otro programa."
    )


def eject_button(lib: Library, path: Path, after=lambda: None) -> None:
    """Offer to unplug the drive where something is, if it can be."""

    async def go() -> None:
        await leave(lib, path)
        after()

    if drives.is_external(path):
        button("Expulsar el disco", go, "plain")
