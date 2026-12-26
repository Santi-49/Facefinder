"""The pages of the trips: all of them, and the photos of one."""

from datetime import date
from html import escape
from itertools import groupby
from urllib.parse import quote

from nicegui import run, ui

from . import db, off_television, people
from .dates import MONTHS
from .pages import copy_out, watch_photos
from .shell import (
    Library,
    ask_text,
    button,
    count,
    face_url,
    html,
    info,
    label,
    menu,
    page,
    photo_tile,
    switch,
    tell,
    tiles,
)
from .trips import Trip, find_again, rename, set_wrong
from .viewer import Viewer

LEAST = 0.02  # of the photos of a trip, for someone to be said to have gone


def _read(lib: Library) -> list[Trip]:
    """Return the trips. The first time it takes a moment."""
    con = db.connect(lib.database)  # one of its own, as it works in another thread
    try:
        return lib.trips.list(con)
    finally:
        con.close()


def _read_covers(lib: Library) -> tuple[list[Trip], dict[str, int], list[Trip]]:
    """Return the trips and the cover of each one, and those that the user took out."""
    con = db.connect(lib.database)  # one of its own, as it works in another thread
    try:
        trips, removed = lib.trips.list(con), lib.trips.list(con, wrong=True)
        known = dict(
            con.execute(
                """SELECT f.photo_id, COUNT(DISTINCT f.person_id) FROM faces f
                   JOIN people n ON n.id = f.person_id
                   WHERE n.name NOT GLOB 'Grupo [0-9]*' AND NOT n.hidden GROUP BY f.photo_id"""
            )
        )
        videos = {i for (i,) in con.execute("SELECT id FROM photos WHERE duration IS NOT NULL")}
    finally:
        con.close()
    covers = {}
    for trip in trips:
        photos = [photo for photo in trip.photos if photo not in videos] or trip.photos
        # Whoever went, but not a crowd: it is seen small
        covers[trip.key] = max(photos, key=lambda photo: min(known.get(photo, 0), 4))
    return trips, covers, removed


def _link(trip: Trip) -> str:
    return f"/viaje?cual={quote(trip.key, safe='')}"


async def trips_page(lib: Library) -> None:
    """Show every trip and every day out, by year."""
    trips, covers, removed = await run.io_bound(_read_covers, lib)
    days: bool | None = None

    def choose(value: bool | None) -> None:
        nonlocal days
        days = value
        listing.refresh()

    with page(lib, "Viajes"):

        @ui.refreshable
        def listing() -> None:
            with ui.element("div").classes("row head"):
                html("Viajes" + info(
                    "Salen solos, por la fecha y el lugar que guardan las fotos del móvil. Si no lo"
                    " guardan, por el nombre de la carpeta. Si algo no es un viaje, ábrelo y"
                    " quítalo: se puede recuperar."
                ), "h1")  # fmt: skip
                if len({trip.is_day for trip in trips}) > 1:
                    switch(
                        {"Todos": None, "Viajes": False, "Salidas de un día": True}, days, choose
                    )
            shown = [trip for trip in trips if days is None or trip.is_day == days]
            years = ""
            for year, group in groupby(shown, key=lambda trip: trip.year):
                some = list(group)
                cards = "".join(
                    f'<a href="{_link(trip)}"><img src="/media/thumb/{covers[trip.key]}" alt=""'
                    f' loading="lazy"><b>{escape(trip.title)}</b><small>{_short(trip)}</small></a>'
                    for trip in some
                )
                years += f'<section style="--count:{len(some)}"><h2>{year}</h2><div>{cards}</div>'
                years += "</section>"
            html(years).classes("journeys")

        def recover(trip: Trip) -> None:
            lib.trips.recover(lib.con, trip)
            ui.navigate.to(_link(trip))

        def taken_out() -> None:
            """Let the user bring back what is a trip after all."""
            with ui.element("details").classes("tip gap"):
                html(f"Los que quitaste ({len(removed)})", "summary")
                for trip in removed:
                    with ui.element("div").classes("place"):
                        html(f"<b>{escape(trip.title)}</b><small>{escape(trip.when)}</small>")
                        button("Volver a ponerlo", lambda trip=trip: recover(trip))

        if trips:
            listing()
        if removed:
            taken_out()
        if trips or removed:
            return
        html("Todavía no hay viajes", "h1")
        html(
            "Se encuentran solos, por la fecha y el lugar que guardan las fotos del móvil: lo que"
            " está lejos de casa es un viaje. También por el nombre de la carpeta, si es el de un"
            " sitio.",
            "p",
        ).classes("mute lead")
        if lib.work.counts[db.PENDING]:
            html("Van saliendo mientras se procesan las fotos.", "p").classes("mute lead")


def _short(trip: Trip) -> str:
    """Write the dates without the year, which is already above, and how many photos."""
    when = trip.when.removesuffix(f" de {trip.year}")
    return f"{when} · {count(len(trip.photos), 'foto', 'fotos')}"


async def trip_page(lib: Library, key: str) -> None:
    """Show the photos of a trip, by day."""
    trips = await run.io_bound(_read, lib)
    trip = find_again(key, trips)
    with page(lib, "Viajes"):
        if not trip:
            html("Este viaje ya no está", "h1")
            button("Ver los viajes", lambda: ui.navigate.to("/viajes"), "main").style(
                "margin-top:20px"
            )
            return
        inside = set(trip.photos)
        photos = {photo.id: photo for photo in db.all_photos(lib.con) if photo.id in inside}
        order = [photos[i] for i in trip.photos if i in photos]
        shown = db.group_copies(order)
        picked: list[int] = []
        viewer = Viewer(lib)

        def forget() -> None:
            set_wrong(lib.con, trip.key)

            def undo() -> None:
                set_wrong(lib.con, trip.key, wrong=False)
                ui.navigate.to(_link(trip))

            tell(f"{trip.title} ya no sale en Viajes.", "Deshacer", undo)

        async def copy(some: list[db.Photo]) -> None:
            await copy_out(lib, f"{trip.title} {trip.when}", some)
            unselect()

        async def take_off(photos: list[int]) -> None:
            await off_television.turn(lib, photos)
            unselect()

        async def watch(some: list[db.Photo]) -> None:
            if await watch_photos(lib, some):
                unselect()

        def is_chosen() -> bool:
            keys = lib.saver.settings.trips
            return any(find_again(other, trips) == trip for other in keys)

        def use() -> None:
            """Show only this trip in the screensaver, or everything again."""
            on = not is_chosen()
            others = [k for k in lib.saver.settings.trips if find_again(k, trips) != trip]
            lib.saver.change(trips=[trip.key] if on else others)
            actions.refresh()
            if on:
                text = f"En la tele solo saldrán fotos de {trip.title}."
            elif others:
                text = f"{trip.title} ya no sale en la tele."
            else:
                text = "En la tele vuelven a salir todas."
            tell(
                text,
                "Ver el salvapantallas",
                lambda: ui.navigate.to("/salvapantallas"),
            )

        with ui.element("div").classes("row head"):
            with ui.element("div"):
                html(escape(trip.title), "h1")
                about = [trip.place, trip.when, count(len(shown), "foto", "fotos")]
                html(" · ".join(part for part in about if part), "p").classes("mute")
            ui.element("span").classes("push")

            async def call() -> None:
                name = await ask_text("¿Cómo se llama este viaje?", trip.title)
                if name and name != trip.title:
                    rename(lib.con, trip, name, trips)
                    ui.navigate.to(_link(trip))

            button("Cambiar el nombre", call, "plain")

            @ui.refreshable
            def actions() -> None:
                if lib.television:
                    button("Ver en la tele", lambda: watch(shown), "main", "tv")
                with menu("Más opciones"):
                    if lib.saver:
                        text = "Quitarlo del" if is_chosen() else "Dejar solo este viaje en el"
                        button(f"{text} salvapantallas", use, "plain")
                    button("Copiar a una carpeta", lambda: copy(shown), "plain")
                    button("No es un viaje", forget, "plain")

            actions()
        _who_went(lib, trip)
        sizes = db.stack_sizes(lib.con)
        by_day = groupby(shown, key=lambda photo: (photo.taken or "")[:10])
        off = off_television.find(lib.con)
        tiles(
            [(_day(day, trip), [photo_tile(p, sizes.get(p.stack, 1), p.id in off) for p in some])
             for day, some in by_day],
            "photos", lambda e: clicked(e.args), always=False, on_television=take_off,
        )  # fmt: skip

        async def clicked(args: dict) -> None:
            if "open" in args:
                await viewer.open([photo.id for photo in shown], args["open"])
            else:
                picked[:] = args["selected"]
                selection.refresh()

        def unselect() -> None:
            picked.clear()
            ui.run_javascript("clearTiles()")
            selection.refresh()

        @ui.refreshable
        def selection() -> None:
            if picked:
                some = [photo for photo in shown if photo.id in set(picked)]
                with ui.element("div").classes("bar"):
                    html(count(len(picked), "foto elegida", "fotos elegidas"), "span")
                    if lib.television:
                        button("Ver en la tele", lambda: watch(some), "main", "tv")
                    button("Copiar a una carpeta", lambda: copy(some))
                    if lib.saver:
                        button(off_television.text(lib, picked), lambda: take_off(list(picked)))
                    button("Cancelar", unselect, "plain")

        selection()


def _day(day: str, trip: Trip) -> str:
    """Write a day of a trip, as '10 de agosto'."""
    if len(day) < 10:
        return "Sin el día" if len(trip.first) == 10 else trip.when
    taken = date.fromisoformat(day)
    return f"{taken.day} de {MONTHS[taken.month - 1]}"


def _who_went(lib: Library, trip: Trip) -> None:
    """Show who is in the photos. Each one leads to their page."""
    known = {p.id: p for p in lib.people() if people.is_named(p.name) and not p.hidden}
    times = db.together(lib.con, list(trip.photos))
    there = sorted((i for i in times if i in known), key=lambda i: -times[i])
    there = [i for i in there if times[i] >= max(2, LEAST * len(trip.photos))][:12]
    if there:
        faces = "".join(
            f'<a class="who" href="/persona/{i}"><img src="{face_url(known[i].cover)}" alt="">'
            f"<b>{escape(label(known[i].name))}</b></a>"
            for i in there
        )
        html(faces).classes("strip")
