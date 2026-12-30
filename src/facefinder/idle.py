"""Look at the new photos while nobody uses the computer, and stop as soon as somebody does."""

import ctypes
import json
import sqlite3
import sys
from ctypes import wintypes

from . import db
from .processing import Processor

QUIET = 300  # seconds without touching anything until it begins
BACK = 15  # seconds since the last touch: with less, somebody is there
KEY = "alone"  # in the settings, whether the user wants it


class _LastInput(ctypes.Structure):
    _fields_ = (("size", wintypes.UINT), ("at", wintypes.DWORD))


class _Power(ctypes.Structure):
    _fields_ = (
        ("plugged", wintypes.BYTE), ("flag", wintypes.BYTE), ("left", wintypes.BYTE),
        ("saver", wintypes.BYTE), ("time", wintypes.DWORD), ("whole", wintypes.DWORD),
    )  # fmt: skip


def seconds_unused() -> float:
    """Return how long nobody has touched the keyboard or the mouse. Without Windows, nothing."""
    if sys.platform != "win32":
        return 0
    last = _LastInput(ctypes.sizeof(_LastInput))
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last)):
        return 0
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - last.at) & 0xFFFFFFFF) / 1000


def is_plugged() -> bool:
    """Tell whether it does not use the battery."""
    if sys.platform != "win32":
        return True
    power = _Power()
    return not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power)) or (
        power.plugged != 0
    )


def has_battery() -> bool:
    """Tell whether it is a laptop, which can be left without power, and has a lid."""
    if sys.platform != "win32":
        return False
    power = _Power()
    known = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power))
    return bool(known) and power.flag & 0xFF not in (128, 255)


def explain_awake() -> str:
    """Say why the computer stays on while it copies, so that nobody wonders."""
    if not is_plugged():
        return "Enchufa el ordenador, o puede suspenderse a medias."
    return "El ordenador no se suspende hasta que acabe. La pantalla sí se puede apagar."


def is_wanted(con: sqlite3.Connection) -> bool:
    """Tell whether the user lets it."""
    return bool(db.read_setting(con, KEY, True))


def set_wanted(con: sqlite3.Connection, wanted: bool) -> None:
    """Let it, or not."""
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (KEY, json.dumps(wanted)))


def look(work: Processor, con: sqlite3.Connection, can: bool = True) -> None:
    """Begin or stop, if it is the moment. It is asked every few seconds."""
    if work.running:
        if work.is_alone_here and (seconds_unused() < BACK or not is_plugged()):
            work.leave()
        return
    if not can or not work.counts[db.PENDING] or work.paused or work.error:
        return
    if seconds_unused() > QUIET and is_plugged() and is_wanted(con):
        work.start_alone()
