"""The screensaver over the network: what the television and the phones ask for.

The same functions serve the tab of the program and the other devices. Those are answered by a
second server that only has the screensaver, never the rest of the program, and only for whoever
knows the key that goes in its address.
"""

import hashlib
import io
import logging
import secrets
import socket
import threading
import time
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Annotated, Any, Literal

import segno
import uvicorn
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .explore import explore
from .media import Media
from .saver import Saver
from .search import TextSearch
from .shell import STATIC

log = logging.getLogger(__name__)
PORT = 8123
CHECK = 5  # seconds


def local_address() -> str:
    """Return the address of this computer in the network of the house."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # nothing is sent: it only finds the way out
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def address(saver: Saver) -> str:
    """Return the address of the settings, for the phones."""
    return f"http://{local_address()}:{PORT}/ajustes/{saver.settings.phone_key}/"


def television_address(saver: Saver) -> str:
    """Return the address for the television."""
    return f"http://{local_address()}:{PORT}/{saver.settings.key}/tv"


def screens_address(saver: Saver) -> str:
    """Return the address for the other screens, that show the same as the television."""
    return f"http://{local_address()}:{PORT}/pantalla/{saver.settings.screen_key}/"


def guests_address(saver: Saver) -> str:
    """Return the address where the guests take the photos home."""
    return f"http://{local_address()}:{PORT}/take/{saver.settings.guest_key}/"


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
            "saw": lambda: saver.saw([int(photo) for photo in value]),
            "unask": lambda: saver.unask(int(value)),
            "keep": lambda: saver.keep([int(photo) for photo in value]),
            "empty": lambda: saver.empty(),
            "again": lambda: saver.start_over(),
            "expect": lambda: saver.expect_guests(**value),
            "until": lambda: saver.stay_until(float(value)),
            "family": lambda: saver.set_usual(value),
            "change": lambda: saver.change(**value),
        }
        if action not in actions:
            raise HTTPException(404)
        try:
            actions[action]()
        except (TypeError, ValueError) as error:
            raise HTTPException(400, str(error)) from None
        return saver.state()

    return router


class _Memory(io.BytesIO):
    """A file that is sent as it is written, so only what is left to send is in memory."""

    sent = 0

    def tell(self) -> int:
        return self.sent + super().tell()

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.sent + super().seek(offset - self.sent if whence == 0 else offset, whence)

    def take(self) -> bytes:
        """Return what was written since the last time."""
        data = self.getvalue()
        self.sent += len(data)
        super().seek(0)
        self.truncate()
        return data


def _pack(files: Iterable[tuple[str, Iterable[Path | None]]]) -> Iterator[bytes]:
    """Write a zip while it is sent, with the first copy of each file that can be read."""
    out = _Memory()
    with zipfile.ZipFile(out, "w") as pack:
        for name, copies in files:
            for path in filter(None, copies):
                try:
                    pack.writestr(f"{name}{path.suffix.lower()}", path.read_bytes())
                    break
                except OSError as error:
                    log.warning("Skipped %s: %s", path, error)
            yield out.take()
    yield out.take()


def _guests(saver: Saver, media: Media) -> APIRouter:
    """Return what the guests reach: the photos kept for them and who is in those.

    If the user allows it, also all the photos of each person.
    """
    router = APIRouter(prefix="/take/{key}")

    def kept(key: str) -> dict[int, Path]:
        photos = saver.kept_for_guests()  # the key changes when they are old
        if not secrets.compare_digest(key.encode(), saver.settings.guest_key.encode()):
            raise HTTPException(404)
        return photos

    def people(photos: Iterable[int]) -> list[dict]:
        return saver.takers() if saver.settings.all_photos else saver.who_is_in(photos)[1]

    def copies(item: int) -> Iterator[Path | None]:
        yield media.original(item)
        yield media.get("preview", item)

    @router.get("/")
    def page(key: str) -> HTMLResponse:
        return HTMLResponse((STATIC / "guests.html").read_text("utf-8"))

    @router.get("/list")
    def photos(key: str, person: int = 0) -> dict:
        found = kept(key)
        every = saver.settings.all_photos
        if every and person:
            some = [
                {"id": i, "who": [person], "year": year, "size": size, "video": False}
                for i, year, size in saver.photos_to_take(person)
            ]
        else:
            who, _ = saver.who_is_in(found)
            some = [
                {
                    "id": i,
                    "who": who.get(i, []),
                    "year": 0,
                    "size": path.stat().st_size,
                    "video": path.suffix == ".mp4",
                }
                for i, path in found.items()
            ]
        dates = saver.dates(photo["id"] for photo in some)
        return {
            "all": every and bool(saver.takers()),
            "people": [{"id": p["id"], "name": p["name"]} for p in people(found)],
            "photos": [photo | {"date": dates.get(photo["id"], "")} for photo in some],
        }

    @router.get("/face/{person}")
    def face(key: str, person: int) -> FileResponse:
        for one in people(kept(key)):
            if one["id"] == person:
                return _send(media.get("face", one["face"]))
        raise HTTPException(404)

    @router.get("/all.zip")
    def everything(key: str, person: int = 0, year: int = 0) -> StreamingResponse:
        found = kept(key)
        if person and saver.settings.all_photos:
            some = [i for i, when, _ in saver.photos_to_take(person) if year in (0, when)]
            files = ((f"Foto {i}", copies(i)) for i in some)
        else:
            who, _ = saver.who_is_in(found)
            files = (
                (f"Foto {i}", [path])
                for i, path in found.items()
                if not person or person in who.get(i, ())
            )
        headers = {"Content-Disposition": 'attachment; filename="Fotos para llevar.zip"'}
        return StreamingResponse(_pack(files), media_type="application/zip", headers=headers)

    @router.get("/{item}/{kind}")
    def photo(key: str, item: int, kind: Literal["thumb", "preview", "file"]) -> FileResponse:
        path = kept(key).get(item)
        if not path and saver.settings.all_photos and saver.photos_to_take(photo=item):
            path = next(filter(None, copies(item)), None)
        if kind == "file":
            return _send(path, f"Foto {item}{path.suffix}" if path else None)
        if path and (kind == "thumb" or path.suffix != ".mp4"):
            path = media.get(kind, item) or path
        return _send(path)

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

    @router.get("/{kind}/{item}")
    def picture(kind: Literal["thumb", "face", "preview"], item: int) -> FileResponse:
        answer = _send(media.get(kind, item))
        answer.headers["Cache-Control"] = "max-age=86400"
        return answer

    return router


def _phones(saver: Saver, media: Media) -> APIRouter:
    """Return the settings for the phones, which may ask for a number the first time."""
    router = APIRouter(prefix=f"/ajustes/{saver.settings.phone_key}")
    one_by_one = threading.Lock()

    def proof() -> str:
        """Return what a phone keeps to show that it knew the number."""
        text = saver.settings.phone_key + saver.settings.pin
        return hashlib.sha256(text.encode()).hexdigest()

    def knows(request: Request) -> bool:
        return not saver.settings.pin or secrets.compare_digest(
            request.cookies.get("pin", "").encode(), proof().encode()
        )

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
        with one_by_one:  # and slowly, so that trying them all takes hours
            if not secrets.compare_digest(value.encode(), saver.settings.pin.encode()):
                time.sleep(1)
                raise HTTPException(403)
        years = 10 * 365 * 24 * 3600
        response.set_cookie("pin", proof(), max_age=years, httponly=True, samesite="strict")
        return True

    for inside in (controls(saver), _pictures(saver, media)):
        router.include_router(inside, dependencies=[Depends(check)])
    return router


def _screens(saver: Saver, media: Media, text: TextSearch) -> APIRouter:
    """Return the page of the television for other screens, that only look unless they are let.

    From there, the photos of the guests can also be searched.
    """

    def check(item: int | None = None) -> None:
        if item is not None and not saver.is_near(item):  # not the rest of the photos
            raise HTTPException(404)

    router = APIRouter(prefix=f"/pantalla/{saver.settings.screen_key}")
    router.include_router(_pictures(saver, media), dependencies=[Depends(check)])
    router.include_router(explore(saver, media, text))

    @router.get("/")
    def screen() -> HTMLResponse:
        headers = {"Cache-Control": "no-store"}
        return HTMLResponse((STATIC / "tv.html").read_text("utf-8"), headers=headers)

    @router.get("/tv/state")
    def look() -> dict:
        page = (STATIC / "tv.html").stat().st_mtime
        return saver.watch(only_look=True) | {
            "page": page,
            "search": bool(saver.takers() or saver.settings.pin),
            "control": saver.settings.screens_control,
        }

    @router.post("/saver/{action}")
    def move(action: Literal["next", "previous"]) -> dict:
        if not saver.settings.screens_control:
            raise HTTPException(403)
        saver.next() if action == "next" else saver.previous()
        return {"current": saver.watch(only_look=True)["slide"]}

    @router.get("/saver/guests.svg")
    def guests_code() -> Response:
        if not saver.settings.code:
            raise HTTPException(404)
        return _draw(guests_address(saver))

    return router


class _Fresh(StaticFiles):
    """Files that the browsers always ask about, so that they never go on with an old version."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        answer = super().file_response(*args, **kwargs)
        answer.headers["Cache-Control"] = "no-cache"
        return answer


def network_app(saver: Saver, media: Media, text: TextSearch) -> FastAPI:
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
    def watch() -> dict:
        # The television loads the page again when the program is updated
        return saver.watch() | {"page": (STATIC / "tv.html").stat().st_mtime}

    app.include_router(inside)
    phones = f"/ajustes/{saver.settings.phone_key}"
    screens = f"/pantalla/{saver.settings.screen_key}"
    for place in ("/take", phones, screens, f"/{saver.settings.key}"):  # before the keys
        app.mount(f"{place}/static", _Fresh(directory=STATIC))
    app.include_router(_phones(saver, media))
    app.include_router(_screens(saver, media, text))
    app.include_router(_guests(saver, media))
    return app


class Network:
    """Runs that server while the screensaver is on, and again if it stops."""

    def __init__(self, saver: Saver, media: Media, text: TextSearch, port: int = PORT) -> None:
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
        if on and not (self._watcher and self._watcher.is_alive()):
            self._watcher = threading.Thread(target=self._watch, daemon=True)
            self._watcher.start()

    def _watch(self) -> None:
        """Keep it answering: the port may be taken at first, or lost when the computer sleeps."""
        while self._saver.settings.on:
            if not self._answers():
                self._stop()
                self._start()
            time.sleep(CHECK)
        self._stop()

    def _answers(self) -> bool:
        if not (self._thread and self._thread.is_alive()):
            return False
        try:
            socket.create_connection(("127.0.0.1", self._port), timeout=5).close()
            return True
        except OSError:
            return False

    def _start(self) -> None:
        app = network_app(self._saver, self._media, self._text)
        options = uvicorn.Config(
            app, "0.0.0.0", self._port,
            log_config=None, access_log=False, timeout_graceful_shutdown=2,
        )  # fmt: skip
        self._server = uvicorn.Server(options)
        self._thread = threading.Thread(target=self._run, args=(self._server,), daemon=True)
        self._thread.start()

    def _stop(self) -> None:
        if self._server and self._thread:
            self._server.should_exit = True
            self._thread.join(5)

    def _run(self, server: uvicorn.Server) -> None:
        try:
            server.run()
        except SystemExit:  # how uvicorn says that the port is taken
            log.warning("Port %s is taken", self._port)
