"""The search of Fotos for the other screens: only the photos of the guests, or all with the PIN."""

import secrets
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse

from . import db, families, feasts
from .media import Media
from .pack import pack
from .pages import Search, find_with
from .people import is_named
from .saver import Saver, short_place, write_date
from .search import Found, TextSearch, split_people
from .shell import STATIC
from .video import write_time

ALLOWED_FOR = 30  # seconds that the photos of the guests are remembered
OPEN_FOR = 3600  # seconds that a screen can see everything after writing the PIN


@dataclass
class Known:
    """What the search needs of the library, as if there were only some people in it."""

    con: sqlite3.Connection
    known: list[db.Person]

    def people(self) -> list[db.Person]:
        """Return those who can be asked for."""
        return self.known


class Pins:
    """Checks the PIN that somebody writes, slowly, so that trying them all takes days."""

    def __init__(self, saver: Saver) -> None:
        self._saver, self._busy, self._wrong = saver, threading.Lock(), 0

    def check(self, written: str) -> str:
        """Return the PIN if it is the one written, and refuse it otherwise."""
        pin = self._saver.settings.pin
        # Only one at a time, and the others do not wait: they would stop the whole program
        if not self._busy.acquire(blocking=False):
            raise HTTPException(429)
        try:
            if not pin or not secrets.compare_digest(written.encode(), pin.encode()):
                self._wrong += 1
                time.sleep(1 if self._wrong < 10 else 10)
                raise HTTPException(403)
            self._wrong = 0
        finally:
            self._busy.release()
        return pin


def explore(
    saver: Saver,
    media: Media,
    text: TextSearch,
    takers: Callable[[str], list[dict]],
    may_control: Callable[..., bool],
    is_ours: Callable[[Request], bool],
    remember: Callable[[Response], None],
) -> APIRouter:
    """Return the page of the search and what it asks for."""
    router = APIRouter(prefix="/fotos")
    one_film = threading.Lock()
    remembered: tuple = ()
    pins = Pins(saver)
    asked_for: dict[str, tuple[float, list[int]]] = {}  # the photos of each zip, and until when
    opened: dict[tuple[str, str], float] = {}  # until when, by what the screen keeps and the PIN

    def is_open(request: Request) -> bool:
        """Tell whether this screen has written the PIN, and can see all the photos."""
        key = request.cookies.get("open", ""), saver.settings.pin
        return is_ours(request) or (bool(key[1]) and opened.get(key, 0) > time.time())

    Everything = Annotated[bool, Depends(is_open)]

    Takers = Annotated[list[dict], Depends(takers)]

    def allowed(guests: Takers) -> set[int]:
        """Return what can be seen without the PIN: those kept and, if the user lets it, theirs."""
        return saved() | (theirs() if saver.settings.all_photos and guests else set())

    Allowed = Annotated[set[int], Depends(allowed)]

    def saved() -> set[int]:
        return set(saver.kept_for_guests())

    def theirs() -> set[int]:
        """Return the photos and videos with some guest, and without anyone to avoid."""
        nonlocal remembered
        show = saver.settings
        key = (list(show.guests), list(show.avoid), list(show.hidden), time.time() // ALLOWED_FOR)
        if not remembered or remembered[0] != key:
            remembered = key, {i for i, *_ in saver.photos_to_take(videos=True)}
        return remembered[1]

    def check(item: int, everything: bool, some: set[int]) -> None:
        if not everything and item not in some:
            raise HTTPException(404)

    @router.post("/open")
    def unlock(
        response: Response,
        value: Annotated[str, Body(embed=True)],
        keep: Annotated[bool, Body(embed=True)] = False,
    ) -> None:
        pin = pins.check(value)
        if keep:
            remember(response)
        now = time.time()
        for old in [key for key, until in opened.items() if until < now]:
            del opened[old]
        key = secrets.token_urlsafe(16)
        opened[key, pin] = now + OPEN_FOR
        response.set_cookie("open", key, max_age=OPEN_FOR, httponly=True, samesite="strict")

    @router.delete("/open")
    def lock(request: Request) -> None:
        opened.pop((request.cookies.get("open", ""), saver.settings.pin), None)

    def everyone(con: sqlite3.Connection) -> tuple[list[db.Person], dict[int, str], set[int]]:
        """Return everyone with a name, their groups, and who is left out of those."""
        named = {p.id: p for p in db.list_people(con) if is_named(p.name) and not p.hidden}
        groups, away = {}, set()
        for family in families.list_families(con):
            groups |= {i: family.name for i in family.people if i in named}
            away |= set(family.away)
        groups |= {i: "Los demás" for i in named if i not in groups}
        order = list(dict.fromkeys(groups.values()))
        some = sorted(named.values(), key=lambda p: (order.index(groups[p.id]), p.id in away))
        return some, groups, away

    @router.get("/")
    def page() -> HTMLResponse:
        headers = {"Cache-Control": "no-store"}
        return HTMLResponse((STATIC / "explore.html").read_text("utf-8"), headers=headers)

    def ways(unlocked: bool, guests: list[dict]) -> list[str]:
        """Return among which photos can be searched, with the PIN or without it."""
        free = (saver.settings.all_photos or unlocked) and guests
        return ["guardadas"] + ["invitados"] * bool(free) + ["todas"] * bool(saver.settings.pin)

    @router.get("/find")
    def find(request: Request, unlocked: Everything, guests: Takers) -> dict:
        way = request.query_params.get("ver", "")
        possible = [one for one in ways(unlocked, guests) if one != "todas" or unlocked]
        if way not in possible:
            way = possible[-1]
        everything = way == "todas"
        some = saved() | theirs() if way == "invitados" else saved()
        with closing(db.join(saver.database)) as con:
            born = dict(con.execute("SELECT id, born FROM people"))
            groups_of, away = {}, set()
            if everything:
                known, groups_of, away = everyone(con)
            else:
                known = [
                    db.Person(p["id"], p["name"], False, p["face"], born.get(p["id"]), 0)
                    for p in (guests if way == "invitados" else saver.who_is_in(some)[1])
                ]
            library = Known(con, known)
            search, year = Search.read(library, request.query_params), None
            if search.text:
                found, search.text = split_people(search.text, {p.id: p.name for p in known})
                search.people += [person for person in found if person not in search.people]
                search.feast, year, search.text = feasts.split(search.text)
                if year:
                    search.years = search.years or (year, year)
            too_many = everything and search.is_empty and not search.kind
            doubts: list[db.Photo] = []
            photos = [] if too_many else find_with(library, search, doubts)
            if not everything:
                photos = [p for p in photos if p.id in some]
                doubts = [p for p in doubts if p.id in some]
            groups = text.find(con, search.text, photos) if search.text else [Found("", photos)]
            if doubts and not search.text:
                groups.append(Found("Quizá también", doubts))
            if search.piles:
                for group in groups:
                    group.photos = db.group_copies(group.photos)
            shown = [photo for group in groups for photo in group.photos]
            years = Counter(photo.year for photo in shown if photo.year)
            if too_many:
                years = db.years(con)
            if everything and (search.match_any or not (search.people or search.text)):
                amounts = {person.id: person.photos for person in known}
            else:
                amounts = db.together(con, [photo.id for photo in shown])
            sizes = db.stack_sizes(con) if search.piles else {}
            starts: dict[int, float] = {}
            if len(search.people) == 1:
                starts = {f[1]: f[5] for f in db.faces_of(con, search.people[0]) if f[5]}

        def tell(photo: db.Photo, group: Found) -> dict:
            when = write_date(photo.taken, photo.year)
            return {
                "id": photo.id,
                "year": photo.year or 0,
                "text": ", ".join(filter(None, (when, short_place(photo.place)))),
                "video": write_time(photo.duration) if photo.duration else "",
                "start": group.moments.get(photo.id) or starts.get(photo.id, 0),
                "size": photo.size,
                "copies": sizes.get(photo.stack, 1),
                "at": [photo.lat, photo.lon] if photo.lat is not None else None,
            }

        first, last = search.years or (0, 9999)
        return {
            "open": everything,
            "way": way,
            "ways": ways(unlocked, guests),
            "locked": not unlocked,
            "too_many": too_many,
            "people": [
                {
                    "id": person.id,
                    "name": person.name,
                    "born": bool(person.born),
                    "photos": amounts.get(person.id, 0),
                    "group": groups_of.get(person.id, ""),
                    "away": person.id in away,
                }
                for person in known
            ],
            "chosen": search.people,
            "text": " ".join(filter(None, (feasts.write(search.feast, year), search.text))),
            "years": years,
            "groups": [
                {
                    "reason": group.reason,
                    "photos": [
                        tell(p, group) for p in group.photos if first <= (p.year or 0) <= last
                    ],
                }
                for group in groups
            ],
        }

    Control = Annotated[bool, Depends(may_control)]

    def check_control(control: Control) -> None:
        if not control:
            raise HTTPException(403)

    @router.get("/queue")
    def queue(everything: Everything, some: Allowed, control: Control) -> dict:
        waiting = [photo for photo in saver.asked() if everything or photo in some]
        dates = saver.dates(waiting)
        return {
            "control": control,
            "photos": [{"id": photo, "text": dates.get(photo, "")} for photo in waiting],
        }

    @router.post("/queue", dependencies=[Depends(check_control)])
    def ask(value: Annotated[int, Body(embed=True)], everything: Everything, some: Allowed) -> dict:
        check(value, everything, some)
        try:
            saver.ask(value)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        return queue(everything, some, control=True)

    @router.delete("/queue/{item}", dependencies=[Depends(check_control)])
    def unask(item: int, everything: Everything, some: Allowed) -> dict:
        check(item, everything, some)
        saver.unask(item)
        return queue(everything, some, control=True)

    @router.get("/media/face/{person}")
    def face(person: int, everything: Everything, guests: Takers) -> FileResponse:
        some = guests if saver.settings.all_photos else []
        some = some + saver.who_is_in(saved())[1]
        cover = next((one["face"] for one in some if one["id"] == person), None)
        if cover is None and everything:
            with closing(db.join(saver.database)) as con:
                row = con.execute("SELECT cover_id FROM people WHERE id = ?", (person,)).fetchone()
            cover = row and row[0]
        path = media.get("face", cover) if cover else None
        if not path:
            raise HTTPException(404)
        return FileResponse(path)

    @router.get("/media/video/{item}")
    def video(item: int, everything: Everything, some: Allowed, copy: bool = False) -> FileResponse:
        check(item, everything, some)
        with one_film:  # asked for twice, it is only copied once
            path = media.film(item, lambda _: True, copy)
        if not path:
            raise HTTPException(404)
        return FileResponse(path)  # it sends only the part that is asked for

    def copies(item: int) -> Iterator[Path | None]:
        yield media.original(item)
        yield saver.kept_for_guests().get(item)
        yield media.get("preview", item)

    @router.get("/media/file/{item}")
    def file(item: int, everything: Everything, some: Allowed) -> FileResponse:
        check(item, everything, some)
        path = next(filter(None, copies(item)), None)
        if not path:
            raise HTTPException(404)
        return FileResponse(path, filename=f"Foto {item}{path.suffix.lower()}")

    @router.post("/zip")
    def choose(
        value: Annotated[list[int], Body(embed=True)], everything: Everything, some: Allowed
    ) -> str:
        """Keep which photos are wanted, as they do not fit in the address of a download."""
        for item in value:
            check(item, everything, some)
        now = time.time()
        for old in [key for key, (until, _) in asked_for.items() if until < now]:
            del asked_for[old]
        key = secrets.token_urlsafe(16)
        asked_for[key] = now + OPEN_FOR, list(dict.fromkeys(value))
        return key

    @router.get("/zip/{ticket}")
    def download(ticket: str) -> StreamingResponse:
        until, items = asked_for.get(ticket, (0, []))
        if until < time.time():
            raise HTTPException(404)
        headers = {"Content-Disposition": 'attachment; filename="Fotos.zip"'}
        files = ((f"Foto {item}", copies(item)) for item in items)
        return StreamingResponse(pack(files), media_type="application/zip", headers=headers)

    @router.get("/media/{kind}/{item}")
    def picture(
        kind: Literal["thumb", "preview"], item: int, everything: Everything, some: Allowed
    ) -> FileResponse:
        check(item, everything, some)
        path = media.get(kind, item)
        if not path:
            raise HTTPException(404)
        # What only the PIN lets see does not stay in the browser
        keep = "max-age=3600" if item in some else "no-store"
        return FileResponse(path, headers={"Cache-Control": keep})

    return router
