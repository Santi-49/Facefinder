"""Questions about a drive that may be damaged, and leaving one so that it can be unplugged.

When a drive is not connected, Python answers no. When it is failing, Windows gives an error even
if it is only asked whether a folder exists, and here that is also a no. So it is for a drive that
the user wants to unplug: from then on, nobody here opens anything in it.
"""

import ctypes
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

EXTERNAL = (4, 7, 12, 13)  # how Windows calls the drives with FireWire, USB, SD and MMC
REMOVABLE = 2
GONE_IN = 12  # seconds for Windows to let a drive go
_left: set[str] = set()  # those that nobody may use


def is_left(path: Path) -> bool:
    """Tell whether something is in a drive that the user is going to unplug."""
    return bool(_left) and path.anchor.upper() in _left


def _ask(question: Callable[[], bool], path: Path) -> bool:
    try:
        return not is_left(path) and question()
    except OSError:
        return False


def is_there(path: Path) -> bool:
    """Tell whether something can be reached."""
    return _ask(path.exists, path)


def is_folder(path: Path) -> bool:
    """Tell whether a folder can be reached."""
    return _ask(path.is_dir, path)


def is_file(path: Path) -> bool:
    """Tell whether a file can be reached."""
    return _ask(path.is_file, path)


def settle(path: Path) -> Path:
    """Return the whole path of something, following the links if they can be read."""
    try:
        return path.resolve()
    except OSError:
        return Path(os.path.abspath(path))


def leave(path: Path) -> None:
    """Use nothing else of a drive, until it is unplugged and comes back."""
    _left.add(path.anchor.upper())


def use_again(path: Path) -> None:
    """Use a drive again, as in the end it was not unplugged."""
    _left.discard(path.anchor.upper())


def look_for_unplugged() -> None:
    """Forget the drives that are already out, so that they are used when they come back."""
    for anchor in list(_left):
        try:
            there = Path(anchor).exists()
        except OSError:
            there = False
        if not there:
            _left.discard(anchor)


def is_external(path: Path) -> bool:
    """Tell whether something is in a drive that can be unplugged."""
    if sys.platform != "win32" or not re.fullmatch(r"[A-Za-z]:", path.drive):
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if kernel.GetDriveTypeW(f"{path.drive}\\") == REMOVABLE:
        return True
    kernel.CreateFileW.restype = ctypes.c_void_p
    # Without asking to read or write, anybody may know how it is connected
    handle = kernel.CreateFileW(f"\\\\.\\{path.drive}", 0, 3, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return False
    try:
        query, answer = (ctypes.c_uint32 * 3)(0, 0, 0), (ctypes.c_uint32 * 256)()
        size = ctypes.c_uint32()
        known = kernel.DeviceIoControl(
            ctypes.c_void_p(handle), 0x2D1400, query, 12, answer, 1024, ctypes.byref(size), None
        )
        return bool(known) and answer[7] in EXTERNAL
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def eject(path: Path) -> bool:
    """Ask Windows to eject a drive, as its own menu does. Return whether it is out."""
    if not is_external(path):
        return False
    script = (
        "$drive = (New-Object -ComObject Shell.Application).Namespace(17)"
        f".ParseName('{path.drive}'); if ($drive) {{ $drive.InvokeVerb('Eject') }}; Start-Sleep 5"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=40, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        log.warning("It could not be ejected: %s", error)
    end = time.monotonic() + GONE_IN
    while time.monotonic() < end:
        try:
            if not Path(path.anchor).exists():
                return True
        except OSError:
            return True
        time.sleep(0.5)
    return False


def hide(path: Path) -> None:
    """Hide a file or folder in the file explorer, as the user has nothing to do with it."""
    if sys.platform == "win32" and path.exists():
        kernel = ctypes.windll.kernel32
        now = kernel.GetFileAttributesW(str(path))
        if now != -1:
            kernel.SetFileAttributesW(str(path), now | 0x2)
