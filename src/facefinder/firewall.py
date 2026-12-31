"""The permission of Windows for the television, and the other computers, to come in here.

Windows asks the first time that the program listens. Whoever said no, or is in a network that
Windows takes for a public one, leaves the television without photos, and it is not asked again.
"""

import ctypes
import logging
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger(__name__)

RULE = "Facefinder en casa"
WAIT = 120_000  # milliseconds for the user to answer to Windows
KEEP_PROCESS = 0x40  # SEE_MASK_NOCLOSEPROCESS: to wait for it


class _Order(ctypes.Structure):
    """What Windows calls SHELLEXECUTEINFOW."""

    _fields_ = [
        ("size", wintypes.DWORD), ("mask", wintypes.ULONG), ("window", wintypes.HWND),
        ("verb", wintypes.LPCWSTR), ("file", wintypes.LPCWSTR), ("options", wintypes.LPCWSTR),
        ("folder", wintypes.LPCWSTR), ("show", ctypes.c_int), ("instance", wintypes.HINSTANCE),
        ("list", ctypes.c_void_p), ("kind", wintypes.LPCWSTR), ("key", wintypes.HKEY),
        ("hot", wintypes.DWORD), ("icon", wintypes.HANDLE), ("process", wintypes.HANDLE),
    ]  # fmt: skip


def may_ask() -> bool:
    """Tell whether there is a permission to give: only in Windows, and if it is not there yet."""
    return sys.platform == "win32" and not is_allowed()


def is_allowed() -> bool:
    """Tell whether the permission that is given from here is there, for this very program."""
    try:
        done = subprocess.run(
            [_system() / "netsh.exe", "advfirewall", "firewall", "show", "rule",
             f"name={RULE}", "verbose"],
            capture_output=True, text=True, encoding="oem", errors="replace", timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        log.info("The firewall does not answer: %s", error)
        return False
    return not done.returncode and _program().casefold() in done.stdout.casefold()


def write_order(program: str) -> str:
    """Return what is run to let a program in, only from the same network.

    What Windows wrote when somebody said no goes first, as it wins over any permission.
    """
    rules = "netsh advfirewall firewall"
    return (
        f'/d /s /c "{rules} delete rule name=all dir=in program="{program}"'
        f' & {rules} add rule name="{RULE}" dir=in action=allow program="{program}"'
        ' profile=any remoteip=localsubnet"'
    )


def allow() -> bool:
    """Give the permission. Windows asks the user first. Return whether it is there now."""
    if sys.platform != "win32":
        return False
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    user = ctypes.WinDLL("user32")
    user.GetForegroundWindow.restype = wintypes.HWND
    order = _Order(
        size=ctypes.sizeof(_Order), mask=KEEP_PROCESS, window=user.GetForegroundWindow(),
        verb="runas", file=str(_system() / "cmd.exe"), options=write_order(_program()),
        folder=str(_system()),
    )  # fmt: skip
    if not shell.ShellExecuteExW(ctypes.byref(order)):
        log.info("The permission was not given: error %d", ctypes.get_last_error())
        return False
    if order.process:
        kernel.WaitForSingleObject(order.process, WAIT)
        kernel.CloseHandle(order.process)
    allowed = is_allowed()
    log.info("The firewall %s", "lets the house in" if allowed else "is as it was")
    return allowed


def _system() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32")


def _program() -> str:
    """Return the file of this process, which is what Windows looks at. In a venv it is another."""
    name = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetModuleFileNameW(None, name, len(name))
    return name.value
