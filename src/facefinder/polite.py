"""Leave the computer to whoever is using it, while the program works hard.

Everything of the program goes behind the rest of what is open, except what answers the pages and
the television.
"""

import ctypes
import logging
import sys

log = logging.getLogger(__name__)

NORMAL, BEHIND = 0x20, 0x4000  # what SetPriorityClass calls them
AHEAD = 1  # one step before the other threads of the program


def _set(process: int, how: int) -> None:
    kernel = ctypes.WinDLL("kernel32")
    kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    if not kernel.SetPriorityClass(process, how):
        log.info("The priority could not be changed")


def step_back(back: bool) -> None:
    """Go behind the other programs, or stop doing it."""
    if sys.platform == "win32":
        _set(-1, BEHIND if back else NORMAL)  # -1 is this process


def lead() -> None:
    """Put this thread before the others of the program, as somebody waits for what it does."""
    if sys.platform == "win32":
        kernel = ctypes.WinDLL("kernel32")
        kernel.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        kernel.SetThreadPriority(-2, AHEAD)  # -2 is this thread


def release(process: int) -> None:
    """Give a program that this one opens the usual priority, and not that of this one."""
    if sys.platform == "win32":
        _set(process, NORMAL)
