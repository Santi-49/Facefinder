"""The screensaver over the network: what the television and the phones ask for.

The same functions serve the tab of the program and the other devices. Those are answered by a
second server that only has the screensaver, never the rest of the program, and only for whoever
knows the key that goes in its address.
"""

import hashlib
import hmac
import io
import logging
import secrets
import socket
import threading
import time
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal

import segno
import uvicorn
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import disk, guard, polite, safe
from .explore import Pins, explore
from .media import Media
from .nearby import HOUSE_PORT, PORT, SAFE_PORT, Doors, door, local_address
from .saver import BORROWED, Saver
from .search import TextSearch
from .share import Sharing
from .shell import STATIC

log = logging.getLogger(__name__)
CHECK = 5  # seconds


def address(saver: Saver) -> str:
    """Return the address of the settings, for the phones."""
    return f"http://{local_address()}:{PORT}/ajustes/{saver.settings.phone_key}/"


def television_address(saver: Saver) -> str:
    """Return the address for the television."""
    return f"http://{local_address()}:{PORT}/{saver.settings.gate_key or saver.settings.key}/tv"


def screens_address(saver: Saver) -> str:
    """Return the address for the other screens, that show the same as the television."""
    return f"http://{local_address()}:{PORT}/pantalla/{saver.settings.screen_key}/"


def guests_address(saver: Saver) -> str:
    """Return the address for the guests. It is the same page, but only until the next morning."""
    return f"http://{local_address()}:{PORT}/pantalla/{saver.settings.guest_key}/"


def _draw(link: str) -> Response:
    out = io.BytesIO()
    segno.make(link, error="m").save(out, kind="svg", scale=8, border=2, light="#fff")
    headers = {"Cache-Control": "no-store"}
    return Response(out.getvalue(), media_type="image/svg+xml", headers=headers)


def controls(saver: Saver) -> APIRouter:
    """Return what the controls use, in the program and in the phones."""
    router = APIRouter(prefix="/saver")

    @router.get("/state")
    def state() -> dict:
        return saver.state()

    @router.get("/trips")
    def trips() -> list[dict]:
        return saver.list_trips()

    @router.get("/qr.svg")
    def code() -> Response:
        return _draw(address(saver))

    @router.get("/screens")
    def screens() -> str:
        return screens_address(saver)

    @router.get("/screens.svg")
    def screens_code() -> Response:
        return _draw(screens_address(saver))

    @router.get("/guests.svg")
    def guests_code() -> Response:
        saver.kept()  # the key changes when the photos are old
        return _draw(guests_address(saver))

    @router.post("/estimate")
    def estimate(value: Annotated[dict, Body(embed=True)]) -> dict[str, int]:
        try:
            people = [int(person) for person in value["people"]]
            return saver.estimate(people, float(value["since"]), float(value["until"]))
        except (KeyError, TypeError, ValueError) as error:
            raise HTTPException(400, str(error)) from None

    @router.post("/{action}")
    def act(action: str, value: Annotated[Any, Body(embed=True)] = None) -> dict:
        actions = {
            "next": lambda: saver.next(),
            "previous": lambda: saver.previous(),
            "pause": lambda: saver.pause(bool(value)),
            "reject": lambda: saver.reject(int(value)),
            "accept": lambda: saver.reject(int(value), unwanted=False),
            "people": lambda: saver.show_people([int(person) for person in value]),
            "saw": lambda: saver.saw(value),
            "unask": lambda: saver.unask(int(value)),
            "code": lambda: saver.show_code(bool(value)),
            "keep": lambda: saver.keep([int(photo) for photo in value]),
            "empty": lambda: saver.empty(),
            "stop": lambda: saver.stop_playing(),
            "visitors": lambda: saver.receive(list(value["names"]), float(value["until"])),
            "again": lambda: saver.start_over(),
            "again-guests": lambda: saver.start_over_for_guests(),
            "forget": lambda: saver.forget_since(float(value)),
            "expect": lambda: saver.expect_guests(**value),
            "until": lambda: saver.stay_until(float(value)),
            "family": lambda: saver.set_usual(value),
            "change": lambda: saver.change(**value),
            "take": lambda: saver.take(),
            "alone": lambda: saver.leave_alone(),
            "rest": lambda: saver.rest(str(value["ip"]), bool(value["on"])),
            "disk": lambda: saver.hear_disk(dict(value)),
            "use-disk": lambda: saver.use_disk(value is not None, int(value or 0)),
        }
        if action not in actions:
            raise HTTPException(404)
        try:
            actions[action]()
        except (KeyError, TypeError, ValueError) as error:
            raise HTTPException(400, str(error)) from None
        return saver.state()

    return router


def _send(path: Path | None, name: str | None = None) -> FileResponse:
    if not path:
        raise HTTPException(404)
    return FileResponse(path, filename=name)


def _pictures(saver: Saver, media: Media) -> APIRouter:
    router = APIRouter(prefix="/media")

    @router.get("/clip/{item}")
    def clip(item: int) -> FileResponse:
        path = saver.clip_path(item)
        return _send(path if path.exists() else None)  # it sends only the part asked for

    @router.get("/film/{item}")
    def film(item: int, copy: bool = False) -> FileResponse:
        return _send(saver.mend(item) if copy else saver.film_path(item))

    @router.get("/{kind}/{item}")
    def picture(kind: Literal["thumb", "face", "preview"], item: int) -> FileResponse:
        borrowed = saver.borrowed(item) if item >= BORROWED else None
        answer = _send(borrowed or media.get(kind, item))
        answer.headers["Cache-Control"] = "max-age=86400"
        return answer

    return router


def _proof(saver: Saver) -> str:
    """Return what a phone keeps to show that it knew the number."""
    # With a secret of this computer: else, who has the link could try all the numbers at once
    text = f"{saver.settings.phone_key}|{saver.settings.pin}"
    return hmac.new(saver.secret, text.encode(), hashlib.sha256).hexdigest()


def _remember(saver: Saver, response: Response) -> None:
    """Leave the proof in a device. Also for when its page is opened from another app."""
    years = 10 * 365 * 24 * 3600
    response.set_cookie("pin", _proof(saver), max_age=years, httponly=True, samesite="lax")


def _is_ours(saver: Saver, request: Request) -> bool:
    """Tell whether somebody has written the number of the settings in this device."""
    known = request.cookies.get("pin", "").encode()
    return bool(saver.settings.pin) and secrets.compare_digest(known, _proof(saver).encode())


def _phones(saver: Saver, media: Media) -> APIRouter:
    """Return the settings for the phones, which may ask for a number the first time."""
    router = APIRouter(prefix=f"/ajustes/{saver.settings.phone_key}")
    pins = Pins(saver)

    def knows(request: Request) -> bool:
        return not saver.settings.pin or _is_ours(saver, request)

    def check(request: Request) -> None:
        if not knows(request):
            raise HTTPException(403)

    @router.get("/")
    def phone(request: Request) -> HTMLResponse:
        name = "phone.html" if knows(request) else "pin.html"
        headers = {"Cache-Control": "no-store"}
        return HTMLResponse((STATIC / name).read_text("utf-8"), headers=headers)

    @router.post("/pin")
    def enter(response: Response, value: Annotated[str, Body(embed=True)]) -> bool:
        pins.check(value)
        _remember(saver, response)
        return True

    for inside in (controls(saver), _pictures(saver, media)):
        router.include_router(inside, dependencies=[Depends(check)])
    return router


def _screens(saver: Saver, media: Media, text: TextSearch) -> APIRouter:
    """Return the page of the television for other screens, that only look unless they are let.

    From there, the photos of the guests can also be searched.
    """

    def is_same(key: str, other: str) -> bool:
        return bool(other) and secrets.compare_digest(key.encode(), other.encode())

    def door(key: str) -> None:
        if is_same(key, saver.settings.screen_key):
            return
        saver.kept()  # the key of the guests changes when the photos are old
        if not is_same(key, saver.settings.guest_key):
            raise HTTPException(404)

    def is_late(key: str) -> bool:
        """Tell whether it is the link of some guests who have gone."""
        return saver.is_over and not is_same(key, saver.settings.screen_key)

    def check(key: str, item: int | None = None, kind: str = "") -> None:
        # Not the rest of the photos, nor the faces: the number of one is not that of its photo
        if kind == "face" or item is not None and (is_late(key) or not saver.is_near(item)):
            raise HTTPException(404)

    def may_control(key: str, request: Request) -> bool:
        """Tell whether it can change the television: ours always, and the others if they may."""
        ours = _is_ours(saver, request)
        return ours or (saver.settings.screens_control and not is_late(key))

    def takers(key: str) -> list[dict]:
        """Return whose photos can be searched. Who has gone does not see those of who comes."""
        others = saver.has_others_coming and not is_same(key, saver.settings.screen_key)
        return [] if others else saver.takers()

    router = APIRouter(prefix="/pantalla/{key}", dependencies=[Depends(door)])

    @router.get("/media/file/{item}", dependencies=[Depends(check)])
    def file(item: int) -> FileResponse:
        path = media.original(item) or media.get("preview", item)
        return _send(path, f"Foto {item}{path.suffix.lower()}" if path else None)

    router.include_router(_pictures(saver, media), dependencies=[Depends(check)])
    ours = partial(_is_ours, saver), partial(_remember, saver)
    router.include_router(explore(saver, media, text, takers, may_control, *ours))

    @router.get("/")
    def screen() -> HTMLResponse:
        headers = {"Cache-Control": "no-store"}
        return HTMLResponse((STATIC / "tv.html").read_text("utf-8"), headers=headers)

    @router.get("/tv/state")
    def look(key: str, control: Annotated[bool, Depends(may_control)]) -> dict:
        page = (STATIC / "tv.html").stat().st_mtime
        free = saver.settings.all_photos and takers(key)
        state = saver.watch(only_look=True) | {
            "page": page,
            "search": "open" if free else "locked" if saver.settings.pin else "",
            "control": control,
            "over": is_late(key),
        }
        state.pop("visitors", None)
        return state | {"slide": None, "next": []} if state["over"] else state

    @router.get("/tv/past")
    def past(key: str) -> list[dict | None]:
        return [] if is_late(key) else saver.past()

    @router.post("/saver/{action}")
    def move(
        control: Annotated[bool, Depends(may_control)],
        action: Literal["next", "previous", "pause"],
        value: Annotated[Any, Body(embed=True)] = None,
    ) -> dict:
        if not control:
            raise HTTPException(403)
        if action == "pause":
            saver.pause(bool(value))
        elif action == "next":
            saver.next()
        else:
            saver.previous()
        return {"current": saver.watch(only_look=True)["slide"]}

    @router.get("/saver/guests.svg")
    def guests_code() -> Response:
        if not saver.shows_code:
            raise HTTPException(404)
        return _draw(guests_address(saver))

    return router


class _Fresh(StaticFiles):
    """Files that the browsers always ask about, so that they never go on with an old version."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        answer = super().file_response(*args, **kwargs)
        answer.headers["Cache-Control"] = "no-cache"
        return answer


def network_app(
    saver: Saver,
    media: Media,
    text: TextSearch,
    doors: Doors | None = None,
    sharing: Sharing | None = None,
) -> FastAPI:
    """Create the server for the other devices."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    # The address of the television is never shown, so it needs no number
    inside = APIRouter(prefix=f"/{saver.settings.key}")
    inside.include_router(controls(saver))
    inside.include_router(_pictures(saver, media))

    @inside.get("/")
    def old_address() -> RedirectResponse:
        return RedirectResponse(address(saver))

    @inside.get("/tv")
    def television() -> HTMLResponse:
        return HTMLResponse((STATIC / "tv.html").read_text("utf-8"))

    @inside.get("/tv/state")
    def watch(request: Request, video: int = 0, second: float = 0, app: int = 0) -> dict:
        leads = saver.hear(request.client.host, app)
        if video and leads:
            saver.reached(video, second)
        # The television loads the page again when the program is updated
        page = (STATIC / "tv.html").stat().st_mtime
        return saver.watch(television=request.client.host) | {
            "page": page,
            "leads": leads,
            "go": saver.gone_to,
            "cast": saver.state()["cast_id"],
            "disk": saver.disk_wish,
            "disk_mark": saver.disk_mark,
            "alone": saver.goes_alone,
            "allowed": saver.settings.screens_control,
        }

    @inside.post("/tv/rest")
    def rest(request: Request, value: Annotated[bool, Body(embed=True)]) -> bool:
        """Show only the time in the television that asks for it, or the photos again."""
        return saver.rest(request.client.host, value)

    @inside.get("/tv/wants")
    def wants(request: Request) -> bool:
        return saver.wants(request.client.host)

    others = sharing.televisions if sharing else lambda: []
    inside.include_router(disk.serve(saver, media, others), prefix="/tv/disk")
    if doors:
        let = sharing.let if sharing else None
        app.include_router(
            door(doors, lambda: saver.settings.screen_key, lambda: saver.is_watched, let)
        )
    if sharing:
        app.include_router(sharing.door())
    app.include_router(inside)
    phones = f"/ajustes/{saver.settings.phone_key}"
    for place in ("/pantalla/{key}", phones, f"/{saver.settings.key}"):  # before the keys
        app.mount(f"{place}/static", _Fresh(directory=STATIC))
    app.include_router(_phones(saver, media))
    app.include_router(_screens(saver, media, text))
    app.add_middleware(
        guard.NewKey,
        old=saver.settings.key,
        new=lambda: saver.settings.gate_key,
        is_television=saver.is_television,
    )
    app.add_middleware(guard.NotTooMuch, knows=sharing.knows if sharing else lambda _: False)
    return app


class Network:
    """Runs that server while the screensaver is on, and again if it stops."""

    def __init__(
        self,
        saver: Saver,
        media: Media,
        text: TextSearch,
        port: int = PORT,
        doors: Doors | None = None,
        sharing: Sharing | None = None,
    ) -> None:
        self._doors, self._sharing = doors, sharing
        self._saver = saver
        self._media = media
        self._text = text
        self._port = port
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._watcher: threading.Thread | None = None

    def set(self, on: bool) -> None:
        """Turn the screensaver on or off for the other devices."""
        if on and not self._saver.settings.key:
            self._saver.settings.key = secrets.token_urlsafe(6)
        self._saver.turn_on(on)
        if on:
            self.open()

    def open(self) -> None:
        """Answer the other devices."""
        if not (self._watcher and self._watcher.is_alive()):
            self._watcher = threading.Thread(target=self._watch, daemon=True)
            self._watcher.start()

    def _watch(self) -> None:
        """Keep it answering: the port may be taken at first, or lost when the computer sleeps."""
        while self._is_needed():
            if not self._answers():
                self._stop()
                self._start()
            time.sleep(CHECK)
        self._stop()

    def _is_needed(self) -> bool:
        return self._saver.settings.on

    def _app(self) -> FastAPI:
        return network_app(self._saver, self._media, self._text, self._doors, self._sharing)

    def _answers(self) -> bool:
        if not (self._thread and self._thread.is_alive()):
            return False
        try:
            socket.create_connection(("127.0.0.1", self._port), timeout=5).close()
            return True
        except OSError:
            return False

    def _start(self) -> None:
        app = self._app()
        options = uvicorn.Config(
            app, "0.0.0.0", self._port,
            log_config=None, access_log=False, timeout_graceful_shutdown=2,
        )  # fmt: skip
        self._prepare(options)
        self._server = uvicorn.Server(options)
        self._thread = threading.Thread(target=self._run, args=(self._server,), daemon=True)
        self._thread.start()

    def _prepare(self, options: uvicorn.Config) -> None:
        """Change how it answers, before it starts."""

    def _stop(self) -> None:
        if self._server and self._thread:
            self._server.should_exit = True
            self._thread.join(5)

    def _run(self, server: uvicorn.Server) -> None:
        polite.lead()
        try:
            server.run()
        except SystemExit:  # how uvicorn says that the port is taken
            log.warning("Port %s is taken", self._port)


class House(Network):
    """The same for the other computers, but always, as they do not need the screensaver."""

    def __init__(
        self, saver: Saver, doors: Doors, sharing: Sharing, port: int = HOUSE_PORT
    ) -> None:
        super().__init__(saver, None, None, port, doors, sharing)

    def _is_needed(self) -> bool:
        return True

    def _app(self) -> FastAPI:
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        saver = self._saver
        watching = partial(getattr, saver, "is_watched")
        app.include_router(
            door(self._doors, lambda: saver.settings.screen_key, watching, self._sharing.let,
                 lambda: saver.settings.on)
        )  # fmt: skip
        app.include_router(self._sharing.door())
        app.add_middleware(guard.NotTooMuch, knows=self._sharing.knows)
        return app


class SafeHouse(House):
    """The same for those already paired, so that nobody else can listen: see safe.py."""

    def __init__(self, saver: Saver, doors: Doors, sharing: Sharing, port: int = SAFE_PORT) -> None:
        super().__init__(saver, doors, sharing, port)

    def _prepare(self, options: uvicorn.Config) -> None:
        options.load()
        options.ssl = safe.answer_with(self._sharing.key_of)
