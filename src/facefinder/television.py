"""Install the screensaver on an Android television, through the network."""

import html
import io
import ipaddress
import logging
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger(__name__)

VERSION = 19  # of the app that comes with this program: see tv/build.sh
APK = Path(__file__).parent / "static" / "fotos.apk"
TOOLS = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
APP = "es.facefinder.tv"
DREAM = f"{APP}/{APP}.PhotosDream"
BACKDROP = "com.google.android.backdrop/.Backdrop"
FINE = {"connected", "authenticate"}  # the second one is waiting for the remote
CAST = "com.google.android.settings.CAST_RECEIVER_SETTINGS"
SCREEN = "/sdcard/facefinder.xml"
WAIT = 90  # seconds to accept the computer with the remote


def find_televisions(address: str, port: int = 5555) -> list[str]:
    """Return what lets itself be debugged in the network of this computer, usually televisions."""
    network = ipaddress.ip_network(f"{address}/24", strict=False)

    def answers(ip: str) -> bool:
        try:
            socket.create_connection((ip, port), timeout=1).close()
            return True
        except OSError:
            return False

    others = [str(ip) for ip in network.hosts() if str(ip) != address]
    with ThreadPoolExecutor(64) as pool:
        return [ip for ip, found in zip(others, pool.map(answers, others), strict=True) if found]


def find_serial(screen: str) -> str:
    """Return the serial number among the texts of a screen: letters and digits, all together."""
    texts = [html.unescape(text) for text in re.findall(r' text="([^"]*)"', screen)]
    return next(
        (
            text
            for text in reversed(texts)
            if re.fullmatch(r"[\w/-]{6,30}", text, re.ASCII)
            and re.search(r"\d", text)
            and re.search(r"[A-Za-z]", text)
        ),
        "",
    )


class TelevisionError(Exception):
    """What went wrong, told to the user."""


def find_adb(cache: Path) -> str:
    """Return the tool that talks to the television, downloading it if it is missing."""
    known = Path(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe")
    ours = cache / "platform-tools" / "adb.exe"
    for path in (shutil.which("adb"), known, ours):
        if path and Path(path).is_file():
            return str(path)
    log.info("Downloading the tool that talks to the television")
    with urllib.request.urlopen(TOOLS) as answer:
        zipfile.ZipFile(io.BytesIO(answer.read())).extractall(cache)
    return str(ours)


class Television:
    """A television with debugging turned on."""

    def __init__(self, adb: str, ip: str) -> None:
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
            raise TelevisionError("La dirección de la tele es del estilo de 192.168.1.20")
        self._adb = adb
        self._name = f"{ip}:5555"

    def _run(self, *args: str, check: bool = True) -> str:
        done = subprocess.run(
            [self._adb, *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = (done.stdout + done.stderr).strip()
        if check and done.returncode:
            raise TelevisionError(f"La tele no ha podido hacerlo: {text}")
        return text

    def _shell(self, command: str) -> str:
        return self._run("-s", self._name, "shell", command)

    def connect(self, wait: float = WAIT) -> None:
        """Connect, waiting for the user to accept on the television."""
        answer = self._run("connect", self._name, check=False)
        if not any(word in answer for word in FINE):
            log.warning("No television: %s", answer)
            raise TelevisionError(
                "No encuentro la tele. Comprueba que está encendida, en el mismo wifi y con la"
                " Depuración ADB activada."
            )
        end = time.monotonic() + wait
        while self._run("-s", self._name, "get-state", check=False) != "device":
            if time.monotonic() > end:
                raise TelevisionError("La tele no ha aceptado la conexión. Vuelve a intentarlo.")
            time.sleep(2)
            self._run("connect", self._name, check=False)

    def screensaver(self) -> str:
        """Return the screensaver it has now."""
        return self._shell("settings get secure screensaver_components")

    def look(self) -> dict:
        """Return whether ours is its screensaver, and its times without using it, in minutes."""
        start = self._number("system screen_off_timeout")
        off = self._number("secure sleep_timeout")
        return {
            "ours": APP in self.screensaver(),
            "start": round(start / 60000) if start else None,
            "off": max(0, round(off / 60000)) if off is not None else None,
        }

    def _number(self, setting: str) -> int | None:
        text = self._shell(f"settings get {setting}")
        return int(text) if re.fullmatch(r"-?\d+", text) else None

    def start(self) -> None:
        """Start the screensaver now, without waiting."""
        self._shell("input keyevent KEYCODE_WAKEUP")
        answer = self._shell("am start -n com.android.systemui/.Somnambulator")
        if "Error" in answer or "Exception" in answer:  # this television lacks it
            log.info("The app is opened instead of the screensaver: %s", answer)
            self._shell(f"am start -n {APP}/.MainActivity")

    def set_times(self, start: int | None = None, off: int | None = None) -> None:
        """Set after how many minutes the screensaver starts, and the television goes off."""
        if start:
            self._shell(f"settings put system screen_off_timeout {int(start) * 60000}")
        if off is not None:  # zero is never
            self._shell(f"settings put secure sleep_timeout {int(off) * 60000 or -1}")

    def cast_serial(self) -> str:
        """Open the screen about Cast and read its serial number, or nothing if it is not seen."""
        self._shell("input keyevent KEYCODE_WAKEUP")
        answer = self._shell(f"am start -a {CAST}")
        if "Error" in answer or "Exception" in answer:
            log.info("The screen about Cast cannot be opened: %s", answer)
            return ""
        for _ in range(6):  # it takes a moment, and may be further down
            time.sleep(1.5)
            self._run("-s", self._name, "shell", f"uiautomator dump {SCREEN}", check=False)
            found = find_serial(self._run("-s", self._name, "shell", f"cat {SCREEN}", check=False))
            if found:
                break
            self._shell("input keyevent KEYCODE_DPAD_DOWN")
        self._run("-s", self._name, "shell", f"rm -f {SCREEN}", check=False)
        return found

    def update(self) -> None:
        """Put the app of this version, and let it read the photos of a disk connected there."""
        self._run("-s", self._name, "install", "-r", str(APK))
        for permission in ("READ_EXTERNAL_STORAGE", "READ_MEDIA_IMAGES"):  # as its Android is
            self._run(
                "-s", self._name, "shell", f"pm grant {APP} android.permission.{permission}",
                check=False,
            )  # fmt: skip

    def install(self, address: str) -> None:
        """Install the app, tell it where the computer is and make it the screensaver."""
        self.update()
        self._shell(f"settings put secure screensaver_components {DREAM}")
        self._shell("settings put secure screensaver_enabled 1")
        self._shell("settings put secure screensaver_activate_on_sleep 1")
        self._shell(f"am start -n {APP}/.MainActivity --es address '{address}'")

    def restore(self, previous: str) -> None:
        """Go back to the screensaver it had and remove the app."""
        self._shell(f"settings put secure screensaver_components {previous or BACKDROP}")
        self._run("-s", self._name, "uninstall", APP)


def set_up(con: sqlite3.Connection, cache: Path, ip: str, address: str) -> None:
    """Install the screensaver, remembering the one the television had."""
    television = Television(find_adb(cache), ip)
    television.connect()
    before = television.screensaver()
    if "facefinder" not in before and "/" in before:
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_before', ?)", (before,))
    television.install(address)
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_ip', ?)", (ip,))


def take_away(con: sqlite3.Connection, cache: Path, ip: str) -> None:
    """Remove the screensaver and put back the one the television had."""
    television = Television(find_adb(cache), ip)
    television.connect()
    row = con.execute("SELECT value FROM settings WHERE key = 'tv_before'").fetchone()
    television.restore(row[0] if row else "")
