"""Open the program by itself when the computer is turned on."""

import os
import re
import sys
from pathlib import Path

from .config import FROZEN, ROOT


def _file() -> Path:
    folder = Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Startup")
    return folder / "Facefinder.cmd"


def is_on() -> bool:
    """Whether it opens by itself."""
    return _file().exists()


def folder() -> Path | None:
    """Return the folder of the program that opens by itself, if any does."""
    if "APPDATA" not in os.environ or not is_on():
        return None
    found = re.search(r'/d "(.+)"', _file().read_text(encoding="utf-8", errors="replace"))
    return Path(found[1]) if found else None


def set_on(on: bool) -> None:
    """Make it open by itself, or stop doing it."""
    if on:
        module = "" if FROZEN else "-m facefinder "
        order = f'@cd /d "{ROOT}"\n@start "" "{sys.executable}" {module}app\n'
        _file().write_text(order, encoding="utf-8")
    else:
        _file().unlink(missing_ok=True)
