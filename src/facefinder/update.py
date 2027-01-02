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
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path

from .config import ROOT

log = logging.getLogger(__name__)

LATEST = "https://api.github.com/repos/Santi-49/Facefinder/releases/latest"
EVERY = 3 * 3600  # seconds between searches. There is a button to look at once
QUIET = 600  # seconds without using the program before it updates by itself
SOON = (15, 60, 300, 600)  # if it could not look, or it is not ready: each time a bit later
PIECE = 2 << 20
AT_ONCE = 8  # pieces
TRIES = 4  # of each one
CLOSING = 60  # seconds that the program may take to close. After that it is ended

_leaving = threading.Event()  # closing takes a while, and only one thing may open at the end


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
        partial = path.with_suffix(".part")
        folder.mkdir(parents=True, exist_ok=True)
        for old in (*folder.glob("*.exe"), *folder.glob("*.part"), *folder.glob("*.done")):
            if old.stem != partial.stem:
                old.unlink()
        _go_on(partial, asset, lambda done: going(name, done))
        if hashlib.sha256(partial.read_bytes()).hexdigest() != digest:
            partial.unlink()
            raise ValueError("the installer did not arrive whole")
        partial.replace(path)
        partial.with_suffix(".done").unlink(missing_ok=True)
    return name, path


def _go_on(partial: Path, asset: dict, going: Callable[[float], None]) -> None:
    """Download what is missing of a file, in several pieces at once.

    Some networks give little to each connection, but to all of them together much more. What has
    arrived is noted, so that if it is cut only the rest is asked for.
    """
    size, notes = asset["size"], partial.with_suffix(".done")
    done: set[int] = set()
    if partial.exists() and partial.stat().st_size == size and notes.exists():
        # Without power it may be left with anything inside. What is wrong is seen at the end
        done = {int(one) for one in notes.read_bytes().split() if one.isdigit()}
    else:
        with partial.open("wb") as target:
            target.truncate(size)
        notes.write_text("", "ascii")
    pieces = [begin for begin in range(0, size, PIECE) if begin not in done]
    writing = threading.Lock()

    def bring(begin: int) -> None:
        end = min(begin + PIECE, size)
        request = urllib.request.Request(asset["browser_download_url"])
        request.add_header("Range", f"bytes={begin}-{end - 1}")
        with urllib.request.urlopen(request, timeout=30) as answer:
            data = answer.read(PIECE + 1)
            if answer.status != 206 or len(data) != end - begin:
                raise ConnectionError(f"{len(data)} bytes of a piece of {end - begin}")
        with writing:
            with partial.open("r+b") as target:
                target.seek(begin)
                target.write(data)
            with notes.open("a", encoding="ascii") as listed:
                listed.write(f"{begin} ")
            done.add(begin)
            going(min(1.0, len(done) * PIECE / size))

    def insist(begin: int) -> None:
        for left in reversed(range(TRIES)):
            try:
                return bring(begin)
            except OSError:
                if not left:
                    raise
                time.sleep(1)

    with ThreadPoolExecutor(AT_ONCE) as pool:
        waiting = [pool.submit(insist, begin) for begin in pieces]
        try:
            for one in waiting:
                one.result()
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise


def _moment(at: float) -> str:
    """Write when something happened: 'hoy a las 10:32'."""
    then = datetime.fromtimestamp(at)
    days = (date.today() - then.date()).days
    day = {0: "hoy", 1: "ayer"}.get(days, f"el {then.day}/{then.month}")
    return f"{day} a las {then:%H:%M}"


class Updater:
    """Looks for a newer version from time to time, and leaves it ready to install."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._now = threading.Event()  # to look without waiting
        self.ready: tuple[str, Path] | None = None
        self.coming: tuple[str, float] | None = None  # the version and how much has arrived
        self.looking = True  # it does it as soon as it starts
        self.looked_at = 0.0  # when it could look for the last time
        self.failed = False
        self.soon = ""  # a version whose installer is not ready yet
        self.at_end = False  # whether the user has asked to install it as soon as it is here
        self.hidden = False  # whether the user has closed the notice
        self.waits_for: Callable[[], str] = lambda: ""  # what must not be cut: see shell.py
        self.used_at = time.monotonic()  # when the user did something for the last time

    def start(self) -> None:
        """Start looking, without stopping the program."""
        threading.Thread(target=self._watch, daemon=True).start()

    def look(self) -> None:
        """Look now."""
        self.looking, self.hidden = True, False
        self._now.set()

    @property
    def text(self) -> str:
        """Say what is happening, whatever it is."""
        if self.ready:
            if self.at_end and (doing := self.waits_for()):
                return f"La {self.ready[0]} se instalará sola cuando acabe {doing}."
            return f"La {self.ready[0]} está lista para instalar."
        if self.coming:
            end = " Se instalará al terminar." if self.at_end else ""
            return f"Descargando la {self.coming[0]}, {self.coming[1] * 100:.0f} %.{end}"
        if self.looking:
            return "Buscando una versión nueva…"
        if self.soon:
            return f"La {self.soon} se está preparando. Estará lista en unos minutos."
        if self.failed:
            last = f" La última vez, {_moment(self.looked_at)}." if self.looked_at else ""
            return f"No se ha podido comprobar. Hace falta internet, y se reintenta solo.{last}"
        return f"Es la última versión. Comprobado {_moment(self.looked_at)}."

    def _watch(self) -> None:
        tries = 0
        while not self.ready:
            self._now.clear()
            self.looking, self.failed, self.soon = True, False, ""
            try:
                self.ready = download_newer(self._folder, version("facefinder"), self._going)
                log.info("Newer version: %s", self.ready[0] if self.ready else "none")
            except ComingError as error:
                log.info("The installer of %s is not ready yet", error)
                self.soon = str(error)
            except Exception as error:  # there may be no internet, or half of it
                log.info("No updates: %r", error)
                self.failed = True
            if not self.failed:
                self.looked_at = time.time()
            self.looking, self.coming = False, None
            again = self.failed or bool(self.soon)
            if not self.ready:
                self._now.wait(SOON[min(tries, len(SOON) - 1)] if again else EVERY)
            tries = tries + 1 if again else 0

    def _going(self, name: str, done: float) -> None:
        self.coming = name, done

    def ask(self, leave: Callable[[], None]) -> None:
        """Install it now or, if something must not be cut, as soon as it ends."""
        self.at_end, self.hidden = True, False
        if not self.waits_for():
            self.install(leave)

    def may_install(self, busy: bool) -> bool:
        """Tell whether it can be installed without asking, as nobody is using the program."""
        if busy:  # it counts from when it ends
            self.used_at = max(self.used_at, time.monotonic() - QUIET + 60)
        return bool(self.ready) and not busy and time.monotonic() - self.used_at > QUIET

    def install(self, leave: Callable[[], None], hidden: bool = False) -> None:
        """Close the program and install the new version, which opens at the end as it was.

        Whoever calls it has to see before what the program is doing.
        """
        if not self.ready[1].exists():  # something has cleaned it: it has to come again
            self.ready = None
            self.start()
            return
        options = f'/SILENT /SUPPRESSMSGBOXES /NORESTART "/DIR={ROOT}"'
        if hidden:
            options += ' "/OPENS=app --hidden"'
        _leave_and_start(leave, str(self.ready[1]), options)


def restart(leave: Callable[[], None]) -> None:
    """Close the program and open it again."""
    _leave_and_start(leave, sys.executable, "app")


def _leave_and_start(leave: Callable[[], None], program: str, options: str) -> None:
    if _leaving.is_set():  # two installers at once leave the program without some of its files
        return
    _leaving.set()
    program, options = (text.replace("'", "''") for text in (program, options))
    order = (
        "$ErrorActionPreference = 'SilentlyContinue';"
        f" $open = Get-Process -Id {os.getpid()};"
        f" if ($open) {{ $open | Wait-Process -Timeout {CLOSING}; $open | Stop-Process -Force }};"
        f" Start-Process '{program}' '{options}'"
    )
    subprocess.Popen(
        ["powershell", "-NoProfile", "-Command", order],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        # Else the .exe would take itself for a part of the one that is closing
        env=os.environ | {"PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )
    leave()
