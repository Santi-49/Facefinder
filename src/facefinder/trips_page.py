"""The pages of the trips: all of them, and the photos of one."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from html import escape
from itertools import groupby
from typing import Self
from urllib.parse import quote

from nicegui import run, ui

from . import db, people, trip_move
from .dates import MONTHS
from .labels import LABELS, count_labels, set_labels
from .pages import back_up, copy_out, watch_photos
from .places import fold
from .shell import (
    Library,
    ask_person,
    ask_text,
    button,
    count,
    face_url,
    html,
    icon,
    info,
    label,
    menu,
    page,
    photo_tile,
    switch,
    tell,
    text_field,
    tiles,
)
from .trips import Trip, find_again, rename, set_wrong, who_went
from .viewer import Viewer

SHOWN = 10  # labels in view, and people of a trip


@dataclass
class Filter:
    """Which trips are shown. It is kept in the address, so going back works."""

    text: str = ""
    label: str = ""
    person: int = 0
    seen: bool = False  # also where that person is only in some photo
    days: bool | None = None  # only the days out, or only the rest

    @classmethod
    def read(cls, lib: Library, query: Mapping[str, str]) -> Self:
        """Read it from an address, ignoring anything odd in it."""
        person = int(query["p"]) if query.get("p", "").isdigit() else 0
        return cls(
            query.get("q", "").strip(),
            query.get("e", ""),
            person if any(one.id == person for one in lib.people()) else 0,
            "alguna" in query,
            {"si": True, "no": False}.get(query.get("dias", "")),
        )

    def address(self) -> str:
        """Write it as the address of the page."""
        parts = {
            "q": quote(self.text),
            "e": quote(self.label),
            "p": str(self.person or ""),
            "alguna": "1" if self.person and self.seen else "",
            "dias": {True: "si", False: "no"}.get(self.days, ""),
        }
        return "/viajes?" + "&".join(f"{key}={value}" for key, value in parts.items() if value)


@dataclass
class _All:
    """What is known of the trips."""

    trips: list[Trip]
    covers: dict[str, int]
    removed: list[Trip]  # those that the user took out
    labels: dict[str, list[str]]
    went: dict[str, tuple[list[int], set[int]]]  # who went, and who is in any photo


def _read(lib: Library) -> tuple[list[Trip], dict[str, list[str]]]:
    """Return the trips and their labels. The first time it takes a moment."""
    con = db.connect(lib.database)  # one of its own, as it works in another thread
    try:
        trips = lib.trips.list(con)
        return trips, lib.labels.of(con, trips)
    finally:
        con.close()


def _read_all(lib: Library) -> _All:
    """Return the trips, and all that is needed to show them and to find them."""
    con = db.connect(lib.database)  # one of its own, as it works in another thread
    try:
        trips, removed = lib.trips.list(con), lib.trips.list(con, wrong=True)
        labels, went = lib.labels.of(con, trips), who_went(con, trips)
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
    return _All(trips, covers, removed, labels, went)


def _link(trip: Trip) -> str:
    return f"/viaje?cual={quote(trip.key, safe='')}"


def _choose(lib: Library, known: _All, chosen: Filter) -> list[Trip]:
    """Return the trips that fit the filter."""
    names = {person.id: person.name for person in lib.people()}

    def fits(trip: Trip) -> bool:
        labels, (went, seen) = known.labels[trip.key], known.went[trip.key]
        if chosen.days is not None and trip.is_day != chosen.days:
            return False
        if chosen.label and chosen.label not in labels:
            return False
        if chosen.person and chosen.person not in (seen if chosen.seen else went):
            return False
        about = [trip.title, trip.place, trip.when, *labels, *(names.get(i, "") for i in went)]
        about = fold(" ".join(about))
        return all(word in about for word in fold(chosen.text).split())

    return [trip for trip in known.trips if fits(trip)]


async def trips_page(lib: Library, chosen: Filter) -> None:
    """Show every trip and every day out, by year."""
    known = await run.io_bound(_read_all, lib)
    trips, covers, removed = known.trips, known.covers, known.removed

    def update(**changes) -> None:
        for name, value in changes.items():
            setattr(chosen, name, value)
        ui.run_javascript(f"history.replaceState(null, '', {json.dumps(chosen.address())})")
        listing.refresh()

    async def ask_who() -> None:
        name = await ask_person(lib, "¿Quién fue?")
        person = next((one.id for one in lib.people() if one.name == name), 0)
        if person:
            update(person=person, seen=False)

    def filters() -> None:
        """Show the labels there are, and who was chosen."""
        used = count_labels(known.labels)[:SHOWN]
        if chosen.label and chosen.label not in used:
            used = [chosen.label, *used]
        with ui.element("div").classes("chips labels"):
            if chosen.person:
                who = next(one for one in lib.people() if one.id == chosen.person)
                chip = (
                    ui.element("button")
                    .classes("chip on")
                    .props(f'title="Quitar: {escape(who.name)}"')
                )
                with chip.on("click", lambda: update(person=0)):
                    html(f'<img src="{face_url(who.cover)}" alt="">{escape(who.name)}'
                         + icon("close"), "span")  # fmt: skip
                switch({"Fue": False, "Sale en alguna foto": True}, chosen.seen,
                       lambda value: update(seen=value))  # fmt: skip
            else:
                button("Quién fue", ask_who)
            for one in used:
                on = one == chosen.label
                chip = ui.element("button").classes("chip on" if on else "chip")
                chip.props(f"aria-pressed={str(on).lower()}")
                with chip.on("click", lambda _, one=one, on=on: update(label="" if on else one)):
                    html(escape(one) + (icon("close") if on else ""), "span")

    with page(lib, "Viajes"):

        @ui.refreshable
        def listing() -> None:
            with ui.element("div").classes("row head"):
                html("Viajes" + info(
                    "Salen solos, por la fecha y el lugar que guardan las fotos del móvil. Si no lo"
                    " guardan, por el nombre de la carpeta. Si algo no es un viaje, ábrelo y"
                    " quítalo: se puede recuperar. Las etiquetas salen de lo que se ve."
                ), "h1")  # fmt: skip
                if len({trip.is_day for trip in trips}) > 1:
                    switch(
                        {"Todos": None, "Viajes": False, "Salidas de un día": True},
                        chosen.days,
                        lambda value: update(days=value),
                    )
                ui.element("span").classes("push")
                button("Crear un viaje", create)
            filters()
            shown = _choose(lib, known, chosen)
            if not shown:
                html("Ningún viaje es así", "h2")
                button("Verlos todos", lambda: ui.navigate.to("/viajes"), "main").style(
                    "margin-top:14px"
                )
            years = ""
            for year, group in groupby(shown, key=lambda trip: trip.year):
                some = list(group)
                cards = "".join(
                    f'<a href="{_link(trip)}"><img src="/media/thumb/{covers[trip.key]}" alt=""'
                    f' loading="lazy"><b>{escape(trip.title)}</b><small>{_short(trip)}</small>'
                    f"<small>{escape(' · '.join(known.labels[trip.key]))}</small></a>"
                    for trip in some
                )
                years += f'<section style="--count:{len(some)}"><h2>{year or "Sin fecha"}</h2>'
                years += f"<div>{cards}</div></section>"
            html(years).classes("journeys")

        async def create() -> None:
            if key := await trip_move.ask_new_trip(lib, [*trips, *removed]):
                ui.navigate.to(f"/viaje?cual={quote(key, safe='')}")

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
            with ui.element("div").classes("finder"):
                html(icon("search")).style("display:contents")
                ui.element("input").classes("field").props(
                    'type=search aria-label="Buscar un viaje"'
                    ' placeholder="Busca: nieve, Roma, 2019, un nombre…"'
                    f' value="{escape(chosen.text)}"'
                ).on("input", lambda e: update(text=e.args.strip()),
                     js_handler="(e) => emit(e.target.value)", throttle=0.3)  # fmt: skip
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
        button("Crear un viaje", create, "main")
        if lib.work.counts[db.PENDING]:
            html("Van saliendo mientras se procesan las fotos.", "p").classes("mute lead")


def _short(trip: Trip) -> str:
    """Write the dates without the year, which is already above, and how many photos."""
    when = trip.when.removesuffix(f" de {trip.year}")
    return f"{when} · {count(len(trip.photos), 'foto', 'fotos')}"


async def trip_page(lib: Library, key: str) -> None:
    """Show the photos of a trip, by day."""
    trips, labels = await run.io_bound(_read, lib)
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
        shown = db.group_copies([photos[i] for i in trip.photos if i in photos])
        picked: list[int] = []

        def everything() -> list[db.Photo]:
            """Return its photos, also those almost equal to the ones shown."""
            stacks = {photo.stack or photo.id for photo in shown}
            return [p for i in trip.photos if (p := photos.get(i)) and (p.stack or i) in stacks]

        def left(some: list[int]) -> None:
            """Take out of the page the photos that are not of this trip any more."""
            shown[:] = [photo for photo in shown if photo.id not in set(some)]
            if not shown:
                ui.navigate.to("/viajes")
                return
            ui.run_javascript(f"dropTiles({json.dumps(some)})")
            unselect()
            heading.refresh()

        async def move(some: list[int]) -> None:
            await trip_move.move(lib, some, lambda key: left(some), trip.key)

        def take_out(some: list[int]) -> None:
            trip_move.put(lib, some, trip_move.OUT, "", lambda key: left(some))

        viewer = Viewer(lib, None, trip.key, left)

        def forget() -> None:
            set_wrong(lib.con, trip.key)

            def undo() -> None:
                set_wrong(lib.con, trip.key, wrong=False)
                ui.navigate.to(_link(trip))

            tell(f"{trip.title} ya no sale en Viajes.", "Deshacer", undo)

        async def change_labels() -> None:
            used = [*count_labels(labels), *LABELS]
            wanted = await _ask_labels(labels[trip.key], list(dict.fromkeys(used)))
            if wanted is not None and wanted != labels[trip.key]:
                set_labels(lib.con, trip, wanted, trips)
                labels[trip.key] = wanted
                about_it.refresh()

        @ui.refreshable
        def about_it() -> None:
            """Show its labels. Each one leads to the other trips that have it."""
            with ui.element("div").classes("chips labels"):
                for one in labels[trip.key]:
                    with (
                        ui.element("button")
                        .classes("chip")
                        .on("click", lambda _, one=one: ui.navigate.to(Filter(label=one).address()))
                    ):
                        html(escape(one), "span")
                text = "Cambiar etiquetas" if labels[trip.key] else "Poner etiquetas"
                button(text, change_labels, "plain")

        async def copy(some: list[db.Photo]) -> None:
            await copy_out(lib, f"{trip.title} {trip.when}", some)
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

            @ui.refreshable
            def heading() -> None:
                html(escape(trip.title), "h1")
                about = [trip.place, trip.when, count(len(shown), "foto", "fotos")]
                html(" · ".join(part for part in about if part), "p").classes("mute")

            with ui.element("div"):
                heading()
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
                    button(
                        "Copia de seguridad",
                        lambda: back_up(lib, trip.title, everything()),
                        "plain",
                    )
                    button("No es un viaje", forget, "plain")

            actions()
        about_it()
        _who_went(lib, trip)
        sizes = db.stack_sizes(lib.con)
        by_day = groupby(shown, key=lambda photo: (photo.taken or "")[:10])
        tiles(
            [(_day(day, trip), [photo_tile(p, sizes.get(p.stack, 1)) for p in some])
             for day, some in by_day],
            "photos", lambda e: clicked(e.args), always=False,
            keys={"v": move, "delete": take_out},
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
                    button("Pasar a otro viaje", lambda: move(list(picked)))
                    button("Quitar del viaje", lambda: take_out(list(picked)))
                    button("Cancelar", unselect, "plain")

        selection()


def _day(day: str, trip: Trip) -> str:
    """Write a day of a trip, as '10 de agosto'."""
    if len(day) < 10:
        return "Sin el día" if len(trip.first) == 10 else trip.when
    taken = date.fromisoformat(day)
    return f"{taken.day} de {MONTHS[taken.month - 1]}"


async def _ask_labels(now: list[str], known: list[str]) -> list[str] | None:
    """Let the user choose the labels of a trip, or write others. None if it was closed."""
    chosen = list(now)
    known = list(dict.fromkeys([*now, *known]))

    def turn(one: str) -> None:
        chosen.remove(one) if one in chosen else chosen.append(one)
        options.refresh()

    def add(text: str) -> None:
        one = " ".join(text.split())[:30]
        if not one:
            return
        one = next((other for other in known if fold(other) == fold(one)), one)
        if one not in known:
            known.insert(0, one)
        if one not in chosen:
            chosen.append(one)
        options.refresh()

    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html("Etiquetas del viaje", "h2")
        field = text_field(
            lambda text: None, 'maxlength=30 placeholder="Escribe otra" aria-label="Otra etiqueta"'
        )
        field.on("keydown.enter", lambda e: add(e.args),
                 js_handler="(e) => { emit(e.target.value); e.target.value = '' }")  # fmt: skip

        @ui.refreshable
        def options() -> None:
            with ui.element("div").classes("chips labels"):
                for one in known:
                    on = one in chosen
                    chip = ui.element("button").classes("chip on" if on else "chip")
                    with chip.props(f"aria-pressed={str(on).lower()}").on(
                        "click", lambda _, one=one: turn(one)
                    ):
                        html(escape(one), "span")

        options()
        button("Guardar", lambda: None, "main").on(
            # What was written and not added counts too
            "click", lambda e: (add(e.args), dialog.submit(chosen)),
            js_handler="() => emit(document.querySelector('.ask input').value)",
        )  # fmt: skip
    result = await dialog
    dialog.delete()
    return result


def _who_went(lib: Library, trip: Trip) -> None:
    """Show who is in the photos. Each one leads to their page."""
    known = {p.id: p for p in lib.people() if people.is_named(p.name) and not p.hidden}
    went, _ = who_went(lib.con, [trip])[trip.key]
    there = [person for person in went if person in known][:SHOWN]
    if there:
        faces = "".join(
            f'<a class="who" href="/persona/{i}"><img src="{face_url(known[i].cover)}" alt="">'
            f"<b>{escape(label(known[i].name))}</b></a>"
            for i in there
        )
        html(faces).classes("strip")
