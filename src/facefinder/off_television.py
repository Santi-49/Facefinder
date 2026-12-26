"""Photos that are not wanted on the television, marked where the photos are looked at.

It is the same list as «Fotos que quitaste» of the screensaver.
"""

import json
import sqlite3

from nicegui import run, ui

from . import db
from .shell import Library, count, tell


def find(con: sqlite3.Connection) -> set[int]:
    """Return the photos that are not shown, and those almost equal to them."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'unwanted'").fetchone():
        return set()  # the screensaver has never been used
    rows = con.execute(
        """SELECT photo_id FROM unwanted UNION SELECT id FROM photos WHERE stack IN (
             SELECT p.stack FROM photos p JOIN unwanted u ON u.photo_id = p.id)"""
    )
    return {photo for (photo,) in rows}


def text(lib: Library, photos: list[int]) -> str:
    """Return what the button does with them."""
    out = set(photos) <= find(lib.con)
    return "Volver a sacar en la tele" if out else "No sacar en la tele"


async def turn(lib: Library, photos: list[int]) -> None:
    """Take some photos out of the television or, if they all were out, put them back."""
    if photos and lib.saver:
        await _set(lib, photos, not set(photos) <= find(lib.con))


async def _set(lib: Library, photos: list[int], out: bool) -> None:
    client = ui.context.client
    before = find(lib.con)
    photos = [photo for photo in photos if (photo in before) != out]

    def change() -> None:
        con = db.connect(lib.database)  # one of its own, as it works in another thread
        try:
            for photo in photos:
                # The mark may be in any of those almost equal
                for one in [photo] if out else db.copies(con, photo):
                    lib.saver.reject(one, out)
        finally:
            con.close()

    await run.io_bound(change)
    with client:
        ui.run_javascript(f"markOff({json.dumps(photos)}, {json.dumps(out)})")
        what = count(len(photos), "foto ya no sale", "fotos ya no salen")
        text = f"{what} en la tele. Aquí sigue todo igual." if out else (
            f"{count(len(photos), 'foto puede', 'fotos pueden')} volver a salir en la tele."
        )  # fmt: skip
        tell(text, "Deshacer", lambda: _undo(lib, photos, not out))


async def _undo(lib: Library, photos: list[int], out: bool) -> None:
    await _set(lib, photos, out)
