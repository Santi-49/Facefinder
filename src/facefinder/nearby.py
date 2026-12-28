"""Other computers of the house with Facefinder: find them, and see here what they are showing."""

import contextlib
import ipaddress
import json
import logging
import secrets
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse

from . import db, safe
from .television import find_televisions

log = logging.getLogger(__name__)

PORT = 8123  # of the screensaver
HOUSE_PORT = 8124  # of the computers among them, always
SAFE_PORT = HOUSE_PORT + 1  # the same, once they are paired
PATIENCE = 180  # seconds that a request waits for an answer
MOST = 3  # requests at once
PIECE = 1 << 16
STATIC = Path(__file__).parent / "static"
OPENS = ("pin", "open")  # the only cookies that the other one needs
SENT = ("range", "content-type", "if-none-match", "if-modified-since")
KEPT = ("content-type", "content-length", "content-range", "accept-ranges", "cache-control",
        "content-disposition", "etag", "last-modified", "set-cookie", "location")  # fmt: skip


def local_address() -> str:
    """Return the address of this computer in the network of the house."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # nothing is sent: it only finds the way out
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def computer_name(con: sqlite3.Connection) -> str:
    """Return how this computer is called for the others."""
    row = con.execute("SELECT value FROM settings WHERE key = 'computer'").fetchone()
    return row[0] if row and row[0] else socket.gethostname()


def house_name(con: sqlite3.Connection) -> str:
    """Return how the computers that share everything are called together."""
    row = con.execute("SELECT value FROM settings WHERE key = 'house'").fetchone()
    return row[0] if row and row[0] else "Casa"


def set_computer_name(con: sqlite3.Connection, name: str) -> None:
    """Change how this computer is called. Without a name, it is the one of the system."""
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('computer', ?)", (name.strip()[:40],))


@dataclass
class Asking:
    """Another computer that wants to see the photos of this one."""

    name: str
    since: float = field(default_factory=time.time)
    allowed: bool | None = None  # nobody has answered yet
    computer: str = ""  # its id, if it wants to share everything and not only to look
    code: str = ""  # seen in both, to know that it is that one
    key: str = ""  # what it needs once it is let
    ip: str = ""  # where it asks from: each one may ask only once at a time


def list_addresses() -> list[str]:
    """Return where this computer is: with cable and wifi, it is in two places."""
    try:
        return sorted(set(socket.gethostbyname_ex(socket.gethostname())[2]))
    except OSError:
        return []


def list_networks(address: str) -> list[str]:
    """Return one address of this computer in each of its networks, first the one that is given.

    With a VPN or a virtual machine, the way out to the internet is not always that of the house.
    """
    found = {address.rpartition(".")[0]: address}
    for one in list_addresses():
        with contextlib.suppress(ValueError):
            ip = ipaddress.ip_address(one)
            if ip.is_private and not ip.is_loopback and not ip.is_link_local:
                found.setdefault(one.rpartition(".")[0], one)
    return list(found.values())


class Doors:
    """Who asks to see the photos of this computer. Someone here has to let them."""

    def __init__(self, database: Path) -> None:
        self._database = database
        self._lock = threading.Lock()
        self._asking: dict[str, Asking] = {}

    def hello(self) -> dict:
        """Return what anyone in the house may know."""
        con = db.connect(self._database)
        try:
            return {
                "facefinder": db.library(con) or "first",
                "name": computer_name(con),
                "house": house_name(con) if db.read_setting(con, "pairs", {}) else "",
                "addresses": list_addresses(),
            }
        finally:
            con.close()

    def waiting(self) -> tuple[str, Asking] | None:
        """Return who has been waiting for longer."""
        with self._lock:
            self._forget()
            return next(((t, a) for t, a in self._asking.items() if a.allowed is None), None)

    def answer(self, ticket: str, allowed: bool) -> None:
        """Let them in, or not."""
        with self._lock:
            if ticket in self._asking:
                self._asking[ticket].allowed = allowed

    def ask(
        self, ticket: str, name: str, computer: str = "", code: str = "", ip: str = ""
    ) -> bool | None:
        """Ask to enter, or look at the answer. None is that there is none yet."""
        with self._lock:
            self._forget()
            if ticket not in self._asking:
                waiting = [one for one in self._asking.values() if one.allowed is None]
                if len(waiting) >= MOST or any(one.ip == ip for one in waiting if ip):
                    return False
                name = name.strip()[:40] or "Otro ordenador"
                self._asking[ticket] = Asking(name, computer=computer[:20], code=code[:4], ip=ip)
            return self._asking[ticket].allowed

    def share_key(self, ticket: str, let: Callable[[str, str], str]) -> str:
        """Return the key to share everything, which is made once for who was let."""
        with self._lock:
            one = self._asking.get(ticket)
            if one and one.allowed and one.computer and not one.key:
                one.key = let(one.computer, one.name)
            return one.key if one else ""

    def _forget(self) -> None:
        late = time.time() - PATIENCE
        self._asking = {t: a for t, a in self._asking.items() if a.since > late}


def door(
    doors: Doors,
    screen_key: Callable[[], str],
    watching: Callable[[], bool],
    let: Callable[[str, str], str] | None = None,
    is_on: Callable[[], bool] = lambda: True,
) -> APIRouter:
    """Return what the other computers use to find this one."""
    router = APIRouter()

    @router.get("/hello")
    def hello() -> dict:
        return doors.hello() | {"watching": watching(), "on": is_on()}

    @router.post("/join")
    def join(
        request: Request,
        ticket: str = Body(min_length=16, max_length=64),
        name: str = Body(""),
        computer: str = Body(""),
        code: str = Body(""),
        half: str = Body("", max_length=600),
    ) -> dict:
        allowed = doors.ask(ticket, name, computer, code, request.client.host)
        said = {"allowed": allowed, "key": screen_key() if allowed else ""}
        if allowed and computer and let:
            said["share"] = doors.share_key(ticket, let)
            if half:  # so that nobody who is listening gets it
                mine, said["half"] = safe.make_half()
                try:
                    hidden = safe.hide(said["share"].encode(), safe.join_halves(mine, half))
                except ValueError:
                    raise HTTPException(400) from None
                said["share"] = hidden.hex()
        return said

    return router


@dataclass
class Computer:
    """Another computer with Facefinder."""

    id: str
    name: str
    ip: str
    watching: bool = False  # whether a television is showing its photos
    on: bool = True  # whether its screensaver is on, to see it here
    house: str = ""  # the name of its house, if it is in one
    addresses: frozenset[str] = frozenset()  # all where it says that it is
    port: int = PORT  # where it answers: only that of the screensaver before version 1.13


class Nearby:
    """The other computers of the house, and the keys of those that let this one in."""

    def __init__(self, database: Path, port: int = PORT, house: int | None = None) -> None:
        self._database, self._port, self._house = database, port, house or port
        self.computers: dict[str, Computer] = {}
        # Where the paired ones are, and their keys: see share.py
        self.paired: Callable[[str], tuple[str, str] | None] = lambda _: None

    def _find(self, computer: str) -> tuple[str, str]:
        there, key = self.computers.get(computer), self.key(computer)
        found = self.paired(computer) or (there and key and (there.ip, key))
        if not found:
            raise HTTPException(404)
        return found

    def look(self, address: str) -> list[Computer]:
        """Look for them in the network. It takes a few seconds."""
        found = list(dict.fromkeys(
            (ip, port)
            for one in list_networks(address)
            for port in dict.fromkeys((self._house, self._port))
            for ip in find_televisions(one, port)
        ))  # fmt: skip
        with ThreadPoolExecutor(8) as pool:
            all_ = [one for one in pool.map(lambda where: self._greet(*where), found) if one]
        # The same one answers in both
        me = self.me()  # with cable and wifi, it finds itself in its other address
        all_ = [one for one in all_ if one.id != me]
        computers = [one for i, one in enumerate(all_) if (one.id, one.ip) not in
                     {(other.id, other.ip) for other in all_[:i]}]  # fmt: skip
        # Two that say to be the same one: somebody may want to take its place
        # unless each of them says that it is also in the address of the other
        places: dict[str, set[str]] = {}
        for one in computers:
            places.setdefault(one.id, set()).add(one.ip)
        self.computers = {
            one.id: one
            for one in reversed(computers)
            if len(places[one.id]) == 1
            or all(places[one.id] <= other.addresses for other in computers if other.id == one.id)
        }
        return list(self.computers.values())

    def me(self) -> str:
        """Return the id of this computer."""
        con = db.connect(self._database)
        try:
            return db.library(con) or "first"
        finally:
            con.close()

    def _greet(self, ip: str, port: int) -> Computer | None:
        try:
            with urllib.request.urlopen(f"http://{ip}:{port}/hello", timeout=4) as answer:
                said = json.loads(answer.read(2000))
            return Computer(
                str(said["facefinder"])[:20], str(said["name"])[:40], ip, bool(said["watching"]),
                bool(said.get("on", True)), str(said.get("house", ""))[:40],
                frozenset(str(ip)[:40] for ip in list(said.get("addresses", []))[:20]), port,
            )  # fmt: skip
        except (OSError, ValueError, KeyError, TypeError):  # something else, or an older version
            return None

    def _keys(self, con: sqlite3.Connection) -> dict[str, str]:
        row = con.execute("SELECT value FROM settings WHERE key = 'nearby'").fetchone()
        return json.loads(row[0]) if row else {}

    def key(self, computer: str) -> str:
        """Return the key of a computer, or nothing if it has not let this one in."""
        con = db.connect(self._database)
        try:
            return self._keys(con).get(computer, "")
        finally:
            con.close()

    def _keep(self, computer: str, key: str) -> None:
        con = db.connect(self._database)
        try:
            keys = json.dumps(self._keys(con) | {computer: key})
            with con:
                con.execute("INSERT OR REPLACE INTO settings VALUES ('nearby', ?)", (keys,))
        finally:
            con.close()

    def join(self, computer: Computer, code: str = "") -> str | None:
        """Ask to see its photos, and wait until someone there answers.

        With a code, that is seen in both, it asks to share everything. Return the key for that,
        or None if it was not let.
        """
        con = db.connect(self._database)
        said = {"ticket": secrets.token_urlsafe(16), "name": computer_name(con)}
        half, told = safe.make_half()
        if code:
            said |= {"computer": db.library(con) or "first", "code": code, "half": told}
        con.close()
        body = json.dumps(said).encode()
        url = f"http://{computer.ip}:{computer.port}/join"
        headers = {"Content-Type": "application/json"}
        end = time.monotonic() + PATIENCE
        while time.monotonic() < end:
            request = urllib.request.Request(url, body, headers)
            with urllib.request.urlopen(request, timeout=5) as answer:
                said = json.loads(answer.read(5000))
            if said["allowed"] is not None:
                if said["allowed"]:
                    self._keep(computer.id, str(said["key"]))
                if said["allowed"] and said.get("half"):
                    hidden = bytes.fromhex(said["share"])
                    return safe.hide(hidden, safe.join_halves(half, said["half"])).decode()
                return str(said.get("share", "")) if said["allowed"] else None
            time.sleep(1.5)
        return None

    def window(self) -> APIRouter:
        """Return the screens of the others as if they were of this program.

        So the number of the settings, that is kept as a cookie, works in the same way.
        """
        router = APIRouter()

        # The pages and what they do are those of here: the other one only tells what they show
        @router.get("/pantalla/{computer}/")
        def screen(computer: str) -> HTMLResponse:
            return page(computer, "tv.html")

        @router.get("/pantalla/{computer}/fotos/")
        def photos(computer: str) -> HTMLResponse:
            return page(computer, "explore.html")

        def page(computer: str, name: str) -> HTMLResponse:
            self._find(computer)
            headers = {"Cache-Control": "no-store"}
            return HTMLResponse((STATIC / name).read_text("utf-8"), headers=headers)

        @router.get("/pantalla/{computer}/static/{name:path}")
        def static(name: str) -> FileResponse:
            path = (STATIC / name).resolve()
            if not path.is_relative_to(STATIC.resolve()) or not path.is_file():
                raise HTTPException(404)
            return FileResponse(path, headers={"Cache-Control": "no-cache"})

        @router.api_route("/pantalla/{computer}/{path:path}", methods=["GET", "POST"])
        async def through(computer: str, path: str, request: Request) -> Response:
            body = await request.body() if request.method == "POST" else None
            return await run_in_threadpool(self._fetch, computer, path, request, body)

        return router

    def _fetch(self, computer: str, path: str, request: Request, body: bytes | None) -> Response:
        ip, key = self._find(computer)
        path = urllib.parse.quote(path)
        query = f"?{request.url.query}" if request.url.query else ""
        asked = urllib.request.Request(
            f"http://{ip}:{self._port}/pantalla/{key}/{path}{query}",
            body,
            {name: request.headers[name] for name in SENT if name in request.headers}
            | {"cookie": "; ".join(f"{n}={v}" for n, v in request.cookies.items() if n in OPENS)},
            method=request.method,
        )
        try:
            answer = _DIRECT.open(asked, timeout=15)
        except urllib.error.HTTPError as error:  # also when there is nothing new
            answer = error
        except OSError:
            raise HTTPException(502) from None

        def pieces() -> Iterator[bytes]:
            with answer:
                while piece := answer.read(PIECE):
                    yield piece

        headers = {name: answer.headers[name] for name in KEPT if name in answer.headers}
        headers |= {"content-security-policy": "sandbox", "x-content-type-options": "nosniff"}
        return StreamingResponse(pieces(), answer.status, headers)


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # nobody else is visited


_DIRECT = urllib.request.build_opener(_Stay, urllib.request.ProxyHandler({}))
