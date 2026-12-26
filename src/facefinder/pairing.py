"""Pair this computer with another one of the house, from any page."""

import secrets
from collections.abc import Callable

from nicegui import run, ui

from .nearby import Computer
from .shell import Library, ask_shared, tell


async def pair_with(lib: Library, other: Computer, wait: Callable[[str], None]) -> bool:
    """Share everything with another computer, once somebody there accepts it.

    wait is called with the number that is seen in both while it waits, and with nothing at the end.
    """
    here = ui.context.client  # as the button that was pressed may be drawn again
    if not await ask_shared(lib, begins=not other.house):
        return False
    code = f"{secrets.randbelow(9000) + 1000}"
    wait(code)
    try:
        key = await run.io_bound(lib.nearby.join, other, code)
    except (OSError, ValueError, KeyError):
        key = None
    if key:
        await run.io_bound(lib.sharing.keep, other.id, other.name, other.ip, key, other.port)
        lib.answer_others()
        if lib.work.running:  # it goes on with only what nobody has processed
            lib.work.restart()
    with here:
        wait("")
        if key:
            tell(f"Emparejado con {other.name}. A partir de ahora va solo.")
        elif key == "":
            tell(f"Actualiza Facefinder en {other.name} y vuelve a probar.")
        else:
            tell(f"{other.name} no lo ha aceptado.")
    return bool(key)
