"""How the program begins and ends: with the computer, and when its window is closed."""

import contextlib
import os
import re
import sqlite3
import sys
from pathlib import Path

from .config import FROZEN, ROOT

KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "Facefinder"  # tools/installer.iss takes it away with the program
HIDDEN = "--hidden"  # without its window: see window.Keeper


def _file() -> Path:
    """Return where it was written before version 1.18."""
    folder = Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Startup")
    return folder / "Facefinder.cmd"


def _read() -> str:
    """Return the order that Windows runs, or nothing."""
    if sys.platform == "win32":
        import winreg

        with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
            return str(winreg.QueryValueEx(key, NAME)[0])
    with contextlib.suppress(OSError):
        return _file().read_text(encoding="utf-8", errors="replace")
    return ""


def _write(order: str) -> None:
    _file().unlink(missing_ok=True)
    if sys.platform != "win32":  # only to try it
        if order:
            _file().write_text(order, encoding="utf-8")
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as key:
        if order:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, order)
        else:
            with contextlib.suppress(OSError):
                winreg.DeleteValue(key, NAME)


def how() -> str:
    """Return how it opens by itself: hidden, window, or nothing if it does not."""
    order = _read()
    return "" if not order else "hidden" if HIDDEN in order else "window"


def folder() -> Path | None:
    """Return the folder of the program that opens by itself, if any does."""
    if "APPDATA" not in os.environ:
        return None
    order = _read()
    if found := re.search(r'/d "(.+?)"', order):
        return Path(found[1])
    found = re.match(r'"(.+)[\\/]Facefinder\.exe"', order)
    return Path(found[1]) if found else None


def set_on(how: str) -> None:
    """Make it open by itself, hidden or with its window, or stop doing it."""
    module = "" if FROZEN else "-m facefinder "
    order = f'"{sys.executable}" {module}app' + (f" {HIDDEN}" if how == "hidden" else "")
    if not FROZEN:  # it has to know where the program is
        order = f'cmd /c start "" /min /d "{ROOT}" {order}'
    _write(order if how else "")


def stays(con: sqlite3.Connection) -> bool:
    """Whether it goes on without its window when it is closed."""
    row = con.execute("SELECT value FROM settings WHERE key = 'stays'").fetchone()
    return row is None or bool(row[0])


def set_stays(con: sqlite3.Connection, on: bool) -> None:
    """Choose what closing the window does."""
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('stays', ?)", (int(on),))
