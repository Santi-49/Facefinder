"""The notices of Windows: how one is shown, and what tells the program that it was pressed.

Windows only keeps an address for each button. Ours are of a kind of our own, facefinder:, and
open this program, which passes it on to the one that is already open. That works too for a notice
that was pressed long after, from the list of Windows. Any web page could open such an address, so
each one has a number that only the open program knows: see notices.py.
"""

import contextlib
import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from xml.etree import ElementTree as xml

from . import config

log = logging.getLogger(__name__)

NAME, SCHEME = "Facefinder", "facefinder"
CLASSES = r"Software\Classes"  # tools/installer.iss takes both away with the program
SHOW = """
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom,ContentType=WindowsRuntime] > $null
$what = New-Object Windows.Data.Xml.Dom.XmlDocument
$what.LoadXml($env:FACEFINDER_NOTICE)
$notice = New-Object Windows.UI.Notifications.ToastNotification $what
$notice.Tag = $env:FACEFINDER_KIND
$notice.ExpirationTime = [DateTimeOffset]::Now.AddMinutes([int]$env:FACEFINDER_MINUTES)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Facefinder').Show($notice)
"""  # noqa: E501


def is_ours(text: str) -> bool:
    """Tell whether the program was opened by pressing a notice, or by whoever imitates one."""
    return text.lower().startswith(f"{SCHEME}:")


def write(
    title: str, text: str, buttons: list[tuple[str, bool]], ticket: str, picture: str = ""
) -> str:
    """Return a notice as Windows wants it. Each button has its text and whether it does something.

    Pressing the notice itself is like pressing the first one.
    """
    link = {"activationType": "protocol"}
    root = xml.Element("toast", link, launch=f"{SCHEME}:{ticket}/0")
    binding = xml.SubElement(xml.SubElement(root, "visual"), "binding", template="ToastGeneric")
    xml.SubElement(binding, "text").text = title
    if text:
        xml.SubElement(binding, "text").text = text
    if picture:
        xml.SubElement(binding, "image", placement="hero", src=picture)
    actions = xml.SubElement(root, "actions")
    for number, (label, does) in enumerate(buttons):
        how = link | {"arguments": f"{SCHEME}:{ticket}/{number}"}
        if not does:
            how = {"activationType": "system", "arguments": "dismiss"}
        xml.SubElement(actions, "action", how, content=label)
    return xml.tostring(root, encoding="unicode")


def show(notice: str, kind: str, minutes: int) -> bool:
    """Show a notice, in the place of the last one of its kind. Return whether it could be done."""
    if sys.platform != "win32":
        return False
    told = {
        "FACEFINDER_NOTICE": notice,
        "FACEFINDER_KIND": kind,
        "FACEFINDER_MINUTES": str(minutes),
    }
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", SHOW],
            env=os.environ | told,
            check=True,
            capture_output=True,
            timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as error:
        why = (getattr(error, "stderr", None) or b"").decode("utf-8", "replace")[:500]
        log.warning("A notice could not be shown: %s %s", type(error).__name__, why)
        return False
    return True


def register(icon: Path) -> None:
    """Tell Windows the name of the program, its icon, and who opens our addresses."""
    if sys.platform != "win32":
        return
    import winreg

    order = f'"{sys.executable}" ' + ("" if config.FROZEN else "-m facefinder.toast ") + '"%1"'
    for path, values in (
        (rf"AppUserModelId\{NAME}", {"DisplayName": NAME, "IconUri": str(icon)}),
        (SCHEME, {"": f"URL:{NAME}", "URL Protocol": ""}),
        (rf"{SCHEME}\shell\open\command", {"": order}),
    ):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{CLASSES}\{path}") as key:
            for name, value in values.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def pass_on(address: str) -> bool:
    """Tell the program that is open that a notice was pressed. Return whether there was one."""
    found = re.fullmatch(rf"{SCHEME}:([0-9a-f]{{16}})/(\d)", address.lower())
    path = f"aviso/{found[1]}/{found[2]}" if found else "ven"
    if sys.platform == "win32":  # only whoever has just been clicked may give the front away
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
    with contextlib.suppress(OSError, ValueError):
        port = int((config.CACHE_DIR / config.DOOR).read_text())
        # Without the proxy that the computer may have
        browser = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with browser.open(f"http://127.0.0.1:{port}/facefinder/{path}", b"", timeout=10) as answer:
            json.load(answer)
            return True
    return False


if __name__ == "__main__":  # without installing it
    pass_on(sys.argv[1])
