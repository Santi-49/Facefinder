"""Update the installed program from its releases in GitHub."""

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path

from .config import ROOT

log = logging.getLogger(__name__)

LATEST = "https://api.github.com/repos/Santi-49/Facefinder/releases/latest"
EVERY = 6 * 3600  # seconds


def _numbers(name: str) -> tuple[int, ...]:
    return tuple(map(int, re.findall(r"\d+", name)[:3]))


def download_newer(folder: Path, current: str) -> tuple[str, Path] | None:
    """Download the installer of a newer release. Return its version and where it is, or None."""
    with urllib.request.urlopen(LATEST, timeout=30) as answer:
        release = json.load(answer)
    name = release["tag_name"].removeprefix("v")
    if _numbers(name) <= _numbers(current):
        return None
    asset = next((a for a in release["assets"] if a["name"].endswith(".exe")), None)
    if not asset:  # it is still being built
        return None
    path = folder / f"Facefinder-Setup-{name}.exe"
    digest = asset["digest"].removeprefix("sha256:")
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        folder.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(asset["browser_download_url"], timeout=60) as answer:
            data = answer.read()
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
        self.ready: tuple[str, Path] | None = None
        self.told = False  # whether the user knows

    def start(self) -> None:
        """Start looking, without stopping the program."""
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        while not self.ready:
            try:
                self.ready = download_newer(self._folder, version("facefinder"))
            except (OSError, ValueError, KeyError) as error:  # there may be no internet
                log.info("No updates: %s", error)
            time.sleep(EVERY)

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
