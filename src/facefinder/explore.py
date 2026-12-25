"""The search of Fotos for the other screens, only among the photos of the guests."""

import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from . import db
from .media import Media
from .pages import Search, find_with
from .saver import Saver, short_place, write_date
from .search import Found, TextSearch, split_people
from .shell import STATIC
from .video import write_time

ALLOWED_FOR = 30  # seconds that the photos of the guests are remembered


@dataclass
class Guests:
    """What the search needs of the library, as if there were only guests in it."""

    con: sqlite3.Connection
    known: list[db.Person]

    def people(self) -> list[db.Person]:
        """Return the guests, who are the only ones that can be asked for."""
        return self.known


def explore(saver: Saver, media: Media, text: TextSearch) -> APIRouter:
    """Return the page of the search and what it asks for."""
    router = APIRouter(prefix="/fotos")
    one_film = threading.Lock()
    remembered: tuple = ()

    def allowed() -> set[int]:
        """Return the photos and videos with some guest, and without anyone to avoid."""
        nonlocal remembered
        show = saver.settings
        key = (list(show.guests), list(show.avoid), list(show.hidden), time.time() // ALLOWED_FOR)
        if not remembered or remembered[0] != key:
            remembered = key, {i for i, *_ in saver.photos_to_take(videos=True)}
        return remembered[1]

    def check(item: int) -> None:
        if item not in allowed():
            raise HTTPException(404)

    @router.get("/")
    def page() -> HTMLResponse:
        headers = {"Cache-Control": "no-store"}
        return HTMLResponse((STATIC / "explore.html").read_text("utf-8"), headers=headers)

    @router.get("/find")
    def find(request: Request) -> dict:
        with closing(sqlite3.connect(saver.database, timeout=30)) as con:
            born = dict(con.execute("SELECT id, born FROM people"))
            known = [
                db.Person(p["id"], p["name"], False, p["face"], born.get(p["id"]), 0)
                for p in saver.takers()
            ]
            guests = Guests(con, known)
            search = Search.read(guests, request.query_params)
            if search.text:
                found, search.text = split_people(search.text, {p.id: p.name for p in known})
                search.people += [person for person in found if person not in search.people]
            photos = [p for p in find_with(guests, search) if p.id in allowed()]
            groups = text.find(con, search.text, photos) if search.text else [Found("", photos)]
            if search.piles:
                for group in groups:
                    group.photos = db.group_copies(group.photos)
            shown = [photo for group in groups for photo in group.photos]
            years = Counter(photo.year for photo in shown if photo.year)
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
                "copies": sizes.get(photo.stack, 1),
                "at": [photo.lat, photo.lon] if photo.lat is not None else None,
            }

        first, last = search.years or (0, 9999)
        return {
            "people": [
                {
                    "id": person.id,
                    "name": person.name,
                    "born": bool(person.born),
                    "photos": amounts.get(person.id, 0),
                }
                for person in known
            ],
            "chosen": search.people,
            "text": search.text,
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

    @router.get("/queue")
    def queue() -> list[dict]:
        waiting = [photo for photo in saver.asked() if photo in allowed()]
        dates = saver.dates(waiting)
        return [{"id": photo, "text": dates.get(photo, "")} for photo in waiting]

    @router.post("/queue")
    def ask(value: Annotated[int, Body(embed=True)]) -> list[dict]:
        check(value)
        try:
            saver.ask(value)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        return queue()

    @router.delete("/queue/{item}")
    def unask(item: int) -> list[dict]:
        check(item)
        saver.unask(item)
        return queue()

    @router.get("/media/face/{person}")
    def face(person: int) -> FileResponse:
        for one in saver.takers():
            if one["id"] == person and (path := media.get("face", one["face"])):
                return FileResponse(path)
        raise HTTPException(404)

    @router.get("/media/video/{item}")
    def video(item: int) -> FileResponse:
        check(item)
        with one_film:  # asked for twice, it is only copied once
            path = media.film(item, lambda _: True)
        if not path:
            raise HTTPException(404)
        return FileResponse(path)  # it sends only the part that is asked for

    @router.get("/media/{kind}/{item}")
    def picture(kind: Literal["thumb", "preview"], item: int) -> FileResponse:
        check(item)
        path = media.get(kind, item)
        if not path:
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "max-age=3600"})

    return router
