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
    """Stop using a drive, and take it out if Windows wants."""
    if is_copying(lib, path):
        tell("Se está copiando en ese disco. Pulsa «Parar» en la copia y vuelve a probar.")
        return
    tell("Dejando de usar el disco…")
    drives.leave(path)
    await run.io_bound(lib.work.let_go)
    out = await run.io_bound(drives.eject, path)
    tell("Ya puedes desconectar el disco." if out else
         "Facefinder ya no usa ese disco. Expúlsalo desde Windows, en la barra de abajo. Si no te"
         " deja, lo está usando otro programa.")  # fmt: skip
    lib.work.look_again()  # what there is in the others


def eject_button(lib: Library, path: Path, after=lambda: None) -> None:
    """Offer to unplug the drive where something is, if it can be."""

    async def go() -> None:
        await leave(lib, path)
        after()

    if drives.is_external(path):
        button("Expulsar el disco", go, "plain")
