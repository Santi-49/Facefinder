"""Move photos from one trip to another, take them out of it, and make trips by hand."""

import json
from collections.abc import Callable
from datetime import date
from html import escape

from nicegui import run, ui

from . import db
from .places import fold
from .shell import Library, button, count, drop, end_row, html, tell, text_field
from .trips import Trip, free_photos, make_trip, put_back, put_photos

SHOWN = 40  # trips in the list, first those of the days closest to the photos
OUT, NEW = "", "+"  # what is chosen, when it is not one of the trips


def _all_trips(lib: Library) -> list[Trip]:
    con = db.connect(lib.database)  # one of its own, as it works in another thread
    try:
        return lib.trips.list(con)
    finally:
        con.close()


def _day(taken: str) -> int:
    """Return a date as a number, although the day or the month may be missing."""
    year, month, day = (*(int(part) for part in taken[:10].split("-")), 1, 1)[:3]
    return year * 372 + month * 31 + day


def sort_by_date(trips: list[Trip], taken: str) -> list[Trip]:
    """Sort some trips, first those closest to a date."""
    if not taken:
        return trips
    when = _day(taken)

    def away(trip: Trip) -> int:
        if not trip.first:
            return 10**6
        return max(_day(trip.first) - when, when - _day(trip.last), 0)

    return sorted(trips, key=away)


async def ask_trip(trips: list[Trip], many: int, taken: str, inside: bool) -> tuple[str, ...]:
    """Let the user choose a trip. Return its key and title, OUT or NEW with a name, or nothing."""
    near = sort_by_date(trips, taken)
    written = ""
    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        one = many == 1
        html("¿De qué viaje es esta foto?" if one else f"¿De qué viaje son estas {many} fotos?",
             "h2")  # fmt: skip
        field = text_field(
            lambda text: None,
            'autofocus maxlength=40 placeholder="Busca un viaje, o escribe uno nuevo"'
            ' aria-label="Viaje"',
        )

        def option(text: str, chosen: tuple[str, str]) -> None:
            with ui.element("button").classes("option") as item:
                item.on("click", lambda: dialog.submit(chosen))
                html(text).classes("bare")

        @ui.refreshable
        def options() -> None:
            wanted = fold(written).split()
            found = [
                trip
                for trip in near
                if all(word in fold(f"{trip.name} {trip.place} {trip.when}") for word in wanted)
            ]
            with ui.element("div").classes("options"):
                if written:
                    option(f"Crear el viaje «{escape(written)}»", (NEW, written))
                elif inside:
                    option("De ninguno", (OUT, ""))
                for trip in found[:SHOWN]:
                    option(
                        f'<img src="/media/thumb/{trip.photos[0]}" alt="">{escape(trip.name)}'
                        f"<small>{escape(trip.when)}</small>",
                        (trip.key, trip.name),
                    )

        def write(event) -> None:
            nonlocal written
            written = " ".join(event.args.split())
            options.refresh()

        options()
        with ui.element("div").classes("row end"):
            button("Cancelar", dialog.close, "plain")
        field.on("input", write, js_handler="(e) => emit(e.target.value)")
    chosen = await dialog
    drop(dialog)
    return chosen or ()


async def move(
    lib: Library, photos: list[int], done: Callable[[str], object], now: str = ""
) -> None:
    """Ask in which trip some photos go, and put them there. 'now' is the key of the one shown."""
    if not photos:
        return
    trips = await run.io_bound(_all_trips, lib)
    taken = lib.con.execute(
        "SELECT MIN(taken) FROM photos WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(photos),),
    ).fetchone()[0]
    inside = bool(set(photos) & {photo for trip in trips for photo in trip.photos})
    others = [trip for trip in trips if trip.key != now]
    chosen = await ask_trip(others, len(photos), taken or "", inside)
    if chosen:
        put(lib, photos, *chosen, done)


def put(
    lib: Library, photos: list[int], key: str, title: str, done: Callable[[str], object]
) -> None:
    """Put some photos in a trip, a new one or none, and offer to undo it."""
    key = make_trip(lib.con, title) if key == NEW else key
    before = put_photos(lib.con, photos, key)
    done(key)

    def undo() -> None:
        put_back(lib.con, before)
        ui.navigate.reload()

    one = len(photos) == 1
    if key:
        text = f"{count(len(photos), 'foto está', 'fotos están')} ahora en {title}."
    else:
        text = f"{count(len(photos), 'foto ya no está', 'fotos ya no están')} en ningún viaje."
        text += " Sigue en Fotos." if one else " Siguen en Fotos."
    tell(text, "Deshacer", undo)


async def ask_new_trip(lib: Library, trips: list[Trip]) -> str:
    """Let the user make a trip with the photos of some days. Return its key, or nothing."""
    values = {"name": "", "first": "", "last": ""}

    def found() -> list[int]:
        first, last = values["first"], values["last"] or values["first"]
        return free_photos(lib.con, trips, min(first, last), max(first, last)) if first else []

    def set_value(name: str, text: str) -> None:
        values[name] = text.strip()
        if name != "name":
            how_many.refresh()

    def save() -> None:
        photos = found()
        if not values["name"] or not photos:
            tell("Escribe un nombre." if photos else "Elige unos días en los que haya fotos.")
            return
        key = make_trip(lib.con, values["name"])
        put_photos(lib.con, photos, key)
        dialog.submit(key)

    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html("Crear un viaje", "h2")
        hint = 'autofocus maxlength=40 placeholder="Cómo se llama" aria-label="Nombre"'
        text_field(lambda text: set_value("name", text), hint)
        with ui.element("div").classes("days"):
            for name, label in (("first", "Desde"), ("last", "Hasta")):
                with ui.element("label"):
                    html(label, "span")
                    ui.element("input").classes("field").props(
                        f"type=date max={date.today().isoformat()}"
                    ).on("change", lambda e, name=name: set_value(name, e.args),
                         js_handler="(e) => emit(e.target.value)")  # fmt: skip

        @ui.refreshable
        def how_many() -> None:
            text = "Lleva las fotos de esos días que no estén en otro viaje."
            if values["first"]:
                text = count(len(found()), "foto", "fotos") + " de esos días sin viaje."
            html(text, "p").classes("mute")

        how_many()
        html("También puedes elegir las fotos en «Fotos» y pulsar «Pasar a un viaje».",
             "p").classes("mute")  # fmt: skip
        end_row(dialog, "Crear", save)
    key = await dialog
    drop(dialog)
    return key or ""
