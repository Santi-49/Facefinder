"""The log: what is written, for how long it is kept, and what would be lost without it."""

import ctypes
import faulthandler
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path
from types import TracebackType

log = logging.getLogger(__name__)

NAME = "facefinder.log"
CRASHES = "crash.log"  # what ends the program at once, which cannot be written in the other one
LARGEST = 2_000_000  # bytes of each file
OLDER = 3  # files, besides the one that is being written
SAME = 5  # times that the same thing is written...
WITHIN = 600  # ...in these seconds
NOTE_EVERY = 1800  # seconds between two notes of what it takes from the computer


class Repeated(logging.Filter):
    """Stops what is said again and again, as a missing disk would fill the log with itself."""

    def __init__(self) -> None:
        super().__init__()
        self._seen: dict[tuple, list[float]] = {}  # since when, how many times
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        """Let only the first ones pass, and tell later how many there were."""
        error = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ""
        what, now = (record.name, str(record.msg), error), time.monotonic()
        if record.levelno < logging.WARNING:  # not an error: another one says something else
            what = (record.name, record.getMessage(), error)
        with self._lock:
            since, times = self._seen.get(what, (now, 0))
            left_out = 0
            if now - since > WITHIN:
                left_out, since, times = max(0, times - SAME), now, 0
            if len(self._seen) > 1000:
                self._seen.clear()
            self._seen[what] = [since, times + 1]
        if left_out:
            record.msg, record.args = f"{record.getMessage()} (and {left_out} more like it)", ()
        return times < SAME


def keep(folder: Path) -> None:
    """Write what happens to a file, as usually there is no console to see it in."""
    folder.mkdir(parents=True, exist_ok=True)
    # To append, as the web server closes the file and only this mode opens it again
    file = logging.handlers.RotatingFileHandler(
        folder / NAME, "a", LARGEST, OLDER, encoding="utf-8", errors="replace"
    )
    file.addFilter(Repeated())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[file],
        force=True,
    )
    for noisy in ("httpx", "httpx2", "httpcore", "PIL", "watchfiles"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.captureWarnings(True)
    if sys.stdout is None:  # some libraries expect to be able to write to it
        sys.stdout = sys.stderr = open(os.devnull, "w")  # noqa: SIM115
    sys.excepthook = _lost
    threading.excepthook = lambda told: _lost(
        told.exc_type, told.exc_value, told.exc_traceback, told.thread
    )
    crashes = folder / CRASHES
    large = crashes.exists() and crashes.stat().st_size > LARGEST
    faulthandler.enable(open(crashes, "w" if large else "a", encoding="utf-8"))  # noqa: SIM115


def _lost(
    kind: type[BaseException],
    error: BaseException | None,
    trace: TracebackType | None,
    thread: threading.Thread | None = None,
) -> None:
    """Write an error that nobody expected, which would only go to a console."""
    if issubclass(kind, (KeyboardInterrupt, SystemExit)):
        return
    where = f"in {thread.name}" if thread else "outside of everything"
    log.error("Nobody expected this, %s", where, exc_info=(kind, error, trace))


def list_files(folder: Path) -> list[Path]:
    """Return the files of the log, the newest first."""
    names = [NAME, *(f"{NAME}.{n}" for n in range(1, OLDER + 1)), CRASHES]
    return [folder / name for name in names if (folder / name).is_file()]


class _Memory(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [
        (name, ctypes.c_size_t)
        for name in ("peak", "now", "_1", "_2", "_3", "_4", "pages", "peak_pages")
    ]


def memory() -> int:
    """Return the MB of memory that the program has now."""
    if sys.platform != "win32":
        try:
            return int(Path("/proc/self/statm").read_text().split()[1]) * 4096 // 1_000_000
        except OSError:
            return 0
    kernel, found = ctypes.windll.kernel32, _Memory()
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    kernel.K32GetProcessMemoryInfo(
        kernel.GetCurrentProcess(), ctypes.byref(found), ctypes.sizeof(found)
    )
    return found.now // 1_000_000


class Use:
    """Notes from time to time what the program takes from the computer."""

    def __init__(self) -> None:
        self._at, self._work = time.monotonic(), time.process_time()

    def note(self, doing: str) -> None:
        """Write the memory, and the share of one core used since the last time."""
        now, work = time.monotonic(), time.process_time()
        share = (work - self._work) / max(now - self._at, 1) * 100
        self._at, self._work = now, work
        log.info("Memory %d MB, processor %.1f %% of a core. %s", memory(), share, doing)
