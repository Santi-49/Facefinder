"""Install the screensaver on an Android television, through the network."""

import html
import io
import ipaddress
import json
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
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .db import read_setting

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
DEBUG = 5555  # the port of the televisions up to Android 13
REMOTE = 6466  # of the remote of the phones: every Android television has it, with no debugging
# From Android 14 it is another port each time, and the computer is paired with a code
PORTS = range(32768, 61000)
CONNECT, PAIR = "_adb-tls-connect", "_adb-tls-pairing"
LOOKS = 4  # times that the television is asked for that port, which takes a moment
KNOWN = "televisions"  # in the settings: those used from this computer, which may be in two homes


def answers(ip: str, port: int, wait: float = 1) -> bool:
    """Tell whether something listens there."""
    try:
        socket.create_connection((ip, port), timeout=wait).close()
        return True
    except OSError:
        return False


def find_televisions(address: str, port: int = DEBUG) -> list[str]:
    """Return who listens in that port in the network of this computer."""
    network = ipaddress.ip_network(f"{address}/24", strict=False)
    others = [str(ip) for ip in network.hosts() if str(ip) != address]
    with ThreadPoolExecutor(64) as pool:
        found = pool.map(lambda ip: answers(ip, port), others)
        return [ip for ip, there in zip(others, found, strict=True) if there]


def ask_name(ip: str) -> tuple[str, str]:
    """Return the identity of a television, always the same, and its name. Nothing if unknown."""
    try:
        with urllib.request.urlopen(f"http://{ip}:8008/setup/eureka_info", timeout=3) as answer:
            told = json.load(answer)
        return str(told.get("ssdp_udn") or ""), str(told.get("name") or "")[:40]
    except (OSError, ValueError, AttributeError):
        return "", ""


def list_televisions(address: str) -> list[dict]:
    """Return the Android televisions of the network, although debugging is off in them."""
    found = {*find_televisions(address, REMOTE), *find_televisions(address)}
    return [{"ip": ip, "name": ask_name(ip)[1]} for ip in sorted(found, key=ipaddress.ip_address)]


def find_ports(ip: str, ports: Iterable[int] = PORTS) -> Iterator[int]:
    """Give the ports open in a television. It takes up to a minute."""
    ports = list(ports)
    with ThreadPoolExecutor(256) as pool:
        for at in range(0, len(ports), 1024):
            some = ports[at : at + 1024]
            open_ = pool.map(lambda port: answers(ip, port, 0.5), some)
            yield from [port for port, there in zip(some, open_, strict=True) if there]


def read_services(text: str, kind: str, ip: str) -> list[int]:
    """Return the ports of a television in the list of what announces itself in the network."""
    return [
        int(port)
        for line in text.splitlines()
        if kind in line
        for port in re.findall(rf"(?<![\d.]){re.escape(ip)}:(\d+)", line)
    ]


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


LOST = (
    "No encuentro la tele. Comprueba que está encendida, en el mismo wifi y con la depuración"
    " activada. Si es otra tele, pulsa «Ver los pasos para instalarlo»."
)


class TelevisionError(Exception):
    """What went wrong, told to the user."""


class NotPairedError(TelevisionError):
    """The television wants a code before it lets this computer in."""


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
        self._ip = ip
        self._name = f"{ip}:{DEBUG}"

    def _run(self, *args: str, check: bool = True) -> str:
        done = subprocess.run(
            [self._adb, *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
            env=os.environ | {"ADB_MDNS_OPENSCREEN": "1"},  # so that it finds them in Windows too
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = (done.stdout + done.stderr).strip()
        if check and done.returncode:
            raise TelevisionError(f"La tele no ha podido hacerlo: {text}")
        return text

    def _shell(self, command: str) -> str:
        return self._run("-s", self._name, "shell", command)

    def _ports(self, kind: str) -> Iterator[int]:
        """Give the ports that may be the one for that: first what it announces, then any open."""
        for _ in range(LOOKS):
            told = read_services(self._run("mdns", "services", check=False), kind, self._ip)
            if told:
                yield from told
                return
            time.sleep(1.5)
        if not answers(self._ip, REMOTE):
            return
        log.info("The television does not announce its port: looking for it")
        yield from find_ports(self._ip)

    def pair(self, code: str, port: int | None = None) -> None:
        """Pair this computer, only once, with the code that the television is showing."""
        if not re.fullmatch(r"\d{6}", code):
            raise TelevisionError("El código son las seis cifras que enseña la tele.")
        for one in [port] if port else self._ports(PAIR):
            answer = self._run("pair", f"{self._ip}:{one}", code, check=False)
            if "Successfully paired" in answer:
                return
            log.info("Not paired in the port %d", one)
        raise TelevisionError(
            "No se ha podido emparejar. El código cambia cada vez: vuelve a abrir en la tele"
            " «Vincular dispositivo con código» y, sin cerrarlo, escribe aquí el nuevo."
        )

    def _connect_paired(self) -> None:
        """Connect with a television of Android 14 or later, which was paired before."""
        some = False
        for port in self._ports(CONNECT):
            some = True
            name = f"{self._ip}:{port}"
            self._run("connect", name, check=False)
            if self._run("-s", name, "get-state", check=False) == "device":
                self._name = name
                return
            self._run("disconnect", name, check=False)
        if some:
            raise NotPairedError("Falta emparejar este ordenador con la tele.")
        if answers(self._ip, REMOTE):
            raise TelevisionError(
                "La tele está, pero no deja entrar. En Opciones para desarrolladores, activa"
                " Depuración USB y Depuración inalámbrica. Esta última se apaga sola en algunas"
                " teles al reiniciarlas."
            )
        raise TelevisionError(LOST)

    def connect(self, wait: float = WAIT) -> None:
        """Connect, waiting for the user to accept on the television."""
        if not answers(self._ip, DEBUG, 2):
            self._connect_paired()
            return
        answer = self._run("connect", self._name, check=False)
        if not any(word in answer for word in FINE):
            log.warning("No television: %s", answer)
            raise TelevisionError(LOST)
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
    remember(con, ip)


def current(con: sqlite3.Connection) -> str:
    """Return the address of the television of this computer, where it is now."""
    return read_setting(con, "tv_here", "") or _usual(con)


def _usual(con: sqlite3.Connection) -> str:
    row = con.execute("SELECT value FROM settings WHERE key = 'tv_ip'").fetchone()
    return row[0] if row else ""


def _use(con: sqlite3.Connection, ip: str) -> None:
    """Use a television only here, as the others of the house go on with theirs."""
    here = "" if ip == _usual(con) else ip
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_here', ?)", (json.dumps(here),))


def _note(con: sqlite3.Connection, ip: str, identity: str, name: str) -> None:
    known = [one for one in read_setting(con, KNOWN, []) if identity != one["id"]]
    known.append({"id": identity, "ip": ip, "name": name})
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (KNOWN, json.dumps(known)))


def remember(con: sqlite3.Connection, ip: str) -> None:
    """Keep the television that was set up.

    It is that of all the house, unless this computer is somewhere else: then the other one, which
    does not answer, is still the one of the house.
    """
    identity, name = ask_name(ip)
    usual = _usual(con)
    away = usual and usual != ip and read_setting(con, "pairs", {}) and not _is_there(usual)
    if not away:
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_ip', ?)", (ip,))
    _use(con, ip)
    if identity:
        _note(con, ip, identity, name)


def _is_there(ip: str) -> bool:
    return answers(ip, REMOTE) or answers(ip, DEBUG)


def follow(con: sqlite3.Connection, address: str) -> str:
    """Use the television that is here now, among those known. Return its address if it changes.

    A computer may go to another home, and the router may give a television another address.
    """
    now, known = current(con), read_setting(con, KNOWN, [])
    if not now:
        return ""
    identity, name = ask_name(now)
    expected = {one["ip"]: one["id"] for one in known}
    if identity and expected.get(now, identity) == identity:
        if now not in expected:
            _note(con, now, identity, name)
        return ""
    usual = _usual(con)
    if usual != now and usual not in expected and _is_there(usual):
        _use(con, usual)
        return usual
    if not known:
        return ""
    ids = {one["id"] for one in known}
    for ip in find_televisions(address, REMOTE):
        identity, name = ask_name(ip)
        if identity in ids:
            before = next(one["ip"] for one in known if one["id"] == identity)
            if before == usual:  # that of the house, with another address
                with con:
                    con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_ip', ?)", (ip,))
            _use(con, ip)
            _note(con, ip, identity, name)
            return ip if ip != now else ""
    return ""


def take_away(con: sqlite3.Connection, cache: Path, ip: str) -> None:
    """Remove the screensaver and put back the one the television had."""
    television = Television(find_adb(cache), ip)
    television.connect()
    row = con.execute("SELECT value FROM settings WHERE key = 'tv_before'").fetchone()
    television.restore(row[0] if row else "")
