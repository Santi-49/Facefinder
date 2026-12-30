"""Goes on by itself with a backup that was left halfway, and repairs the one that there is.

It may be cut because the disk is unplugged, or the computer or the program are closed. If it was
the user who stopped it, it waits for them.
"""

import logging
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

from nicegui import run

from . import backup, choice, db, disk, externals, idle, remind
from .backup_page import LOOKING, SOON, Copier, copier_of
from .disk_page import Filler
from .shell import Library

log = logging.getLogger(__name__)

CALM = 30  # seconds since the program opens until it begins
AGAIN, MOST = 60, 3600  # seconds until it tries again: twice as many each time, up to an hour
CARE_EVERY = 60  # seconds between two looks at whether the disk is here, when nothing is halfway


def find_place(left: dict) -> Path | None:
    """Return where a copy that was left halfway is now, if its disk is here."""
    place, connected = Path(left["place"]), externals.list_connected()
    if left.get("disk"):  # it may have another letter, and another disk may have its own
        if left["disk"] not in connected:
            return None
        inside = PureWindowsPath(left["place"])
        place = Path(connected[left["disk"]][0], inside.relative_to(inside.anchor))
    return place if backup.find_copy(place) else None


def bring_up_to_date(lib: Library, place: Path, number: str = "") -> None:
    """Copy what is missing in a disk as soon as it is seen, also what is for the television."""
    television = None
    if lib.saver and (place / disk.OURS).is_dir():
        television = [0, lib.saver.disk_original]  # those of the copy take no room
    order = {"place": str(place), "disk": number, "television": television, "asked": time.time()}
    remind.note_left(lib.con, order)
    lib.paused = SOON


def see(
    lib: Library,
    place: Path,
    whole: bool = False,
    photos: list[int] | None = None,
    going: Callable[[int, int], None] = lambda done, total: None,
) -> backup.Plan:
    """See what is missing in a copy. It can take long."""
    con = db.connect(lib.database)
    try:
        near = lib.sharing.list_near() if lib.sharing else set()
        if photos is None:
            photos = choice.find_for_copy(con, choice.read_copy(con))
        return backup.look(con, place, photos=photos, whole=whole, near=near, going=going)
    finally:
        con.close()


class Resumer:
    """Looks every few seconds at whether there is something to go on with, and whether it can."""

    def __init__(self, lib: Library) -> None:
        self._lib = lib
        self._next = time.monotonic() + CALM
        self._wait, self._ended = AGAIN, 0
        self._asked = time.time()  # when the user wanted it for the last time
        self._care_at, self._cared = self._next, False

    async def look(self) -> None:
        """Go on with the copy, or repair it, if it is time."""
        copier = copier_of(self._lib)
        if self._lib.is_copying() or self._lib.exporting:
            self._lib.paused = ""
            return
        left = db.read_setting(self._lib.con, remind.LEFT, {})
        if not left:
            self._lib.paused = ""
            await self._care(copier)
            return
        if copier.ended != self._ended:
            self._ended = copier.ended
            if copier.failed:
                self._put_off(copier.done > copier.before)
        if left.get("stopped"):
            self._lib.paused = "La has parado. Sigue por donde iba."
            return
        if asked := left.get("asked", 0) > self._asked:
            self._asked, self._next, self._wait = left["asked"], 0, AGAIN
        place = await run.io_bound(find_place, left)
        if not place:
            self._wait, self._next = AGAIN, min(self._next, time.monotonic() + CALM)
            self._lib.paused = "Conecta el disco y sigue sola."
        elif not asked and not idle.is_plugged():
            self._lib.paused = "Enchufa el ordenador y sigue sola."
        elif time.monotonic() >= self._next:
            await self._go_on(copier, left, place)
        elif not self._lib.paused:
            self._lib.paused = "Sigue sola en un momento."

    def _put_off(self, went: bool = False) -> None:
        self._wait = AGAIN if went else min(2 * self._wait, MOST)
        self._next = time.monotonic() + self._wait

    def _tell(self, done: int, total: int) -> None:
        self._lib.paused = f"{LOOKING} {100 * done // max(1, total)} %"

    async def _go_on(self, copier: Copier, left: dict, place: Path) -> None:
        self._lib.paused = LOOKING
        try:
            plan = await run.io_bound(
                see, self._lib, place, left.get("whole", False), left.get("photos"), self._tell
            )
        except (backup.BackupError, OSError, sqlite3.Error) as error:
            log.warning("The backup cannot go on: %s", error)
            self._lib.paused = "No se puede leer el disco. Se vuelve a intentar solo."
            self._put_off()
            return
        # The user may have begun or left it meanwhile
        if self._lib.is_copying() or db.read_setting(self._lib.con, remind.LEFT, {}) != left:
            return
        if not plan.fits:
            self._lib.paused = "No cabe todo en el disco. Deja sitio y sigue sola."
            copier.give_up(self._lib.paused)
            self._ended = copier.ended
            self._put_off()
            return
        log.info("The backup goes on by itself: %d are missing", len(plan.missing))
        copier.after, television, lib = None, left.get("television"), self._lib
        if television and lib.saver:
            filler = lib.filler = lib.filler or Filler(lib.saver, lib.media)
            copier.after = lambda: filler.start(place, *television)
        copier.bring = self._lib.media.away
        copier.copy(plan, not left.get("photos"), left | {"place": str(place)}, alone=True)
        self._lib.paused = ""

    async def _care(self, copier: Copier) -> None:
        """Repair what is not well in the copy, once each time that its disk is plugged in."""
        if time.monotonic() < self._care_at:
            return
        self._care_at = time.monotonic() + CARE_EVERY
        found = await run.io_bound(self._see_problems)
        if found and found.problems and not self._lib.is_copying():
            log.info("The backup is repaired by itself: %d are not well", len(found.problems))
            copier.mend(found)

    def _see_problems(self) -> backup.Check | None:
        con = db.connect(self._lib.database)
        try:
            place = db.read_setting(con, remind.BACKUP, {}).get("place")
            folder = backup.find_copy(Path(place)) if place else None
            if not folder or self._cared:
                self._cared = bool(folder)
                return None
            self._cared = True
            found = backup.check(con, folder)
            kinds = backup.MISSING, backup.DAMAGED  # what somebody has changed is for them to say
            found.problems = [one for one in found.fixable if one.kind in kinds]
            return found
        except (backup.BackupError, OSError, sqlite3.Error) as error:
            log.warning("The backup could not be looked at: %s", error)
            return None
        finally:
            con.close()
