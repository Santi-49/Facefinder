"""How long the program takes to open, step by step, and whether it closed well the last time."""

import ctypes
import json
import logging
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

NAME = "starts.json"
KEPT = 60
# In the order in which they come, and what each one waits for
STEPS = {
    "program": "Windows carga el programa y sus librerías",
    "database": "se abren los datos",
    "copy": "se guarda la copia diaria de los datos",
    "prepared": "se prepara todo lo demás",
    "ready": "el programa ya responde",
    "bar": "la ventana ya está en la pantalla",
    "photos": "se ven las fotos",
}


def _began() -> float:
    """Return when Windows started this process, before any line of ours."""
    try:
        if sys.platform == "win32":
            times = [ctypes.c_ulonglong() for _ in range(4)]
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] * 5
            if kernel.GetProcessTimes(kernel.GetCurrentProcess(), *map(ctypes.byref, times)):
                return times[0].value / 10_000_000 - 11_644_473_600  # it counts from 1601
        ticks = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        return time.time() - float(Path("/proc/uptime").read_text().split()[0]) + ticks / 100
    except (OSError, ValueError, IndexError):
        return time.time()


def _computer_on() -> float:
    """Return for how many seconds the computer has been on: just after that, all is slower."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        return ctypes.windll.kernel32.GetTickCount64() / 1000
    return time.monotonic()


def read(folder: Path) -> list[dict]:
    """Return the last times that it was opened, the newest last."""
    try:
        found = json.loads((folder / NAME).read_text("utf-8"))
        return [one for one in found if isinstance(one, dict) and isinstance(one["steps"], dict)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


class Start:
    """This time."""

    def __init__(self, folder: Path, version: str, hidden: bool = False) -> None:
        self._folder, self._lock, self._began = folder, threading.Lock(), _began()
        self._earlier = read(folder)[-KEPT + 1 :]
        self.hidden = hidden
        self.told = {
            "when": datetime.fromtimestamp(self._began).isoformat(" ", "seconds"),
            "version": version,
            "hidden": hidden,
            "computer_on": round(_computer_on() - (time.time() - self._began)),
            "steps": {},
            "closed": False,
        }
        log.info("===== Facefinder %s opens%s", version, ", without a window" if hidden else "")
        if self._earlier and not self._earlier[-1].get("closed"):
            log.warning("The last time it did not close by itself: it failed, or was cut")

    def reach(self, step: str) -> None:
        """Note that a step is done, only the first time."""
        with self._lock:
            if step in self.told["steps"]:
                return
            seconds = self.told["steps"][step] = round(max(0, time.time() - self._began), 2)
            self._write()
        log.info("%s: %.2f s after being opened", step, seconds)

    def close(self) -> None:
        """Note that it ends because it was asked to."""
        with self._lock:
            self.told["closed"] = True
            self._write()
        log.info("===== It closes")

    def _write(self) -> None:
        part = self._folder / f"{NAME}.part"
        try:
            part.write_text(json.dumps([*self._earlier, self.told], indent=1), "utf-8")
            part.replace(self._folder / NAME)
        except OSError as error:
            log.info("The time that it takes to open could not be written: %s", error)
