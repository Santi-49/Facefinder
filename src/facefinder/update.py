"""Update the installed program from its releases in GitHub."""

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import urllib.request
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path

from .config import ROOT

log = logging.getLogger(__name__)

LATEST = "https://api.github.com/repos/Santi-49/Facefinder/releases/latest"
EVERY = 6 * 3600  # seconds
SOON = 10 * 60  # if it could not look, or it is not ready
PIECE = 1 << 20


class ComingError(ValueError):
    """There is a newer version, but its installer is still being made."""


def _numbers(name: str) -> tuple[int, ...]:
    return tuple(map(int, re.findall(r"\d+", name)[:3]))


def download_newer(
    folder: Path, current: str, going: Callable[[str, float], None] = lambda name, done: None
) -> tuple[str, Path] | None:
    """Download the installer of a newer release. Return its version and where it is, or None.

    It says which one and how much is done, from 0 to 1.
    """
    with urllib.request.urlopen(LATEST, timeout=30) as answer:
        release = json.load(answer)
    name = release["tag_name"].removeprefix("v")
    if _numbers(name) <= _numbers(current):
        return None
    asset = next((a for a in release["assets"] if a["name"].endswith(".exe")), None)
    if not asset:
        raise ComingError(name)
    path = folder / f"Facefinder-Setup-{name}.exe"
    digest = asset["digest"].removeprefix("sha256:")
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        folder.mkdir(parents=True, exist_ok=True)
        data = bytearray()
        with urllib.request.urlopen(asset["browser_download_url"], timeout=60) as answer:
            while piece := answer.read(PIECE):
                data += piece
                going(name, min(1.0, len(data) / asset["size"]))
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("the installer did not arrive whole")
        for old in folder.glob("*.exe"):
            old.unlink()
        path.write_bytes(data)
    return name, path


class Updater:
    """Looks for a newer version from time to time, and leaves it ready to install."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._now = threading.Event()  # to look without waiting
        self.ready: tuple[str, Path] | None = None
        self.coming: tuple[str, float] | None = None  # the version and how much has arrived
        self.looking = False
        self.failed = False
        self.soon = ""  # a version whose installer is not ready yet
        self.hidden = False  # whether the user has closed the notice

    def start(self) -> None:
        """Start looking, without stopping the program."""
        threading.Thread(target=self._watch, daemon=True).start()

    def look(self) -> None:
        """Look now."""
        self.looking, self.hidden = True, False
        self._now.set()

    def _watch(self) -> None:
        while not self.ready:
            self._now.clear()
            self.looking, self.failed, self.soon = True, False, ""
            try:
                self.ready = download_newer(self._folder, version("facefinder"), self._going)
                log.info("Newer version: %s", self.ready[0] if self.ready else "none")
            except ComingError as error:
                log.info("The installer of %s is not ready yet", error)
                self.soon = str(error)
            except (OSError, ValueError, KeyError) as error:  # there may be no internet
                log.info("No updates: %s", error)
                self.failed = True
            self.looking, self.coming = False, None
            if not self.ready:
                self._now.wait(SOON if self.failed or self.soon else EVERY)

    def _going(self, name: str, done: float) -> None:
        self.coming = name, done

    def install(self, leave: Callable[[], None]) -> None:
        """Close the program and install the new version, which opens at the end."""
        options = f'/SILENT /SUPPRESSMSGBOXES /NORESTART "/DIR={ROOT}"'
        _leave_and_start(leave, str(self.ready[1]), options)


def restart(leave: Callable[[], None]) -> None:
    """Close the program and open it again."""
    _leave_and_start(leave, sys.executable, "app")


def _leave_and_start(leave: Callable[[], None], program: str, options: str) -> None:
    program, options = (text.replace("'", "''") for text in (program, options))
    order = (
        f"Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue;"
        f" Start-Process '{program}' '{options}'"
    )
    subprocess.Popen(
        ["powershell", "-NoProfile", "-Command", order],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        # Else the .exe would take itself for a part of the one that is closing
        env=os.environ | {"PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )
    leave()
