"""The pages of the trips: all of them, and the photos of one."""

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from html import escape
from itertools import groupby
from typing import Self
from urllib.parse import quote

from nicegui import run, ui

from . import db, off_television, people, trip_move
from .dates import MONTHS
from .labels import KINDS, LABELS, count_labels, rename_label, set_labels
from .pages import back_up, copy_out, queue_button, watch_photos
from .places import fold
from .shell import (
    WRITTEN,
    Library,
    ask_person,
    ask_text,
    button,
    count,
    drop,
    end_row,
    face_url,
    html,
    icon,
    info,
    label,
    menu,
    page,
    photo_tile,
    quoted,
    switch,
    tell,
    text_field,
    tiles,
)
from .trips import (
    Trip,
    choose_covers,
    find_again,
    keep_covers,
    rename,
    set_cover,
    set_wrong,
    weigh,
    who_went,
)
from .viewer import Viewer

PATIENCE = 0.5  # seconds without saying that it is still looking
SHOWN = 10  # labels in view, and people of a trip


@dataclass
class Filter:
    """Which trips are shown. It is kept in the address, so going back works."""

    text: str = ""
    label: str = ""
    person: int = 0
    days: bool | None = None  # only the days out, or only the rest
    best: bool = False  # the most important first, and not by year

    @classmethod
    def read(cls, lib: Library, query: Mapping[str, str]) -> Self:
        """Read it from an address, ignoring anything odd in it."""
        person = int(query["p"]) if query.get("p", "").isdigit() else 0
        return cls(
            query.get("q", "").strip(),
            query.get("e", ""),
            person if any(one.id == person for one in lib.people()) else 0,
            {"si": True, "no": False}.get(query.get("dias", "")),
            query.get("orden") == "importancia",
        )

    def address(self) -> str:
        """Write it as the address of the page."""
        parts = {
            "q": quote(self.text),
            "e": quote(self.label),
            "p": str(self.person or ""),
            "dias": {True: "si", False: "no"}.get(self.days, ""),
            "orden": "importancia" if self.best else "",
        }
        return "/viajes?" + "&".join(f"{key}={value}" for key, value in parts.items() if value)


@dataclass
class _All:
    """What is known of the trips."""

    trips: list[Trip]
    covers: dict[str, int]
    removed: list[Trip]  # those that the user took out
    labels: dict[str, list[str]]
    went: dict[str, list[int]]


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
        covers = choose_covers(con, trips)
    finally:
        con.close()
    return _All(trips, covers, removed, labels, went)


async def _wait[T](read: Callable[[Library], T], lib: Library, text: str) -> T:
    """Read what a page needs. If it takes long, the page is seen meanwhile, with a text."""
    job = asyncio.create_task(run.io_bound(read, lib))
    done, _ = await asyncio.wait([job], timeout=PATIENCE)
    if done:
        return job.result()
    says = html(text, "p").classes("mute").props("role=status")
    await ui.context.client.connected()  # NiceGUI sends the page now, and not an error after 3 s
    try:
        found = await job
    except Exception:
        says.set_content("No se ha podido. Vuelve a abrir esta página.")
        raise
    says.delete()
    return found


def _link(trip: Trip) -> str:
    return f"/viaje?cual={quote(trip.key, safe='')}"


def _choose(lib: Library, known: _All, chosen: Filter) -> list[Trip]:
    """Return the trips that fit the filter."""
    names = {person.id: person.name for person in lib.people()}

    def fits(trip: Trip) -> bool:
        labels, went = known.labels[trip.key], known.went[trip.key]
        if chosen.days is not None and trip.is_day != chosen.days:
            return False
        if chosen.label and chosen.label not in labels:
            return False
        if chosen.person and chosen.person not in went:
            return False
        about = [trip.name, trip.place, trip.when, *labels, *(names.get(i, "") for i in went)]
        about = fold(" ".join(about))
        return all(word in about for word in fold(chosen.text).split())

    found = [trip for trip in known.trips if fits(trip)]
    return sorted(found, key=weigh, reverse=True) if chosen.best else found


async def trips_page(lib: Library, chosen: Filter) -> None:
    """Show every trip and every day out, by year."""

    def update(**changes) -> None:
        for name, value in changes.items():
            setattr(chosen, name, value)
        ui.run_javascript(f"history.replaceState(null, '', {json.dumps(chosen.address())})")
        listing.refresh()

    async def ask_who() -> None:
        name = await ask_person(lib, "¿Quién fue?")
        person = next((one.id for one in lib.people() if one.name == name), 0)
        if person:
            update(person=person)

    async def call_label() -> None:
        name = await ask_text("¿Cómo se llama esta etiqueta?", chosen.label)
        name = " ".join((name or "").split())[:30]
        if name and name != chosen.label:
            rename_label(lib.con, chosen.label, name)
            chosen.label = name
            ui.navigate.to(chosen.address())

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
                    .props(f"title={quoted(f'Quitar: {who.name}')}")
                )
                with chip.on("click", lambda: update(person=0)):
                    html(f'<img src="{face_url(who.cover)}" alt="">{escape(who.name)}'
                         + icon("close"), "span")  # fmt: skip
            else:
                button("Quién fue", ask_who)
            for one in used:
                on = one == chosen.label
                chip = ui.element("button").classes("chip on" if on else "chip")
                chip.props(f"aria-pressed={str(on).lower()}")
                with chip.on("click", lambda _, one=one, on=on: update(label="" if on else one)):
                    html(escape(one) + (icon("close") if on else ""), "span")
            if chosen.label:
                button("Cambiar el nombre de la etiqueta", call_label, "plain")

    with page(lib, "Viajes"):
        known = await _wait(_read_all, lib, "Buscando tus viajes…")
        trips, covers, removed = known.trips, known.covers, known.removed

        @ui.refreshable
        def listing() -> None:
            with ui.element("div").classes("results-row"):
                if len({trip.is_day for trip in trips}) > 1:
                    switch(
                        {"Todos": None, "Viajes": False, "Escapadas": True},
                        chosen.days,
                        lambda value: update(days=value),
                    )
                filters()
                with ui.element("div").classes("row"):
                    switch(
                        {"Por años": False, "Los más importantes": True},
                        chosen.best,
                        lambda value: update(best=value),
                    )
            shown = _choose(lib, known, chosen)
            if not shown:
                with ui.element("div").classes("stack"):
                    html("Ningún viaje es así", "h2")
                    button("Verlos todos", lambda: ui.navigate.to("/viajes"), "main")
            years = ""
            for year, group in groupby(
                shown, key=lambda trip: "" if chosen.best else trip.year or "Sin fecha"
            ):
                some = list(group)
                cards = "".join(
                    f'<a class="cover" href="{_link(trip)}"><span class="picture">'
                    f'<img src="/media/{_size(chosen, i)}/{covers[trip.key]}"'
                    ' alt="" loading="lazy">'
                    f'<span class="over"><b>{escape(trip.name)}</b>'
                    f"<small>{_short(trip, chosen.best)}</small></span></span>"
                    f"<small>{escape(' · '.join(known.labels[trip.key]))}</small></a>"
                    for i, trip in enumerate(some)
                )
                years += f'<section style="--count:{len(some)}">{year and f"<h2>{year}</h2>"}'
                years += f"<div>{cards}</div></section>"
            html(years).classes("journeys best" if chosen.best else "journeys")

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
                        html(f"<b>{escape(trip.name)}</b><small>{escape(trip.when)}</small>")
                        button("Volver a ponerlo", lambda trip=trip: recover(trip))

        if trips:
            with ui.element("div").classes("head"):
                html("Viajes" + info(
                    "Salen solos, por la fecha y el lugar que guardan las fotos del móvil. Si no lo"
                    " guardan, por el nombre de la carpeta. Si algo no es un viaje, ábrelo y"
                    " quítalo: se puede recuperar. Las etiquetas salen de lo que se ve."
                    " Los más importantes son los de más días y más fotos."
                ), "h1")  # fmt: skip
                with ui.element("div").classes("finder"):
                    html(icon("search"))
                    ui.element("input").classes("field").props(
                        'type=search aria-label="Buscar un viaje"'
                        ' placeholder="Busca: nieve, Roma, 2019, un nombre…"'
                        f' value="{escape(chosen.text)}"'
                    ).on("input", lambda e: update(text=e.args.strip()),
                         js_handler="(e) => emit(e.target.value)", throttle=0.3)  # fmt: skip
                ui.element("span").classes("push")
                button("Crear un viaje", create)
            listing()
        if removed:
            taken_out()
        if trips or removed:
            return
        with ui.element("div").classes("stack"):
            html("Todavía no hay viajes", "h1")
            html(
                "Se encuentran solos, por la fecha y el lugar de las fotos."
                + info(
                    "Lo que está lejos de casa es un viaje. También vale el nombre de la carpeta,"
                    " si es el de un sitio."
                ),
                "p",
            ).classes("mute")
            if lib.work.counts[db.PENDING]:
                html("Van saliendo mientras se procesan las fotos.", "p").classes("mute")
            button("Crear un viaje", create, "main")


def _size(chosen: Filter, position: int) -> str:
    """Return which picture a cover needs. The most important one is larger than the others."""
    return "preview" if chosen.best and not position else "thumb"


def _short(trip: Trip, whole: bool = False) -> str:
    """Write the dates, without the year if it is already above, and how many photos."""
    when = trip.when if whole else trip.when.removesuffix(f" de {trip.year}")
    return f"{when} · {count(len(trip.photos), 'foto', 'fotos')}"


async def trip_page(lib: Library, key: str) -> None:
    """Show the photos of a trip, by day."""
    with page(lib, "Viajes"):
        trips, labels = await _wait(_read, lib, "Buscando el viaje…")
        trip = find_again(key, trips)
        if not trip:
            with ui.element("div").classes("stack"):
                html("Este viaje ya no está", "h1")
                button("Ver los viajes", lambda: ui.navigate.to("/viajes"), "main")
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

        def use_as_cover(photo: int) -> None:
            before = set_cover(lib.con, trip, photo, trips)
            heading.refresh()
            tell(
                f"Esta foto es la portada de {trip.name}.",
                "Deshacer",
                lambda: keep_covers(lib.con, before),
            )

        viewer = Viewer(lib, None, trip.key, left, use_as_cover)

        def forget() -> None:
            set_wrong(lib.con, trip.key)

            def undo() -> None:
                set_wrong(lib.con, trip.key, wrong=False)
                ui.navigate.to(_link(trip))

            tell(f"{trip.name} ya no sale en Viajes.", "Deshacer", undo)

        async def change_labels() -> None:
            used = [*count_labels(labels), *KINDS, *LABELS]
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
                button(text, change_labels, "plain only" if labels[trip.key] else "plain", "edit")

        async def copy(some: list[db.Photo]) -> None:
            await copy_out(lib, f"{trip.name} {trip.when}", some)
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
                text = f"En la tele solo saldrán fotos de {trip.name}."
            elif others:
                text = f"{trip.name} ya no sale en la tele."
            else:
                text = "En la tele vuelven a salir todas."
            tell(
                text,
                "Ver el salvapantallas",
                lambda: ui.navigate.to("/salvapantallas"),
            )

        @ui.refreshable
        def heading() -> None:
            """Show its name over its cover."""
            cover = choose_covers(lib.con, [trip])[trip.key]
            about = [trip.place, trip.when, count(len(shown), "foto", "fotos")]
            about = escape(" · ".join(part for part in about if part))
            words = f'<div class="over"><h1>{escape(trip.name)}</h1><p>{about}</p></div>'
            html(f'<img src="/media/preview/{cover}" alt="">{words}').classes("trip-top")

        heading()

        async def call() -> None:
            name = await ask_text("¿Cómo se llama este viaje?", trip.name)
            if name and name != trip.name:
                rename(lib.con, trip, name, trips)
                ui.navigate.to(_link(trip))

        with ui.element("div").classes("trip-row"):
            about_it()

            @ui.refreshable
            def actions() -> None:
                if lib.live:
                    queue_button(lambda: watch(shown))
                with menu("Más opciones"):
                    button("Cambiar el nombre", call, "plain")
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
        _who_went(lib, trip)
        sizes = db.stack_sizes(lib.con)
        by_day = groupby(shown, key=lambda photo: (photo.taken or "")[:10])
        off = off_television.find(lib.con)
        tiles(
            [(_day(day, trip),
              [photo_tile(lib, p, sizes.get(p.stack, 1), p.id in off) for p in some])
             for day, some in by_day],
            "photos", lambda e: clicked(e.args), always=False,
            keys={"t": take_off, "v": move, "delete": take_out},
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
                    if lib.live:
                        queue_button(lambda: watch(some))
                    button("Quitar del viaje", lambda: take_out(list(picked)), "wide-only")
                    with menu("Más opciones"):
                        if len(picked) == 1:
                            button("Usar de portada", cover, "plain")
                        button("Quitar del viaje", lambda: take_out(list(picked)), "plain")
                        button("Pasar a otro viaje", lambda: move(list(picked)), "plain")
                        button("Copiar a una carpeta", lambda: copy(some), "plain")
                        if lib.saver:
                            text = off_television.text(lib, picked)
                            button(text, lambda: take_off(list(picked)), "plain")
                    button("Cancelar", unselect, "only", "close")

        def cover() -> None:
            use_as_cover(picked[0])
            unselect()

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
        # What was written and not added counts too
        end_row(dialog, "Guardar", lambda text: (add(text), dialog.submit(chosen)), WRITTEN)
    result = await dialog
    drop(dialog)
    return result


def _who_went(lib: Library, trip: Trip) -> None:
    """Show who is in the photos. Each one leads to their page."""
    known = {p.id: p for p in lib.people() if people.is_named(p.name) and not p.hidden}
    went = who_went(lib.con, [trip])[trip.key]
    there = [person for person in went if person in known][:SHOWN]
    if there:
        faces = "".join(
            f'<a class="who" href="/persona/{i}"><img src="{face_url(known[i].cover)}" alt="">'
            f"<b>{escape(label(known[i].name))}</b></a>"
            for i in there
        )
        html(faces).classes("strip")
