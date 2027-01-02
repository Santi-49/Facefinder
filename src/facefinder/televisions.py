"""The televisions that the house has: how they are called, and which one is used from here.

There may be several, also in more than one home. Each one is known by an identity that never
changes, as the router may give it another address.
"""

import json
import logging
import os
import sqlite3
import subprocess
import time
from collections.abc import Callable, Container
from concurrent.futures import ThreadPoolExecutor

from .db import read_setting
from .letters import Letters
from .television import (
    DEBUG,
    REMOTE,
    VERSION,
    NotArrivingError,
    Television,
    answers,
    ask_name,
    find_televisions,
)

log = logging.getLogger(__name__)

KNOWN = "televisions"  # in the settings: {"id", "ip", "name", "network"} of each one
AGAIN = 1800  # seconds until one that is on is asked again, or those that are not are looked for
UNWANTED = "tv_unwanted"  # the same: those that were offered and are not wanted
RESTING = "tv_resting"  # the same: those that only show the time. Of all the house: see sync.py
ARRIVES = 20  # seconds that a television may take to ask for the photos: it tries others first
NOT_ARRIVING = "La tele no consigue conectar con este ordenador."
LET = "tv_let"  # the same: those that have let this computer in


def current(con: sqlite3.Connection) -> str:
    """Return the address of the television that is used from this computer, where it is now."""
    return read_setting(con, "tv_here", "") or _usual(con)


def list_known(con: sqlite3.Connection) -> list[dict]:
    """Return all of them, by name."""
    known = [{"network": "", **one} for one in read_setting(con, KNOWN, [])]
    # Set up before they were remembered. That of the house may be in another home now
    for ip in dict.fromkeys((current(con), _usual(con))):
        if ip and ip not in {one["ip"] for one in known}:
            known.append({"id": "", "ip": ip, "name": "", "network": ""})
    return sorted(known, key=lambda one: one["name"].casefold())


def list_resting(con: sqlite3.Connection) -> list[str]:
    """Return those that only show the time, until somebody wants the photos there again."""
    return read_setting(con, RESTING, [])


def rests(con: sqlite3.Connection, ip: str) -> bool:
    """Tell whether a television only shows the time."""
    return not _called(con, ip).isdisjoint(list_resting(con))


def rest(con: sqlite3.Connection, ip: str, on: bool) -> None:
    """Have a television show only the time, or the photos again."""
    if rests(con, ip) == on:
        return
    names = _called(con, ip)
    others = [one for one in list_resting(con) if one not in names]
    # By its identity, if it has one, as the address may change
    _write(con, RESTING, [*others, max(names, key=lambda name: name != ip)] if on else others)


def _called(con: sqlite3.Connection, ip: str) -> set[str]:
    """Return the address of a television and, if it is known, its identity."""
    return {ip} | {one["id"] for one in read_setting(con, KNOWN, []) if one["ip"] == ip} - {""}


def look(con: sqlite3.Connection) -> list[dict]:
    """Return them, and whether each one answers where this computer is now."""
    known, now = list_known(con), current(con)

    def here(one: dict) -> bool:
        if not is_there(one["ip"]):
            return False
        return not one["id"] or ask_name(one["ip"])[0] in ("", one["id"])  # not one of another home

    with ThreadPoolExecutor(8) as pool:
        there = list(pool.map(here, known))
    return [
        one | {"here": is_here, "current": one["ip"] == now and is_here}
        for one, is_here in zip(known, there, strict=True)
    ]


def rename(con: sqlite3.Connection, identity: str, name: str) -> None:
    """Call a television as the user wants."""
    known = read_setting(con, KNOWN, []) if identity else list_known(con)
    for one in known:
        if one["id"] == identity and name.strip():
            one["name"] = name.strip()[:40]
    _write(con, KNOWN, known)


def forget(con: sqlite3.Connection, identity: str) -> None:
    """Take a television out of the list. What it has installed stays."""
    known = read_setting(con, KNOWN, [])
    gone = {one["ip"] for one in known if one["id"] == identity}
    if not identity:
        gone |= {current(con), _usual(con)} - {one["ip"] for one in known}
    _write(con, KNOWN, [one for one in known if one["id"] != identity])
    if read_setting(con, "tv_here", "") in gone:
        _write(con, "tv_here", "")
    if _usual(con) in gone:
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_ip', '')")


def use(con: sqlite3.Connection, ip: str) -> None:
    """Use a television from here. The others of the house go on with theirs."""
    _write(con, "tv_here", "" if ip == _usual(con) else ip)


def has_let(con: sqlite3.Connection, ip: str) -> bool:
    """Tell whether a television has already accepted this computer."""
    return ip in read_setting(con, LET, [])


def note_let(con: sqlite3.Connection, ip: str) -> None:
    """Remember that a television accepts this computer."""
    if not has_let(con, ip):
        _write(con, LET, [*read_setting(con, LET, []), ip])


def put_photos(television: Television, address: str, asked_since: Callable[[float], bool]) -> None:
    """Start the photos of this computer in a television, and see that it comes for them.

    It goes to the computer that prepared it, which sends it here if it is on. If it does not come,
    it is told where this one is. Not before, as it would forget the other, where it goes when this
    one is off.
    """
    for where in ("", address):
        since = time.time()
        television.start(where)
        if arrives(since, asked_since):
            return
        log.info("The television does not come%s", ", although it knows where" if where else "")
    raise NotArrivingError(NOT_ARRIVING)


def arrives(since: float, asked_since: Callable[[float], bool]) -> bool:
    """Wait until a television asks for the photos. Tell whether it has."""
    end = time.monotonic() + ARRIVES
    while not (there := asked_since(since)) and time.monotonic() < end:
        time.sleep(0.5)
    return there


def remember(con: sqlite3.Connection, ip: str) -> None:
    """Keep the television that was set up, and use it.

    It is that of all the house only if there was none: another one that does not answer may be in
    another home, and one that answers is still there.
    """
    usual = _usual(con)
    alone = not read_setting(con, "pairs", {})
    if not usual or alone and usual != ip and not is_there(usual):
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_ip', ?)", (ip,))
    use(con, ip)
    identity, name = ask_name(ip)
    if identity:
        _note(con, ip, identity, name, find_network())


def find_network() -> str:
    """Return the name of the network of this computer, usually that of the wifi."""
    if os.name != "nt":
        return ""
    ask = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; (Get-NetConnectionProfile).Name"
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ask],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        log.info("The network has no name: %s", error)
        return ""
    return next((line.strip()[:40] for line in done.stdout.splitlines() if line.strip()), "")


def is_there(ip: str) -> bool:
    """Tell whether an Android television answers in that address."""
    return answers(ip, REMOTE) or answers(ip, DEBUG)


def _usual(con: sqlite3.Connection) -> str:
    row = con.execute("SELECT value FROM settings WHERE key = 'tv_ip'").fetchone()
    return row[0] if row else ""


def _write(con: sqlite3.Connection, key: str, value: object) -> None:
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))


def _note(con: sqlite3.Connection, ip: str, identity: str, name: str, network: str = "") -> None:
    """Keep where it is. The name that the user gave it stays."""
    known = read_setting(con, KNOWN, [])
    old = next((one for one in known if one["id"] == identity), {})
    unknown = next((one for one in known if not one["id"] and one["ip"] == ip), {})
    old = old or unknown  # now it is known which one it was
    new = {
        "id": identity,
        "ip": ip,
        "name": old.get("name") or name or f"Tele {ip}",
        "network": network or old.get("network", ""),
    }
    if new != old:
        known = [one for one in known if one["id"] != identity and one is not unknown]
        _write(con, KNOWN, [*known, new])
    before = old.get("ip", ip)
    if before == ip or any(one["ip"] == before for one in read_setting(con, KNOWN, [])):
        return
    if has_let(con, before):  # it is the same one, with another address
        note_let(con, ip)
    if read_setting(con, "tv_here", "") == before:
        _write(con, "tv_here", ip)
    if _usual(con) == before:
        with con:
            con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_ip', ?)", (ip,))


def follow(con: sqlite3.Connection, address: str) -> str:
    """Use the television that is here now, among those known. Return its address if it changes.

    A computer may go to another home, and the router may give a television another address.
    """
    now, known = current(con), read_setting(con, KNOWN, [])
    if not now:
        return ""
    identity, name = ask_name(now)
    expected = {one["ip"]: one["id"] for one in known if one["id"]}
    if identity and expected.get(now, identity) == identity:
        if not any(one["id"] == identity and one["network"] for one in list_known(con)):
            _note(con, now, identity, name, find_network())
        return ""
    usual = _usual(con)
    if usual != now and usual not in expected and is_there(usual):
        use(con, usual)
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
            use(con, ip)
            _note(con, ip, identity, name)
            return ip if ip != now else ""
    return ""


def find_new(con: sqlite3.Connection, address: str) -> dict | None:
    """Return a television of this home that has never been used, if none of those known is here.

    It is only for who already uses one: so nobody has to look for the settings in another home.
    """
    known = list_known(con)
    if not known or any(is_there(one["ip"]) for one in known):
        return None
    seen = {one["id"] for one in known} | set(read_setting(con, UNWANTED, []))
    for ip in find_televisions(address, REMOTE):
        identity, name = ask_name(ip)
        if identity and identity not in seen:
            return {"id": identity, "ip": ip, "name": name or f"Tele {ip}"}
    return None


def turn_down(con: sqlite3.Connection, identity: str) -> None:
    """Do not offer a television again. It can always be added by hand."""
    _write(con, UNWANTED, [*read_setting(con, UNWANTED, []), identity])


class Updates:
    """Puts the app that comes with this program in the televisions that have an older one.

    Also in those that show nothing, or the photos of their disk or of another computer.
    """

    def __init__(
        self, connect: Callable[[str], Television], showing: Callable[[], Container[str]] = tuple,
        address: Callable[[], str] = str, saw: Callable[[str, str], None] = lambda ip, disk: None,
        letters: Letters | None = None,
    ) -> None:  # fmt: skip
        self._connect, self._showing = connect, showing  # those that show the photos from here
        self._letters = letters  # what the computers tell each other through them
        self._saw = saw  # which disk each one has: see disks.py
        self._address, self._searched = address, -AGAIN  # of this computer, to look around
        self._asked: dict[str, float] = {}  # those that are on, and when

    def look(self, con: sqlite3.Connection) -> None:
        """Ask those that have been turned on, or that have not been asked for long."""
        self._find(con)
        for ip in [one["ip"] for one in list_known(con) if has_let(con, one["ip"])]:
            if not is_there(ip):
                self._asked.pop(ip, None)  # as soon as it is on again
                continue
            self._pass_on(con, ip)
            now = time.monotonic()
            if now - self._asked.get(ip, -AGAIN) < AGAIN:
                continue
            self._asked[ip] = now
            try:
                self._update(ip)
            except Exception as error:  # it goes on with the one that it has
                log.info("The app of the television was not updated: %s", error)

    def _find(self, con: sqlite3.Connection) -> None:
        """Look for those that are not where they were, as the router may have moved them."""
        here, now = self._address(), time.monotonic()
        known = [one for one in read_setting(con, KNOWN, []) if one["id"]]
        if not here or now - self._searched < AGAIN or all(is_there(one["ip"]) for one in known):
            return
        self._searched = now
        ids = {one["id"]: one["ip"] for one in known}
        for ip in find_televisions(here, REMOTE):
            identity, name = ask_name(ip)
            if ids.get(identity, ip) != ip:
                log.info("A television is now in another address")
                _note(con, ip, identity, name)

    def _pass_on(self, con: sqlite3.Connection, ip: str) -> None:
        """Take what the other computers left in a television, and leave what is known here."""
        if not self._letters or not self._letters.is_due(con, ip):
            return
        try:
            if self._letters.exchange(con, ip, self._connect(ip)):
                log.info("A television brought what another computer decided")
        except Exception as error:  # it is tried again later
            log.info("A television did not pass on the settings: %s", error)

    def _update(self, ip: str) -> None:
        television = self._connect(ip)
        version = television.installed()
        if version and (disk := television.read_disk()):
            self._saw(ip, disk)
        if not 0 < version < VERSION:  # nor is it put back where somebody took it out
            return
        showing = (
            ip in self._showing() or television.is_showing()
        )  # else whoever watches something does not notice
        television.update()
        log.info("The app of a television goes from %d to %d", version, VERSION)
        if showing:
            television.start()
