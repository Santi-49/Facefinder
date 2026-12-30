"""Keep the computer from going to sleep by itself while the television needs its photos.

Only that: whoever closes the lid or presses the button still decides, and the screen goes off as
always. Windows forgets it when the program ends.
"""

import ctypes
import json
import logging
import sqlite3
import sys

from . import db

log = logging.getLogger(__name__)

KEY = "awake"  # in the settings, whether to do it on any day, and not only with guests
BEFORE = 3600  # seconds, for those who are expected
CONTINUOUS, SYSTEM = 0x80000000, 0x00000001  # what SetThreadExecutionState calls them


def is_wanted(con: sqlite3.Connection) -> bool:
    """Tell whether the user wants it whenever the television shows photos."""
    return bool(db.read_setting(con, KEY, False))


def set_wanted(con: sqlite3.Connection, wanted: bool) -> None:
    """Do it on any day, or only with guests."""
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (KEY, json.dumps(wanted)))


class Awake:
    """Asks Windows for it, always from the same thread: it only lasts as long as that one."""

    def __init__(self) -> None:
        self.on = False

    def set(self, on: bool) -> None:
        """Keep it awake, or let it sleep."""
        if on == self.on:
            return
        self.on = on
        log.info("The computer %s", "is kept awake" if on else "may sleep")
        if sys.platform == "win32":
            ask = ctypes.windll.kernel32.SetThreadExecutionState
            ask.argtypes = [ctypes.c_uint32]
            if not ask(CONTINUOUS | (SYSTEM if on else 0)):
                log.warning("Windows does not let it be kept awake")
