"""The interface. It runs on this computer only."""

import asyncio
import contextlib
import ctypes
import gc
import importlib.util
import json
import logging
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Body, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from nicegui import Client, app, core, run, ui
from nicegui import native as native_window
from nicegui.native import find_open_port
from PIL import Image

from . import (
    config,
    db,
    drives,
    externals,
    faraway,
    feasts,
    firewall,
    guard,
    idle,
    journal,
    move,
    pages,
    polite,
    remind,
    saver_web,
    splash,
    stall,
    starts,
    startup,
    televisions,
    toast,
    window,
)
from .about import about_page
from .atlas import map_page
from .backup_page import LAST, backup_page
from .cast import CastError, clean_id, explain_notice, is_ready, open_app
from .copies import copies_section
from .db import read_setting
from .disks import Disks
from .drive_page import drive_page
from .fetch import Fetcher
from .folders import find_absent, find_moved, list_folders
from .labels import Labels
from .letters import Letters
from .live import Live
from .lookup import lookup_page
from .media import Media
from .nearby import HOUSE_PORT, Doors, Nearby, computer_name
from .notices import Notice, Notices
from .processing import Processor
from .resume import Resumer
from .saver import Saver
from .saver_web import (
    PORT,
    House,
    Network,
    SafeHouse,
    controls,
    local_address,
    television_address,
)
from .settings import library_page, settings_page
from .share import ShareError, Sharing
from .shell import STATIC, Library, html, page
from .television import (
    NotArrivingError,
    NotPairedError,
    Television,
    TelevisionError,
    find_adb,
    list_televisions,
    set_up,
)
from .tour import tour_page
from .trips import Trips
from .trips_page import Filter, trip_page, trips_page
from .update import Updater
from .upgrade import upgrade
from .watch import Watch

log = logging.getLogger(__name__)


IN_USE = 60  # seconds since the last touch of the keyboard or the mouse
READERS = 2  # copies made at once: more only make a hard disk slower
LIVE_EVERY = 15  # seconds between two times that it says that it is still live
FOLLOW_EVERY = 300  # seconds between two looks at which television is here
DISKS_EVERY = 10  # seconds between two looks at whether the folders are there
HOURS_EVERY = 300  # seconds between two looks for photos taken after midnight
LOOK_EVERY = 3600  # seconds between two looks for new photos
PATIENCE = 0.4  # seconds that a page waits for a picture
# When the television fails in a way that nobody foresaw. The details are in the log
NO_ANSWER = "No se ha podido. Comprueba que la tele está encendida y vuelve a probar."


def build(lib: Library) -> None:
    """Register the pages and the pictures."""
    app.add_static_files("/static", STATIC)
    readers = ThreadPoolExecutor(READERS)  # of their own, so that the pages never wait for them
    turn = asyncio.Semaphore(READERS)
    making: set[tuple[str, int]] = set()

    async def make(kind: str, item: int) -> None:
        """Make a copy. If the disk is slow, the page goes on without it and asks again."""
        later = HTTPException(503, headers={"Cache-Control": "no-store"})
        if (kind, item) in making:
            raise later
        try:
            async with asyncio.timeout(PATIENCE):
                await turn.acquire()
        except TimeoutError:
            raise later from None

        def finish(_) -> None:
            making.discard((kind, item))
            turn.release()

        making.add((kind, item))
        job = asyncio.get_running_loop().run_in_executor(readers, lib.media.get, kind, item)
        job.add_done_callback(finish)
        done, _ = await asyncio.wait([job], timeout=PATIENCE)
        if not done:
            raise later
        if job.result() is None:
            raise HTTPException(404)

    @app.get("/media/video/{item}")
    def video(item: int, request: Request) -> Response:
        copy = lib.media.path("film", item).with_suffix(".mp4")
        path = copy if copy.exists() else lib.media.original(item) or lib.media.name_arrived(item)
        if path and path.exists():
            return FileResponse(path)  # it sends only the part that is asked for
        coming = lib.media.arriving.get(item)
        if not coming:
            raise HTTPException(404)
        asked = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("range", "bytes=0-"))
        at = int(asked[1]) if asked else 0
        if at >= coming.total:
            raise HTTPException(416, headers={"Content-Range": f"bytes */{coming.total}"})
        try:
            data = coming.read(at)
        except OSError:
            raise HTTPException(502) from None
        if asked and asked[2]:
            data = data[: int(asked[2]) - at + 1]
        said = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
            "Content-Range": f"bytes {at}-{at + len(data) - 1}/{coming.total}",
        }
        # The window asks for the rest by itself, when it is going to need it
        return Response(data, 206, said, media_type=mimetypes.guess_type(path)[0] or "video/mp4")

    @app.get("/media/{kind}/{item}")
    async def picture(kind: Literal["thumb", "face", "preview"], item: int) -> FileResponse:
        path = lib.media.path(kind, item)
        if not path.exists():
            await make(kind, item)
        return FileResponse(path, headers={"Cache-Control": "max-age=3600"})

    @ui.page("/", title="Fotos")
    def photos(request: Request) -> Response | None:
        if getattr(app.state, "waits_bar", False):
            # The window asks for its page again as soon as it has its own bar: see take_bar. With
            # many photos, drawing it for nothing took seconds
            app.state.waits_bar = False
            return HTMLResponse("<script>setTimeout(() => location.reload(), 5000)</script>")
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Fotos")
            return
        pages.photos_page(lib, pages.Search.read(lib, request.query_params))

    @ui.page("/mapa", title="Mapa")
    def atlas(request: Request) -> None:
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Mapa")
            return
        map_page(lib, pages.Search.read(lib, request.query_params))

    @ui.page("/foto", title="Buscar con una foto")
    def lookup() -> None:
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Fotos")
            return
        lookup_page(lib)

    @ui.page("/personas", title="Personas")
    def everyone(hasta: int = pages.GROUPS_SHOWN, nombrar: int | None = None) -> None:
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Personas")
            return
        pages.people_page(lib, hasta, None if nombrar is None else bool(nombrar))

    @ui.page("/persona/{person}", title="Persona")
    def person(person: int) -> None:
        pages.person_page(lib, person)

    @ui.page("/viajes", title="Viajes")
    async def journeys(request: Request) -> None:
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Viajes")
            return
        await trips_page(lib, Filter.read(lib, request.query_params))

    @ui.page("/viaje", title="Viaje")
    async def journey(cual: str = "") -> None:
        await trip_page(lib, cual)

    @ui.page("/procesar", title="Actividad")
    def processing() -> None:
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Actividad")
            return
        pages.activity_page(lib, copies_section)

    @ui.page("/biblioteca", title="Dispositivos")  # as it was called before
    @ui.page("/dispositivos", title="Dispositivos")
    def library() -> None:
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Dispositivos")
            return
        library_page(lib)

    @ui.page("/copia", title="Copia de seguridad")
    def copies(
        solo: bool = False, ahora: bool = False, en: str = "", recuperar: bool = False
    ) -> None:
        going = lib.copier and (lib.copier.running or lib.copier.text or lib.copier.found)
        halfway = db.read_setting(lib.con, remind.LEFT, {})
        if not (solo or ahora or en or recuperar or going or halfway) and list_folders(lib.con):
            ui.navigate.to("/disco")  # to prepare one there is only that page
            return
        place = db.read_setting(lib.con, LAST, {}).get("place") if ahora else en
        backup_page(lib, lib.to_copy if solo else None, Path(place) if place else None,
                    recuperar)  # fmt: skip

    @ui.page("/disco", title="Preparar un disco")
    def drive(para: str = "", en: str = "", ahora: bool = False) -> None:
        if not list_folders(lib.con):
            ui.navigate.to("/")
            return
        last = db.read_setting(lib.con, LAST, {}).get("place") if ahora else ""
        last = last or (en if en != "tele" else "")
        drive_page(lib, para == "tele", en == "tele", Path(last) if last else None)

    @ui.page("/como-funciona", title="Cómo funciona")
    def about() -> None:
        about_page(lib)

    @ui.page("/tutorial", title="Tutorial")
    def tutorial(en: int = 1) -> None:
        tour_page(lib, en)

    @ui.page("/ajustes", title="Ajustes")
    def general() -> None:
        settings_page(lib)

    def find_reminder(database: Path) -> remind.Reminder | None:
        con = db.connect(database)
        try:
            return remind.look(con)
        finally:
            con.close()

    def read_hours() -> None:
        """Know which photos are of after midnight, for the feasts. They are read only once."""
        con = db.connect(lib.database)
        try:
            if read := feasts.read_hours(con):
                log.info("Read the hour of %d photos", read)
        finally:
            con.close()

    async def look_at_hours() -> None:
        if not lib.work.running:
            await run.io_bound(read_hours)

    app.timer(HOURS_EVERY, look_at_hours, immediate=False)
    app.timer(5, lib.learn)
    app.timer(3, Resumer(lib).look)
    app.timer(60, lib.text.rest_if_unused)
    # What is already waiting to be sent or copied goes first
    app.timer(3, lambda: idle.look(lib.work, lib.con, not lib.absent and not lib.is_copying()))

    def look_at_disks(database: Path) -> tuple[bool, list[externals.External], list[faraway.Far]]:
        con = db.connect(database)
        try:
            connected = externals.list_connected()
            changed = externals.look(con, connected)
            disks = externals.list_disks(con, connected)
            if lib.sharing:
                disks = lib.disks.merge(con, disks)
                lib.reach.look(con, disks, *lib.sharing.list_places(), lib.sharing.place_of(con))
            else:
                lib.reach.look(con, disks, list)
            return changed, disks, faraway.look(con, lib.sharing, disks)
        finally:
            con.close()

    def tend_disks(database: Path) -> bool:
        """Bring up to date what is written in the disks. It can take long the first time."""
        con = db.connect(database)
        try:
            connected = externals.list_connected()
            disks = externals.list_disks(con, connected)
        finally:
            con.close()
        return lib.disks.look(connected, disks)

    async def look_after_disks() -> None:
        if lib.disks and await run.io_bound(tend_disks, lib.database):
            lib.work.look_again()  # there are folders of a disk that comes for the first time

    async def look_for_disks() -> None:
        """Notice that a disk is not plugged in. One of the network can take long to say so."""
        paths = lib.con.execute("SELECT path FROM folders WHERE active").fetchall()
        before = lib.absent
        await run.io_bound(drives.look_for_unplugged)
        lib.absent = await run.io_bound(find_absent, [Path(path) for (path,) in paths])
        found = await run.io_bound(look_at_disks, lib.database)
        moved, lib.externals, lib.far = found
        lib.near = faraway.list_near(lib.sharing)
        if moved:  # a folder may be under another letter
            paths = lib.con.execute("SELECT path FROM folders WHERE active").fetchall()
            lib.absent = await run.io_bound(find_absent, [Path(path) for (path,) in paths])
        if set(before) - set(lib.absent):
            lib.work.look_again()  # it may have new photos, or some that were being processed
        if lib.saver:
            await run.io_bound(lib.saver.miss, lib.absent)  # it may be reading all the photos
        lib.reminder = await run.io_bound(find_reminder, lib.database)

    app.timer(DISKS_EVERY, look_for_disks)
    app.timer(DISKS_EVERY, look_after_disks)


def launch(native: bool = True, hidden: bool = False) -> None:
    """Open the interface in its own window, in none until it is asked for, or in the browser."""
    app.state.opened = False
    if _is_open():
        return
    try:
        app.state.lock = move.only_one(PORT)  # until the process ends, not only its window
        _launch(native, hidden)
    except move.AlreadyOpenError:  # it has just been opened twice, or it does not answer
        if not _is_open():
            text = "Facefinder ya está abierto. Búscalo abajo, en la barra de tareas."
            log.warning("It is already open, but it does not answer")
            _say(text)
    except Exception as error:
        if app.state.opened:  # it was closing, and a message would only stop the new version
            log.warning("Facefinder did not close well", exc_info=True)
            return
        log.exception("Facefinder could not start")
        _say(f"No se ha podido abrir. Reinicia el ordenador y vuelve a probar.\n\n{error}")
        raise


def _say(text: str) -> None:
    """Tell something when there is no window yet."""
    splash.close()
    if sys.platform == "win32":  # there may be no console to read this in
        ctypes.windll.user32.MessageBoxW(0, text, "Facefinder", 0x40)
    else:
        print(text)


def _is_open() -> bool:
    """Tell whether another one is open and, if so, leave it in front of the user."""
    if sys.platform == "win32":  # only whoever has just been clicked may give the front away
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
    try:
        address = move.call_open_one()
    except move.AlreadyOpenError:
        return False
    if address:
        webbrowser.open(address)
    return True


def is_large(con: sqlite3.Connection) -> bool:
    """Tell whether the window was in all the screen the last time, as it is at first."""
    return read_setting(con, "window_large", True)


def build_door(lib: Library) -> None:
    """Come to the front when the program is opened again, and do what its own bar asks for."""
    was_large = is_large(lib.con)

    def remember(large: bool) -> None:
        nonlocal was_large
        was_large = large
        with lib.con:
            lib.con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('window_large', ?)", (json.dumps(large),)
            )

    @app.post("/window/{action}")
    def move(action: Literal["ready", "minimize", "maximize", "close"]) -> None:
        ours = app.native.main_window
        if action == "ready":
            app.state.start.reach("bar")
            app.state.waits_bar = False
            lib.own_bar = True
        elif ours and action == "minimize":
            ours.minimize()
        elif ours and action == "maximize":
            ours.restore() if was_large else ours.maximize()
        elif ours:
            ours.destroy()  # what happens then is in window.Keeper

    app.native.on("maximized", lambda: remember(True))
    app.native.on("restored", lambda: remember(False))

    @app.post("/facefinder/ven")
    def come() -> bool:
        ours = app.native.main_window
        if not ours:
            return False  # it is in the browser
        if lib.open_window():
            return True
        window.bring_front()
        return True


def go_to(lib: Library, address: str = "/") -> None:
    """Leave a page in front of the user, in the window that there is or in another one."""
    if lib.open_window(address):
        return
    for client in list(Client.instances.values()):
        if client.has_socket_connection:
            client.run_javascript(f"location.href = {json.dumps(address)}")
    window.bring_front()


def tell_outside(lib: Library, tray: window.Tray) -> None:
    """Use the notices of Windows for what happens while nobody looks at the program."""

    def show(notice: Notice, ticket: str) -> None:
        def ask_windows() -> None:
            buttons = [(button.text, bool(button.do)) for button in notice.buttons]
            text = toast.write(notice.title, notice.text, buttons, ticket, notice.picture)
            if not toast.show(text, notice.kind, notice.minutes):
                tray.say(f"{notice.title}. {notice.text}")

        threading.Thread(target=ask_windows, daemon=True).start()

    def register() -> None:
        icon = config.CACHE_DIR / "icon.png"
        try:
            with Image.open(STATIC / "facefinder.ico") as image:
                image.convert("RGBA").save(icon)
            toast.register(icon)
        except OSError:
            log.warning("The notices could not be prepared", exc_info=True)

    app.on_startup(lambda: threading.Thread(target=register, daemon=True).start())
    notices = Notices(lib.con, show, window.is_in_front, lambda: go_to(lib))
    watch = Watch(lib, lib.saver, notices, lambda address: go_to(lib, address))

    @app.post("/facefinder/aviso/{ticket}/{number}")
    async def press(ticket: str, number: int) -> bool:
        """Do what was chosen in a notice. One that is not known only opens the program."""
        if not await notices.press(ticket, number):
            go_to(lib)
        return True

    app.timer(5, watch.look)


def keep_window(lib: Library, hidden: bool) -> None:
    """Let the program go on without its window, with an icon next to the clock."""

    def stays() -> bool:
        con = db.connect(config.DB_PATH)  # it is asked from another thread
        try:
            return bool(list_folders(con)) and startup.stays(con)
        finally:
            con.close()

    def alone() -> None:
        """Leave only what the television and the other computers need."""
        tray.set(True)
        lib.live.stop()  # nobody can move on from here any more
        con = db.connect(config.DB_PATH)
        with con:
            new = con.execute("INSERT OR IGNORE INTO settings VALUES ('stays_told', 1)").rowcount
        con.close()
        if new:
            tray.say("Sigue en segundo plano, para la tele y los otros ordenadores. Desde este"
                     " icono se vuelve a abrir o se cierra del todo.")  # fmt: skip
        core.loop.call_soon_threadsafe(rest)

    def rest() -> None:
        lib.text.rest()
        lib.con.execute("PRAGMA shrink_memory")
        gc.collect()
        window.give_back()

    def show(address: str = "") -> bool:
        opened = keeper.open(address)
        if opened:
            tray.set(False)
        return opened

    keeper = window.Keeper(stays, hidden)
    keeper.closed = alone

    def was_large() -> bool:
        con = db.connect(config.DB_PATH)  # it is asked from another thread
        try:
            return is_large(con)
        finally:
            con.close()

    keeper.is_large = was_large
    tray = window.Tray(STATIC / "facefinder.ico", show, keeper.leave)
    if hidden:
        tray.set(True)
    native_window.activate = keeper.activate  # as ui.run calls it
    lib.leave, lib.open_window = keeper.leave, show
    lib.has_window = lambda: keeper.is_open

    def look_for_new() -> None:
        if not lib.work.running:
            lib.work.check_folder()

    app.timer(LOOK_EVERY, look_for_new, immediate=False)
    tell_outside(lib, tray)


def build_saver(lib: Library, saver: Saver, network: Network) -> None:
    """Register the tab of the screensaver."""

    @app.post("/saver/on")  # only here: the other devices cannot turn it on or off
    def turn(value: Annotated[bool, Body(embed=True)]) -> dict:
        network.set(value)
        return saver.state()

    @app.get("/saver/pin")
    def tell_pin() -> str:
        """Return the number for the phones, only to this computer."""
        return saver.settings.pin

    @app.post("/saver/tv")
    def set_television(
        value: Annotated[str, Body()],
        code: Annotated[str, Body()] = "",
        port: Annotated[int | None, Body()] = None,
    ) -> dict:
        """Install it on the television. The new ones ask first for the code that they show."""
        con = db.connect(config.DB_PATH)
        try:
            if code:
                Television(find_adb(config.CACHE_DIR), value.strip()).pair(code, port)
            if not saver.settings.on:
                network.set(True)  # or the television would find nobody here
            since = time.time()
            set_up(con, config.CACHE_DIR, value.strip(), television_address(saver))
            televisions.remember(con, value.strip())
            televisions.note_let(con, value.strip())
            saver.was_let_in()
            saver.rest(value.strip(), False)
            take_back()
            if not televisions.arrives(since, partial(saver.has_asked, value.strip())):
                return explain_not_arriving()
        except NotPairedError as error:
            return {"problem": str(error), "pair": True}
        except TelevisionError as error:
            return {"problem": str(error), "pair": bool(code)}
        except Exception:
            log.exception("The television could not be set up")
            return {"problem": NO_ANSWER}
        finally:
            con.close()
        return {"problem": ""}

    def connect(ip: str) -> Television:
        """Connect with a television, which may have to accept this computer the first time."""
        con = db.connect(config.DB_PATH)
        try:
            known = televisions.has_let(con, ip)
            television = Television(find_adb(config.CACHE_DIR), ip)
            television.connect(wait=5 if known else 60)
            televisions.note_let(con, ip)
            if ip == televisions.current(con):
                saver.was_let_in()
        finally:
            con.close()
        return television

    def put_photos(ip: str) -> None:
        """Have a television show the photos of this computer, wherever it looked for them."""
        asked = partial(saver.has_asked, ip)
        televisions.put_photos(connect(ip), television_address(saver), asked)

    def explain_not_arriving() -> dict:
        """Say what to do if a television does not get here, and if a permission may be missing."""
        if firewall.may_ask():
            hint = "Puede que Windows no la deje entrar."
            return {"problem": f"{televisions.NOT_ARRIVING} {hint}", "allow": True}
        hint = "Mira que los dos estén en el mismo wifi, y no en el de invitados."
        return {"problem": f"{televisions.NOT_ARRIVING} {hint}"}

    @app.post("/saver/tv/allow")
    def allow_televisions() -> dict:
        """Have Windows let the televisions in. It asks the user."""
        if firewall.allow():
            return {"problem": ""}
        return {"problem": "Windows no ha dado el permiso. Cuando pregunte, pulsa «Sí»."}

    @app.post("/saver/tv/find")
    def search_television() -> list[dict]:
        con = db.connect(config.DB_PATH)
        try:
            known = {one["ip"] for one in televisions.list_known(con)}
        finally:
            con.close()
        return [one | {"known": one["ip"] in known} for one in list_televisions(local_address())]

    @app.get("/saver/tv/list")
    def list_all() -> list[dict]:
        con = db.connect(config.DB_PATH)
        try:
            showing = saver.list_showing()
            return [
                one | {"showing": one["ip"] in showing and one["here"]}
                for one in televisions.look(con)
            ]
        finally:
            con.close()

    @app.post("/saver/tv/name")
    def name_television(value: Annotated[str, Body()], name: Annotated[str, Body()] = "") -> None:
        """Change the name of a television or, without one, take it out of the list."""
        con = db.connect(config.DB_PATH)
        try:
            if name:
                televisions.rename(con, value, name)
            else:
                televisions.forget(con, value)
        finally:
            con.close()

    @app.post("/saver/tv/start")
    def start_televisions(value: Annotated[list[str], Body(embed=True)]) -> dict[str, dict]:
        """Put the photos on some televisions, by their addresses. Return how each one went."""
        if not saver.settings.on:
            network.set(True)
        # One that shows the time has it open: the photos come by themselves
        ready = {ip for ip in value if saver.rests(ip) and saver.rest(ip, False)}
        take_back(value)

        def begin(ip: str) -> dict:
            if ip in ready:
                return {"problem": ""}
            try:
                put_photos(ip)
                return {"problem": ""}
            except NotPairedError as error:
                return {"problem": str(error), "pair": True}
            except NotArrivingError:
                return explain_not_arriving()
            except TelevisionError as error:
                return {"problem": str(error)}
            except Exception:
                log.exception("The television could not be started")
                return {"problem": NO_ANSWER}

        with ThreadPoolExecutor(4) as pool:
            told = dict(zip(value, pool.map(begin, value), strict=True))
        if len(value) == 1 and not told[value[0]]["problem"]:
            con = db.connect(config.DB_PATH)
            try:
                televisions.use(con, value[0])  # from now on, it is the one of this computer
            finally:
                con.close()
        return told

    @app.post("/saver/tv/times")
    def television_times(
        start: Annotated[int | None, Body()] = None,
        off: Annotated[int | None, Body()] = None,
        now: Annotated[bool, Body()] = False,
        ip: Annotated[str, Body()] = "",
    ) -> dict:
        ip = ip or saver.state()["tv_ip"]
        try:
            television = connect(ip)
            television.set_times(start, off)
            if now:
                saver.rest(ip, False)
                take_back()
                put_photos(ip)
            return television.look()
        except TelevisionError as error:
            return {"problem": str(error)}
        except Exception:
            log.exception("The times of the television could not be read")
            return {"problem": NO_ANSWER}

    lib.connect_television = connect

    def take_back(ips: list[str] | None = None) -> None:
        """Have the television open here, and not where another computer had it, nor alone."""
        saver.call_back(ips)
        if lib.sharing.pairs():
            with contextlib.suppress(ValueError):
                saver.take()

    updates = televisions.Updates(
        connect,
        saver.list_showing,
        local_address,
        lib.disks.saw_in_television,
        Letters(lib.sharing.pairs),
    )

    def look_for_old() -> None:
        con = db.connect(config.DB_PATH)
        try:
            updates.look(con)
        finally:
            con.close()

    async def update_app() -> None:
        """Bring the app of each television up to date, as soon as it is on."""
        with contextlib.suppress(Exception):
            await run.io_bound(look_for_old)

    app.timer(60, update_app)

    async def follow_television() -> None:
        """Go on with the television that is here, if this computer or its address changed."""

        def look() -> tuple[str, dict | None]:
            con = db.connect(config.DB_PATH)
            try:
                here = local_address()
                return televisions.follow(con, here), televisions.find_new(con, here)
            finally:
                con.close()

        if saver.is_watched:  # it is this one
            lib.new_television = None
            return
        with contextlib.suppress(Exception):
            found, lib.new_television = await run.io_bound(look)
            if found:
                log.info("The television is now %s", found)

    app.timer(FOLLOW_EVERY, follow_television)

    def wake() -> str:
        """Put the photos on the television, if they are not. Return what went wrong, if so."""
        ip = saver.state()["tv_ip"]
        if not saver.settings.on:
            network.set(True)
        if saver.is_watched:
            return ""
        if saver.rests(ip) and saver.rest(ip, False):
            return ""  # it is open, only with the time
        take_back([ip])
        try:
            put_photos(ip)
        except NotArrivingError as error:
            return f"{error} En «Salvapantallas», pulsa «Poner en la tele» para arreglarlo."
        except TelevisionError as error:
            return str(error)
        except Exception:
            log.exception("The television could not be started")
            return NO_ANSWER
        return ""

    def my_name() -> str:
        con = db.connect(config.DB_PATH)
        try:
            return computer_name(con)
        finally:
            con.close()

    live = lib.live = Live(saver, lib.sharing, lib.media, my_name, wake)
    lib.sharing.hear_live, lib.sharing.hear_queue = live.hear, live.hear_queue
    app.timer(LIVE_EVERY, lambda: run.io_bound(live.beat) if live.on else None)
    lib.has_television = lambda: saver.is_watched or bool(televisions.current(lib.con))

    @app.post("/saver/cast/serial")
    def cast_serial() -> dict:
        try:
            television = Television(find_adb(config.CACHE_DIR), saver.state()["tv_ip"])
            television.connect(wait=20)
            return {"serial": television.cast_serial()}
        except TelevisionError as error:
            return {"problem": str(error)}
        except Exception:
            log.exception("The serial number of the television could not be read")
            return {"serial": ""}  # it can still be copied by hand

    @app.post("/saver/cast")
    def set_cast(value: Annotated[str, Body(embed=True)]) -> dict:
        """Keep the identifier, or forget it if there is none. It tells whether it already works."""
        try:
            code = clean_id(value) if value else ""
        except CastError as error:
            return {"problem": str(error)}
        con = db.connect(config.DB_PATH)
        try:
            with con:
                con.execute("INSERT OR REPLACE INTO settings VALUES ('cast_id', ?)", (code,))
        finally:
            con.close()
        try:
            return {"ready": bool(code) and is_ready(saver.state()["tv_ip"], code)}
        except CastError as error:
            return {"problem": str(error)}

    @app.post("/saver/cast/try")
    def try_cast() -> dict:
        state = saver.state()
        try:
            open_app(state["tv_ip"], state["cast_id"])
            time.sleep(4)  # the page has to load and tell what it shows
            return {"text": explain_notice(state["tv_ip"], state["cast_id"])}
        except CastError as error:
            return {"problem": str(error)}

    @app.post("/saver/pin")
    def set_pin(value: Annotated[str, Body(embed=True)]) -> dict:
        try:
            saver.set_pin(value.strip())
        except ValueError:
            raise HTTPException(400) from None
        return saver.state()

    app.include_router(controls(saver))

    @ui.page("/salvapantallas", title="Salvapantallas")
    def saver_page() -> None:
        if not list_folders(lib.con):
            pages.welcome_page(lib, "Salvapantallas")
            return
        script = f"/static/saver.js?{(STATIC / 'saver.js').stat().st_mtime_ns}"
        with page(lib, "Salvapantallas"):
            html('<div id="saver" data-home></div>')
        # Once the page is there, as the script needs its element
        ui.run_javascript(f"import('{script}')")


def _look_around(lib: Library, saver: Saver) -> dict[str, object]:
    """Return how everything is, for the log. It asks nobody, so it costs nothing."""
    work, updater, counts = lib.work, lib.updater, lib.work.counts
    settings, sharing = saver.settings, lib.sharing
    copier, filler = lib.copier, lib.filler
    seen = {
        "Work": work.state if work.running else "idle",
        "Window": "open" if lib.has_window() else "closed",
        "Screensaver": "on" if settings.on else "off",
        "Television": "watching" if saver.is_watched else "not watching",
        "Guests": len(settings.guests),
        "Folders that are away": len(lib.absent),
        "Disks": sum(disk.here for disk in lib.externals),
        "Computers that do not answer": sharing.count_off() if sharing else 0,
        "Backup": copier.doing if copier and copier.running else "idle",
        "Disk of the television": "being filled" if filler and filler.running else "idle",
    }
    if not work.running:
        seen["Photos"] = f"{counts[db.DONE]} done, {counts[db.PENDING]} pending"
    if updater:
        coming = f"downloading {updater.coming[0]}" if updater.coming else "none"
        seen["Update"] = f"ready {updater.ready[0]}" if updater.ready else coming
    return seen


def _say_doing(lib: Library, saver: Saver) -> str:
    """Return what the program is busy with, for the log."""
    doing = [
        text
        for text, on in (
            ("processing", lib.work.running),
            ("the television is watching", saver.is_watched),
            ("with its window", lib.has_window()),
        )
        if on
    ]
    return ", ".join(doing) or "in the background"


def listen_to_pages(start: starts.Start, work: Processor) -> None:
    """Note what only the page knows: when the photos are seen, and its own errors."""

    @app.post("/seen")
    def seen() -> None:
        if not start.hidden:  # else it was opened long after
            start.reach("photos")

    @app.post("/drawn")
    def drawn() -> None:
        """A page is on the screen, with or without its photos."""
        splash.close()
        work.let_begin()

    @app.post("/trouble")
    async def trouble(request: Request) -> None:
        text = (await request.body())[:3000].decode("utf-8", "replace")
        log.warning("In the page: %s", text)


def _leave() -> None:
    """End even if the disk takes minutes to answer, as nothing is lost by stopping."""
    end = threading.Timer(5, os._exit, (0,))
    end.daemon = True
    end.start()


def _find_trips(trips: Trips, labels: Labels) -> None:
    """Have the trips and their labels ready, so that nobody waits for them the first time."""
    con = db.connect(config.DB_PATH)
    try:
        labels.of(con, trips.list(con))
    finally:
        con.close()


def _open_database() -> sqlite3.Connection:
    """Open the database or, if it is damaged, the last good copy of it."""
    asked = config.DATA_DIR / config.RECOVER
    try:
        if asked.exists():
            asked.unlink()
            raise sqlite3.DatabaseError("the user has asked for the copy")
        upgrade(config.DB_PATH, config.ROOT / ".env")
        return db.connect(config.DB_PATH)
    except sqlite3.OperationalError:  # it is busy, or there is no space: the file is not wrong
        raise
    except sqlite3.DatabaseError as error:
        log.error("The database cannot be used: %s", error)
        when = db.recover(config.DB_PATH)
        if not when:
            raise
        day = datetime.fromtimestamp(when)
        _say(f"Los datos estaban dañados y se ha recuperado la copia del {day:%d/%m a las %H:%M}."
             " Puede faltar lo que hicieras después. Tus fotos no se han tocado.")  # fmt: skip
        return db.connect(config.DB_PATH)


SORRY = """<!doctype html><html lang="es"><meta charset="utf-8"><title>Facefinder</title>
<meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/static/style.css">
<main class="page sorry"><h1>{title}</h1><p class="mute">{text}</p>
<p><a class="btn main" href="/">Ir a Fotos</a></p></main></html>"""


def say_errors() -> None:
    """Have pages of our own for what goes wrong, instead of those of the web server."""

    @app.exception_handler(404)
    async def not_found(request: Request, error: HTTPException) -> Response:
        if "text/html" not in request.headers.get("accept", ""):
            return JSONResponse({"detail": "Not Found"}, 404)
        text = "Puede que ya no exista, o que haya cambiado de sitio."
        return HTMLResponse(SORRY.format(title="Esta página no está", text=text), 404)

    @app.exception_handler(Exception)
    async def failed(request: Request, error: Exception) -> Response:
        log.error("A page failed: %s", request.url.path, exc_info=error)
        if "text/html" not in request.headers.get("accept", ""):
            return JSONResponse({"detail": "Internal Server Error"}, 500)
        text = ("Vuelve a probar. Si se repite, guarda el informe en Ajustes, Avanzado, y pásaselo"
                " a quien te ayude.")  # fmt: skip
        return HTMLResponse(SORRY.format(title="Algo ha fallado", text=text), 500)


def _launch(native: bool, hidden: bool) -> None:
    journal.keep(config.CACHE_DIR)
    start = starts.Start(config.CACHE_DIR, version("facefinder"), hidden)
    start.reach("program")
    app.state.start = start
    con = _open_database()
    # The pages must not wait for a hard disk: they keep the database in memory, and leave
    # writing it down to the system. The background work still makes sure that it is.
    con.execute("PRAGMA cache_size = -32000")  # KB
    con.execute("PRAGMA synchronous = NORMAL")
    move.finish(con)
    if move.is_new(con):  # the cache may already have the copies of another one
        with con:
            con.execute("INSERT OR IGNORE INTO settings VALUES ('library', ?)", (uuid4().hex[:8],))
    cache = config.CACHE_DIR / db.library(con)
    start.reach("database")
    find_moved(con)
    media = Media(config.DB_PATH, cache)
    work = Processor(config.DB_PATH, config.MODELS_DIR, media)
    lib = Library(con, media, work, config.MODELS_DIR, config.DB_PATH)
    build(lib)

    def copy_database() -> None:
        lib.damaged = not db.backup(config.DB_PATH, cache / "backup")
        mine = db.connect(config.DB_PATH)
        try:
            db.choose_covers(mine)
        finally:
            mine.close()

    # It reads all of it, so nobody waits for it
    app.on_startup(lambda: threading.Thread(target=copy_database, daemon=True).start())
    lib.fetcher = Fetcher(config.MODELS_DIR)
    lib.fetcher.start()
    if config.FROZEN and sys.platform == "win32":
        lib.updater = Updater(config.CACHE_DIR / "update")
        lib.updater.waits_for = lib.doing
        lib.updater.start()

        @app.post("/used")
        def used() -> None:
            lib.updater.used_at = time.monotonic()

        def update_alone() -> None:
            doing = bool(lib.doing())
            asked = lib.updater.at_end and bool(lib.updater.ready) and not doing
            seen = lib.saver.is_wanted
            if lib.updater.may_install(doing or seen) or asked:
                log.info("It updates: %s", "as it was asked" if asked else "nobody is using it")
                lib.updater.install(lib.leave, hidden=not lib.has_window())

        app.timer(5, update_alone)
    lib.trips.calm = True
    threading.Thread(target=_find_trips, args=(lib.trips, lib.labels), daemon=True).start()
    saver = Saver(config.DB_PATH, media, lib.trips)
    lib.saver, saver.labels = saver, lib.labels
    work.give_way = lambda: saver.hungry
    lib.doors, lib.nearby = Doors(config.DB_PATH), Nearby(config.DB_PATH, house=HOUSE_PORT)
    app.include_router(lib.nearby.window())
    lib.sharing = Sharing(
        config.DB_PATH,
        media,
        lambda: {one.id: (one.ip, one.port) for one in lib.nearby.look(local_address())},
    )
    lib.sharing.lost = saver.change_keys
    lib.disks = Disks(config.DB_PATH, lib.sharing)
    lib.disks.goes_on = lambda: not work.running and not lib.is_copying()
    media.beside = lib.disks.beside
    if saver.is_new:  # whoever is at home sees it next to the code
        saver.set_pin(f"{secrets.randbelow(10_000):04}")
    lib.sharing.busy = lambda: work.running
    lib.sharing.waits = lambda: work.state == "recognising"
    lib.sharing.share, lib.sharing.recognise = work.share, work.recognise
    work.bring = lib.sharing.bring
    work.is_alone = lambda: lib.sharing.is_alone
    network = Network(saver, media, lib.text, doors=lib.doors, sharing=lib.sharing)
    house = House(saver, lib.doors, lib.sharing), SafeHouse(saver, lib.doors, lib.sharing)

    def answer_others() -> None:
        for one in house:
            one.open()

    lib.answer_others = answer_others
    if list_folders(con):  # Windows may ask about the network: not before there is anything
        answer_others()
    lib.sharing.port = saver_web.HOUSE_PORT
    lib.sharing.showing = lambda: saver.is_watched
    lib.sharing.hand, lib.sharing.saw = saver.hand_over, saver.was_seen_elsewhere
    media.away, saver.near = lib.sharing.bring_picture, lib.sharing.list_near
    media.piece = lib.sharing.bring_piece
    lib.sharing.page = lambda: television_address(saver)
    lib.sharing.screen = lambda: saver.settings.screen_key if saver.settings.on else ""
    lib.nearby.paired = lib.sharing.find_screen
    saver.elsewhere = lib.sharing.elsewhere

    def take() -> None:
        """Have the television here, with the guests that there are, if nobody was chosen here."""
        network.set(True)
        try:
            told = lib.sharing.take(television_address(saver))
        except ShareError as error:
            raise ValueError(str(error)) from None
        saver.stay_here()
        if told.get("guests") and not saver.state()["visitors"]:
            saver.receive([str(name) for name in told["guests"]], float(told["until"]))

    saver.take = take
    app.on_startup(lib.sharing.start)
    build_saver(lib, saver, network)
    if saver.settings.on:
        network.set(True)
    app.on_startup(lambda: setattr(app.state, "opened", True))
    app.on_startup(lambda: start.reach("ready"))
    app.on_exception(lambda error: log.error("A page failed", exc_info=error))
    use = journal.Use(config.CACHE_DIR / journal.CRASHES)
    events = journal.Events(lambda: _look_around(lib, saver))
    app.timer(journal.LOOK_EVERY, events.note)
    app.timer(journal.NOTE_EVERY, lambda: use.note(_say_doing(lib, saver)), immediate=False)
    listen_to_pages(start, work)
    say_errors()
    app.on_startup(lambda: stall.watch(core.loop))
    app.on_startup(polite.lead)
    app.on_startup(work.check_folder)
    app.on_shutdown(_leave)
    app.on_shutdown(saver.keep_place)
    app.on_shutdown(start.close)
    app.add_middleware(guard.OnlyHere)
    app.add_middleware(journal.Slow)
    build_door(lib)
    native = native and sys.platform == "win32" and bool(importlib.util.find_spec("webview"))
    work.is_used = lambda: sys.platform == "win32" and idle.seconds_unused() < IN_USE
    if native and not hidden:
        work.opening = app.state.waits_bar = True
        app.on_startup(lambda: work.let_begin(splash.MOST))  # in case no page is ever seen
    port = find_open_port() if native else 8090
    app.on_startup(lambda: move.tell_where(port))
    options = {"native": True, "window_size": (1440, 920)} if native else {}
    if native:
        colours = window.DARK if window.is_dark() else window.LIGHT
        app.native.window_args.update(background_color=colours[0], min_size=(480, 500))
        app.timer(1, window.Bar().refresh)
        keep_window(lib, hidden and bool(list_folders(con)))
        # In the process of the window, which is another one
        app.native.start_args.update(func=window.take_bar, args=(f"http://127.0.0.1:{port}",))
    start.reach("prepared")
    ui.run(
        title="Facefinder",
        favicon=STATIC / "facefinder.ico",
        host="127.0.0.1",
        language="es",
        dark=None,
        reload=False,
        reconnect_timeout=30,  # a busy computer is not a lost connection
        tailwind=False,
        show=not native,
        port=port,
        **options,
    )
