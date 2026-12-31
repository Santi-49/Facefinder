"""The pages: photos, people, one person and processing."""

import copy
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from html import escape
from itertools import groupby
from pathlib import Path
from typing import Self
from urllib.parse import quote

from nicegui import run, ui

from . import dates, db, families, feasts, folders, off_television, people, startup, trip_move
from .absorb import Candidate, candidates
from .cloud import list_house_folders
from .family_menu import FamilyMenu
from .folds import FEW, Folds
from .gallery import copy_photos
from .nearby import Computer, local_address
from .pairing import pair_with
from .saver import FAR
from .search import Found, split_people
from .shell import (
    STATIC,
    WRITTEN,
    Library,
    ask_folder,
    ask_person,
    button,
    count,
    drop,
    duration,
    end_row,
    face_url,
    html,
    hush,
    icon,
    info,
    label,
    list_tasks,
    menu,
    number,
    page,
    percent,
    photo_tile,
    quoted,
    switch,
    tell,
    tell_change,
    text_field,
    tile,
    tiles,
)
from .steps import ENOUGH, first_steps
from .suggest import next_pair
from .viewer import Viewer, show_file

GROUPS_SHOWN = 24
MOST_WATCHED = 500  # photos sent to the television at once
WORTH_NAMING = 20  # photos. Less in a small collection


LONG = 10 * 60  # seconds that make a video a long one
KINDS = {"fotos": "Fotos", "videos": "Vídeos", "largos": "Vídeos largos"}
PLACES = {"aqui": "En este ordenador", "casa": "En los otros"}
ORDERS = {"": "Más recientes", "antiguas": "Más antiguas", "nuevas": "Añadidas hace poco"}
LONGEST = {"duracion": "Más largos"}  # only for videos
FACES_SHOWN = 24  # in Fotos, when there are no groups
NAMES_SHOWN = 4  # in the title of a search
BETWEEN = 6  # photos with people between two landscapes, at least


def join_names(names: list[str], last: str) -> str:
    """Write a list of names as one would say it."""
    if last == "y" and len(names) > 1 and re.match(r"h?i(?![aeo])", names[-1], re.IGNORECASE):
        last = "e"
    return " ".join([", ".join(names[:-1]), last, names[-1]]) if len(names) > 1 else names[0]


@dataclass
class Search:
    """What the user is looking for. It is kept in the address, so going back works."""

    people: list[int]
    match_any: bool = False
    years: tuple[int, int] | None = None
    alone: bool = False
    piles: bool = True
    ages: dict[int, tuple[int, int]] = field(default_factory=dict)
    text: str = ""
    kind: str = ""  # one of KINDS
    month: int = 0
    order: str = ""  # one of ORDERS or LONGEST
    where: str = ""  # one of PLACES
    every: bool = False  # without looking for anything, also the photos with nobody
    feast: str = ""  # one of feasts.FEASTS, or a day

    @classmethod
    def read(cls, lib: Library, query: Mapping[str, str]) -> Self:
        """Read a search from an address, ignoring anything odd in it."""
        known = {p.id for p in lib.people()}
        years = re.fullmatch(r"(\d{4})-(\d{4})", query.get("a", ""))
        ages = re.findall(r"(\d+)\.(\d+)-(\d+)", query.get("edad", ""))
        return cls(
            [int(i) for i in query.get("p", "").split(",") if i.isdigit() and int(i) in known],
            "alguna" in query,
            (int(years[1]), int(years[2])) if years else None,
            "solo" in query,
            "todas" not in query,
            {int(person): (int(low), int(high)) for person, low, high in ages},
            query.get("q", "").strip(),
            query["tipo"] if query.get("tipo") in KINDS else "",
            int(query["mes"]) if query.get("mes") in map(str, range(1, 13)) else 0,
            query["orden"] if query.get("orden") in ORDERS | LONGEST else "",
            query["donde"] if query.get("donde") in PLACES else "",
            query.get("ver") == "todas",
            query["fecha"] if feasts.find(query.get("fecha", "")) else "",
        )

    def address(self, page: str = "/") -> str:
        """Write the search as the address of a page."""
        parts = {
            "p": ",".join(map(str, self.people)),
            "alguna": "1" if self.match_any else "",
            "a": "{}-{}".format(*self.years) if self.years else "",
            "solo": "1" if self.alone else "",
            "todas": "" if self.piles else "1",
            "edad": ",".join(f"{p}.{low}-{high}" for p, (low, high) in self.ages.items()),
            "q": quote(self.text),
            "tipo": self.kind,
            "mes": str(self.month or ""),
            "orden": self.order,
            "donde": self.where,
            "ver": "todas" if self.every else "",
            "fecha": self.feast,
        }
        return f"{page}?" + "&".join(f"{key}={value}" for key, value in parts.items() if value)

    def toggle(self, person: int) -> None:
        """Add someone to the search, or take them out."""
        if person in self.people:
            self.people.remove(person)
            self.ages.pop(person, None)
        else:
            self.people.append(person)
        if not self.people:
            self.years, self.alone = None, False

    def names(self, lib: Library) -> str:
        """Write who is searched."""
        known = {p.id: label(p.name) for p in lib.people()}
        left, names = list(self.people), []
        for family, some in lib.families() if self.match_any else ():
            # Who left it does not count
            whole = {person.id for person in some if family and person.id not in family.away}
            if whole and whole <= set(left):
                names.append(family.name)
                left = [person for person in left if person not in whole]
        names += [known[i] for i in left]
        if len(names) > NAMES_SHOWN:
            names = [*names[: NAMES_SHOWN - 1], f"{len(names) - NAMES_SHOWN + 1} más"]
        return join_names(names, "o" if self.match_any else "y")

    @property
    def filters(self) -> int:
        """Count the filters in use among those behind the button."""
        others = bool(self.kind) + bool(self.month) + bool(self.where)
        return self.alone + (not self.piles) + len(self.ages) + others

    @property
    def is_empty(self) -> bool:
        """Tell whether there is nothing to look for yet."""
        return not (
            self.people
            or self.text
            or self.years
            or self.month
            or self.feast
            or self.kind in ("videos", "largos")
        )

    def title(self, lib: Library) -> str:
        """Say what is being looked for."""
        names = self.names(lib) if self.people else ""
        first, last = self.years or (0, 0)
        feast = feasts.write(self.feast, first if first == last else None)
        if names or self.text or feast:
            return ": ".join(part for part in (names, feast, self.text) if part)
        when = [dates.MONTHS[self.month - 1]] if self.month else []
        when += [f"{first} a {last}" if first < last else str(first)] if first else []
        return " de ".join([KINDS.get(self.kind, "Fotos y vídeos"), *when])

    def allows(self, photo: db.Photo) -> bool:
        """Tell whether a photo is of the kind and the month asked for."""
        if self.kind and (self.kind != "fotos") != (photo.duration is not None):
            return False
        if self.where and (self.where == "casa") != photo.is_away:
            return False
        if self.kind == "largos" and photo.duration < LONG:
            return False
        return not self.month or (photo.taken or "")[5:7] == f"{self.month:02}"

    @property
    def orders(self) -> dict[str, str]:
        """Return the ways to order what is found."""
        return ORDERS | (LONGEST if self.kind in ("videos", "largos") else {})

    def sort(self, photos: list[db.Photo]) -> list[db.Photo]:
        """Put the photos in order. Those without a date always go at the end."""
        if self.order == "nuevas":
            return sorted(photos, key=lambda p: -p.id)
        if self.order in LONGEST and self.order in self.orders:
            return sorted(photos, key=lambda p: -(p.duration or 0))
        dated = [p for p in photos if p.year]
        # Without a month they go with their year, after the others
        end = "" if self.order != "antiguas" else "~"
        dated.sort(key=lambda p: (p.year, _moment(p) or end, p.path),
                   reverse=self.order != "antiguas")  # fmt: skip
        return dated + [p for p in photos if not p.year]

    def right_age(self, photo: db.Photo, born: dict[int, str | None]) -> bool:
        """Tell whether everyone could be the age asked for in a photo."""
        for person, (low, high) in self.ages.items():
            if born.get(person):
                youngest, oldest = dates.ages(born[person], photo.taken or "0001")
                if oldest < low or youngest > high:
                    return False
        return True


def _moment(photo: db.Photo) -> str:
    """Return the date, if at least the month is known, and it is that of the year it has."""
    taken = photo.taken or ""
    return taken if len(taken) >= 7 and taken[:4] == str(photo.year) else ""


def month_of(photo: db.Photo) -> str:
    """Write the month of a photo, or its year if that is all that is known."""
    if not photo.year:
        return ""
    moment = _moment(photo)
    month = f"{dates.MONTHS[int(moment[5:7]) - 1].capitalize()} de " if moment else ""
    return f"{month}{photo.year}"


def read_ages(text: str) -> tuple[int, int] | None:
    """Read '5' or '5-8'."""
    match = re.fullmatch(r"\s*(\d{1,3})(?:\s*(?:-|a)\s*(\d{1,3}))?\s*(?:años)?\s*", text)
    if not match:
        return None
    low, high = int(match[1]), int(match[2] or match[1])
    return min(low, high), max(low, high)


def find_with(lib: Library, search: Search, doubts: list[db.Photo] | None = None) -> list[db.Photo]:
    """Find the photos of some people, or all of them if there are none.

    With a feast, leave apart those that may be of it: see feasts.py.
    """
    photos = _find_with(lib, search)
    if not search.feast:
        return photos
    sure, maybe = feasts.sort_out(lib.con, search.feast, search.sort(photos))
    if doubts is not None:
        doubts += maybe
    return sure


def _find_with(lib: Library, search: Search) -> list[db.Photo]:
    if not search.people:
        return [p for p in db.all_photos(lib.con, waiting=True) if search.allows(p)]
    photos = db.find_photos(lib.con, search.people, search.match_any, alone=search.alone)
    if search.ages:
        born = {p.id: p.born for p in lib.people()}
        photos = [p for p in photos if search.right_age(p, born)]
    return [p for p in photos if search.allows(p)]


def choose_best(lib: Library, photos: list[db.Photo]) -> list[db.Photo]:
    """Return those with people, with a landscape now and then. All of them if there are no faces.

    Somebody without a name counts if they are not just passing by.
    """
    con = lib.con
    # Without DISTINCT, as it would go by the photos and read all the table
    known = {
        i
        for (i,) in con.execute(
            "SELECT f.photo_id FROM faces f LEFT JOIN people n ON n.id = f.person_id"
            " WHERE COALESCE(NOT n.hidden, f.h >= ?) AND f.photo_id NOTNULL",
            (FAR,),
        )
    }
    if not known:
        return photos
    known |= {i for (i,) in con.execute("SELECT id FROM photos WHERE hash IS NULL")}  # not yet
    crowded = {i for (i,) in con.execute("SELECT DISTINCT photo_id FROM faces")}
    landscapes = lib.labels.landscapes(con) - crowded
    best, since = [], 0
    for photo in photos:
        if photo.id in known:
            since += 1
        elif since >= BETWEEN and photo.id in landscapes and photo.duration is None:
            since = 0
        else:
            continue
        best.append(photo)
    return best


async def watch_photos(lib: Library, photos: list[db.Photo]) -> bool:
    """Put some photos in the queue of the television, in the order in which they are here."""
    some = photos[:MOST_WATCHED]
    tell("Poniéndolo en la cola…")
    if not lib.has_television():
        tell("Falta preparar la tele, solo la primera vez.", "Prepararla",
             lambda: ui.navigate.to("/salvapantallas"))  # fmt: skip
        return False
    problem, missing = await run.io_bound(lib.live.queue, [p.id for p in some])
    if problem:
        tell(problem)
        return False
    text = f"En la cola: {count(len(some) - missing, 'foto o vídeo', 'fotos y vídeos')}."
    if missing:
        text += f" El ordenador que lleva la tele no tiene {count(missing, 'otra', 'otras')}."
    if len(some) < len(photos):
        text += f" Solo caben los {len(some)} primeros."
    tell(text, "Controlarla", lambda: ui.navigate.to("/salvapantallas"))
    return True


def queue_button(on_click: Callable) -> None:
    """Offer to put some photos in the queue of the television."""
    button("Poner en la cola de la tele", on_click, "main", "queue").props(
        'title="Saldrán en la tele una detrás de otra"'
    )


async def copy_out(lib: Library, title: str, photos: list[db.Photo]) -> None:
    """Copy some photos to a folder with that name."""
    try:
        folder = folders.place_for_copies(lib.con, folders.clean_name(title))
    except ValueError as error:
        tell(str(error))
        return
    tell(f"Copiando {count(len(photos), 'foto', 'fotos')}…")
    lib.exporting += 1  # nothing may close the program meanwhile
    try:
        failed = await run.io_bound(copy_photos, photos, folder, lib.media.away)
    finally:
        lib.exporting -= 1
    done = count(len(photos) - failed, "foto copiada", "fotos copiadas")
    text = f"{done} en {folder.name}."
    if failed:
        text += f" {count(failed, 'no se ha podido leer', 'no se han podido leer')}."
    tell(text, "Abrir carpeta", lambda: show_file(folder))


def back_up(lib: Library, title: str, photos: list[db.Photo]) -> None:
    """Go to copy only some photos to another disk."""
    lib.to_copy = title, [photo.id for photo in photos]
    ui.navigate.to("/copia?solo=1")


def photos_page(lib: Library, search: Search) -> None:
    """Find photos by choosing the people in them."""
    parts = lib.families()
    away = {person for family, _ in parts if family for person in family.away}
    everyone = sorted((p for _, some in parts for p in some), key=lambda p: p.id in away)
    known = {p.id: p for p in lib.people()}
    picked: list[int] = []
    doubts: list[db.Photo] = []  # those that may be of the feast
    show_filters = all_faces = False

    def show_text() -> None:
        # Not as a property: the page would write it again over what is being typed
        ui.run_javascript(
            f"document.querySelector('.finder input').value = {json.dumps(search.text)}"
        )

    def update(**changes) -> None:
        for name, value in changes.items():
            setattr(search, name, value)
        ui.run_javascript(f"history.replaceState(null, '', {json.dumps(search.address())})")
        show_text()
        picked.clear()
        content.refresh()

    def toggle(person: int) -> None:
        search.toggle(person)
        update()

    def toggle_family(some: list[int]) -> None:
        """Add everyone in a family, or take them out if they already were."""
        all_in = set(some) <= set(search.people)
        for person in some:
            if all_in or person not in search.people:
                search.toggle(person)
        update(match_any=not all_in or search.match_any)  # hardly ever are all of them together

    def toggle_filters() -> None:
        nonlocal show_filters
        show_filters = not show_filters
        content.refresh()

    def see_everyone() -> None:
        nonlocal all_faces
        all_faces = not all_faces
        content.refresh()

    def find() -> list[Found]:
        """Return the photos of the search, in one group or in one for each reason."""
        doubts.clear()
        photos = find_with(lib, search, doubts)
        if not search.text and not search.feast:  # with words, what fits best goes first
            photos = search.sort(photos)
        groups = lib.text.find(lib.con, search.text, photos) if search.text else [Found("", photos)]
        if search.feast and not search.text and doubts:
            groups.append(Found("Quizá también", doubts[:]))
        if search.piles:
            for group in groups:
                group.photos = db.group_copies(group.photos)
        return groups

    def in_doubt() -> list[db.Photo]:
        return [] if search.text else [photo for photo in doubts if in_years(photo)]

    def tell_feast(is_of_it: bool) -> None:
        """Take note of whether some photos are of the feast: the chosen ones, or all in doubt."""
        some = in_doubt()
        some = [photo for photo in some if photo.id in picked] or some
        feasts.tell(lib.con, search.feast, some, is_of_it)
        update()

        def undo() -> None:
            feasts.forget(lib.con, some)
            update()

        tell("Guardado. Tus fotos no se han cambiado.", "Deshacer", undo)

    def in_years(photo: db.Photo) -> bool:
        return not search.years or search.years[0] <= (photo.year or 0) <= search.years[1]

    async def look_for(text: str) -> None:
        found, text = split_people(
            text.strip(),
            {p.id: p.name for p in sorted(everyone, key=lambda p: -p.photos)},
        )
        feast, year, text = feasts.split(text)
        changes = {"feast": feast, "years": (year, year) if year else None} if feast else {}
        if text and not lib.text.ready:
            note = tell("Preparando la búsqueda. Solo tarda la primera vez.")
            try:
                await run.io_bound(lib.text.prepare)
            except OSError:
                tell("Para buscar por lo que se ve hace falta internet, solo la primera vez.")
            if not note.is_deleted:
                note.delete()
        who = [*search.people, *(i for i in found if i not in search.people)]
        update(text=text, people=who, **changes)

    with page(lib, "Fotos"):
        viewer = Viewer(lib, lambda: content.refresh())
        with ui.element("div").classes("head"):
            html("Fotos", "h1")
            with ui.element("div").classes("finder"):
                html(icon("search"))
                ui.element("input").classes("field").props(
                    'type=search aria-label="Buscar con palabras"'
                    ' placeholder="Busca: nieve, Nochebuena 2023, un nombre…"'
                ).on("search", lambda e: look_for(e.args), js_handler="(e) => emit(e.target.value)")
                button("Buscar con una foto", lambda: ui.navigate.to("/foto"), "only inside",
                       "camera")  # fmt: skip
        first_steps(lib)
        if search.text:
            show_text()

        @ui.refreshable
        def content() -> None:
            groups = find()
            photos = [p for group in groups for p in group.photos]
            shown = [p for p in photos if in_years(p)]
            years = Counter(p.year for p in photos if p.year)
            if everyone or search.people:
                choose_people(photos)
            if not searching_now():
                explain_start(bool(photos))
                best = choose_best(lib, photos)
                with ui.element("div").classes("results-row"):
                    if len(best) < len(photos):
                        switch(
                            {"Con personas": False, "Todas": True},
                            search.every,
                            lambda value: update(every=value),
                        )
                    if photos:
                        with ui.element("div").classes("row"):
                            order_menu()
                            filters_button()
                if show_filters:
                    filters("")
                with ui.element("div").classes("with-years" if len(years) > 1 else ""):
                    choose_years(years)
                    show(groups if search.every else [Found("", best)])
                selection(search.title(lib), shown)
                return
            who = search.names(lib) if search.people else ""
            names = search.title(lib)
            words = (
                ("vídeo", "vídeos") if search.kind in ("videos", "largos") else ("foto", "fotos")
            )
            with ui.element("div").classes("results-row"):
                with ui.element("div").classes("titled"):
                    html(escape(names), "h2")
                    html(count(len(shown), *words), "p").classes("mute")
                with ui.element("div").classes("row"):
                    if len(search.people) > 1:
                        switch(
                            {"Juntos": False, "Cualquiera": True},
                            search.match_any,
                            lambda value: update(match_any=value),
                        )
                    if not search.text:
                        order_menu()
                    filters_button()
                    if shown and lib.live:
                        queue_button(lambda: watch(shown))
                    if shown:
                        with menu("Más opciones"):
                            button("Copiar a una carpeta", lambda: copy_to(names, shown), "plain")
                            button("Copia de seguridad", lambda: back_up(lib, names, shown),
                                   "plain")  # fmt: skip
                            if any(p.lat is not None for p in shown) and not search.text:
                                there = search.address("/mapa")
                                button("Ver en el mapa", lambda: ui.navigate.to(there), "plain")
            if show_filters:
                filters(who)
            with ui.element("div").classes("with-years" if len(years) > 1 else ""):
                choose_years(years)
                with ui.element("div").classes("stack"):
                    chips()
                    if shown:
                        show(groups)
                        if some := in_doubt():
                            ask_feast(some)
                    else:
                        explain_nothing()
            selection(names, shown)

        def explain_start(any_photo: bool) -> None:
            """Say what is missing while there is nobody with a name."""
            if everyone:
                return
            there = '<a href="/personas?nombrar=1">Personas</a>'
            text = f"Para buscar a alguien, pon nombre a su cara en {there}."
            if not any_photo:
                text = "Todavía no hay fotos. Saldrán aquí en cuanto se encuentren en tus carpetas."
            elif lib.is_starting():
                text = f"Ya puedes verlas. Las caras irán saliendo en {there}, para que"
                text += " les pongas nombre."
            html(text, "p").classes("mute")

        def explain_nothing() -> None:
            """Say why nothing was found, and what to do."""
            if search.text and not lib.con.execute("SELECT 1 FROM looks LIMIT 1").fetchone():
                title = "Todavía no se puede buscar por lo que se ve"
                text = "Estará cuando acabe de mirar las fotos. Mientras, busca por nombre o por"
                text += " lugar."
            elif search.text:
                title = "No se ha encontrado nada parecido"
                text = "Solo se puede buscar con palabras entre lo que ya está procesado."
            elif search.filters:
                html("Ninguna foto cumple los filtros", "h2")
                button("Quitar los filtros", clear_filters)
                return
            else:
                title = "No salen juntos en ninguna foto"
                text = "Prueba con Cualquiera, o quita a alguien de la búsqueda."
            with ui.element("div").classes("stack tight"):
                html(title, "h2")
                html(text, "p").classes("mute")

        def ask_feast(some: list[db.Photo]) -> None:
            """Ask about what arrived just after, as its date is not that of the photo."""
            text = "Llegaron por WhatsApp uno o dos días después, y no se sabe de qué día son."
            with ui.element("div").classes("question"):
                with ui.element("div").classes("stack tight"):
                    html(f"¿Son de {feasts.write(search.feast)}?", "h2")
                    html(f"{text} Marca algunas, o contesta por todas.", "p").classes("mute")
                with ui.element("div").classes("row"):
                    many = "Sí, lo es" if len(some) == 1 else "Sí, lo son"
                    button(many, lambda: tell_feast(True), "main")
                    button("No", lambda: tell_feast(False))

        def follow() -> None:
            """Show the first photos as soon as they are found."""
            nonlocal empty
            if empty and db.has_photos(lib.con):
                empty = False
                content.refresh()

        def searching_now() -> bool:
            return not search.is_empty

        def order_menu() -> None:
            options = "".join(
                f'<option value="{key}"{" selected" if key == search.order else ""}>{text}</option>'
                for key, text in search.orders.items()
            )
            with ui.element("label").classes("order"):
                html(icon("order"))
                html(options, "select").props('aria-label="Orden"').on(
                    "change",
                    lambda e: update(order=e.args),
                    js_handler="(e) => emit(e.target.value)",
                )

        def filters_button() -> None:
            item = button("Filtros", toggle_filters, "only", "filter")
            item.props(f"aria-expanded={str(show_filters).lower()}")
            if search.filters:
                item.props(f"data-amount={search.filters}")

        def chips() -> None:
            """Show what is being filtered. Touching it takes it out."""
            used: list[tuple[str, dict]] = []
            if search.feast:
                used.append((feasts.write(search.feast), {"feast": ""}))
            if search.years:
                first, last = search.years
                used.append((f"{first} a {last}" if first < last else str(first), {"years": None}))
            if search.kind:
                used.append((f"Solo {KINDS[search.kind].lower()}", {"kind": ""}))
            if search.month:
                used.append((dates.MONTHS[search.month - 1].capitalize(), {"month": 0}))
            if search.alone:
                used.append(("Sin nadie más", {"alone": False}))
            if not search.piles:
                used.append(("Con las repetidas", {"piles": True}))
            for person, (low, high) in search.ages.items():
                left = {other: ages for other, ages in search.ages.items() if other != person}
                years = f"{low} a {high}" if low < high else str(low)
                used.append((f"{label(known[person].name)}, {years} años", {"ages": left}))
            if not used:
                return
            with ui.element("div").classes("chips"):
                for text, change in used:
                    chip = (
                        ui.element("button")
                        .classes("chip")
                        .props(f"title={quoted(f'Quitar: {text}')}")
                    )
                    chip.on("click", lambda _, change=change: update(**change))
                    with chip:
                        html(escape(text) + icon("close"), "span").classes("label")

        def clear_filters() -> None:
            update(alone=False, piles=True, ages={}, kind="", month=0)

        def choose_people(photos: list[db.Photo]) -> None:
            # With someone chosen, each count says how many photos would be left
            left = None
            if (search.people or search.text) and not search.match_any:
                left = db.together(lib.con, [p.id for p in photos])
            unnamed = [known[i] for i in search.people if not people.is_named(known[i].name)]

            def face_buttons(some: list[db.Person], kind: str) -> None:
                with ui.element("div").classes(kind):
                    for person in some:
                        face_button(person)

            def whole_button(ids: list[int], chosen: set[int]) -> None:
                """Choose everyone in a group at once, or nobody."""
                on = set(ids) <= chosen
                item = ui.element("button").classes("who on" if on else "who")
                item.props(f"aria-pressed={str(on).lower()}")
                item.on("click", lambda: toggle_family(ids))
                with item:
                    html(f'<span class="whole">{icon("select")}</span><b>Todos</b>')

            def face_button(person: db.Person) -> None:
                amount = person.photos if left is None else left.get(person.id, 0)
                on = person.id in search.people
                state = "on" if on else "" if amount and person.id not in away else "none"
                item = ui.element("button").classes(f"who {state}")
                item.props(f"aria-pressed={str(on).lower()}")
                item.on("click", lambda _, i=person.id: toggle(i))
                if people.is_named(person.name):
                    menu.add(item, person)
                with item:
                    html(
                        f'<img src="{face_url(person.cover)}" alt="">'
                        f"<b>{escape(label(person.name))}</b><small>{number(amount)}</small>"
                    )

            def move_done() -> None:
                nonlocal parts
                parts = lib.families()
                content.refresh()

            with ui.element("div").classes("stack"):
                menu = FamilyMenu(lib, move_done)
                if unnamed:
                    face_buttons(unnamed, "strip")
                if not any(family for family, _ in parts):
                    # The photos are what one comes for: with many people, not all of them are here
                    many = len(everyone) > FACES_SHOWN
                    out = [p for p in everyone[FACES_SHOWN:] if p.id in search.people]
                    face_buttons(everyone if all_faces else everyone[:FACES_SHOWN] + out, "strip")
                    if many:
                        text = f"Ver a todos ({number(len(everyone))})"
                        button("Ver a menos" if all_faces else text, see_everyone)
                    return
                chosen = set(search.people)
                folds = Folds(lib, "Fotos")
                for family, some in parts:
                    ids = [person.id for person in some if person.id not in away]
                    with folds.add(family.name if family else "Los demás", ids, chosen):
                        with ui.element("div").classes("strip"):
                            if family:
                                whole_button(ids, chosen)
                            for person in some:
                                face_button(person)
                picked_out = [person for person in everyone if person.id in chosen]
                if 0 < len(picked_out) <= FEW:
                    with folds.chosen():
                        for person in picked_out:
                            face_button(person)

        def filters(names: str) -> None:
            def option(text: str, value: bool, on_click: Callable) -> None:
                box = ui.element("button").classes("option-box").props(
                    f"role=checkbox aria-checked={str(value).lower()}"
                )  # fmt: skip
                box.on("click", on_click)
                with box:
                    html(f"<i></i>{escape(text)}", "span")

            def set_age(person: int, text: str) -> None:
                ages = read_ages(text)
                if ages:
                    update(ages={**search.ages, person: ages})
                elif text.strip():
                    tell("Escribe una edad, como 5, o dos, como 5-8.")
                else:
                    update(ages={p: a for p, a in search.ages.items() if p != person})

            with ui.element("div").classes("filters"):
                switch({"Todo": "", **{text: key for key, text in KINDS.items()}},
                       search.kind, lambda value: update(kind=value))  # fmt: skip
                months = "".join(
                    f'<option value="{i}"{" selected" if i == search.month else ""}>{text}</option>'
                    for i, text in enumerate(("Cualquier mes", *map(str.capitalize, dates.MONTHS)))
                )
                html(months, "select").classes("field").props('aria-label="Mes"').on(
                    "change",
                    lambda e: update(month=int(e.args)),
                    js_handler="(e) => emit(e.target.value)",
                )
                if search.where or list_house_folders(lib.con):
                    switch({"Todas": "", **{text: key for key, text in PLACES.items()}},
                           search.where, lambda value: update(where=value))  # fmt: skip
                if names:
                    option(
                        f"Solo {names}, sin nadie más",
                        search.alone,
                        lambda: update(alone=not search.alone),
                    )
                if not search.is_empty:
                    option(
                        "Agrupar las repetidas",
                        search.piles,
                        lambda: update(piles=not search.piles),
                    )
                for i in search.people:
                    person = known[i]
                    name = escape(label(person.name))
                    if not person.born:
                        html(f'<a href="/persona/{i}">Pon la fecha de nacimiento de {name}</a> '
                             "para buscar por edad", "span").classes("mute")  # fmt: skip
                        continue
                    with ui.element("label").classes("age"):
                        html(f"Edad de {name}", "span")
                        low, high = search.ages.get(i, ("", ""))
                        value = f"{low}-{high}" if low != high else low
                        text_field(
                            lambda text, i=i: set_age(i, text),
                            f'value="{value}" placeholder="5 o 5-8"',
                        )
            if search.alone:
                html("Sin nadie más solo se puede saber en las fotos ya procesadas.", "p").classes(
                    "mute"
                )

        def choose_years(totals: Counter[int]) -> None:
            if len(totals) < 2:
                return
            most = max(totals.values())
            first, last = search.years or (0, 0)
            step = 1 if max(totals) - min(totals) < 25 else 5  # they would be one over another
            bars = "".join(
                f'<button data-year="{y}" style="--n:{totals[y] / most:.3f}"'
                f' class="{"in" if first <= y <= last else ""}"'
                f' title="{y}: {count(totals[y], "foto", "fotos")}" aria-label="{y}"><i></i>'
                f"<span>{'&nbsp;' if y % step else y}</span></button>"
                for y in range(min(totals), max(totals) + 1)
            )
            html(bars).classes("years").props('title="Arrastra para elegir varios años"').on(
                "years",
                lambda e: update(years=tuple(e.args)),
                js_handler="(event) => emit(event.detail)",
            )

        def show(groups: list[Found]) -> None:
            sizes = db.stack_sizes(lib.con) if search.piles else {}
            sections: list[tuple[object, list[db.Photo]]] = []
            for group in groups:
                photos = [p for p in group.photos if in_years(p)]
                if group.reason:
                    sections += [(group.reason, photos)] if photos else []
                elif search.order in ("nuevas", *LONGEST):
                    sections += [(search.orders.get(search.order, ""), photos)]
                else:
                    key = month_of if search.is_empty else lambda p: p.year
                    sections += [(name, list(some)) for name, some in groupby(photos, key=key)]
            shown = [p.id for _, photos in sections for p in photos]
            moments = {i: second for group in groups for i, second in group.moments.items()}
            off = off_television.find(lib.con)
            tiles(
                [(title, [photo_tile(lib, p, sizes.get(p.stack, 1), p.id in off) for p in photos])
                 for title, photos in sections],
                "photos",
                lambda e: clicked(e.args, shown, moments),
                always=False,
                keys={"t": take_off, "v": to_trip},
            )  # fmt: skip

        async def clicked(args: dict, shown: list[int], moments: dict[int, float]) -> None:
            if "open" in args:
                if len(search.people) == 1:
                    moments = {**when_seen(search.people[0]), **moments}
                await viewer.open(shown, args["open"], moments)
            else:
                picked[:] = args["selected"]
                selection.refresh()

        def when_seen(person: int) -> dict[int, float]:
            return {f[1]: f[5] for f in db.faces_of(lib.con, person) if f[5] is not None}

        @ui.refreshable
        def selection(names: str, shown: list[db.Photo]) -> None:
            if picked:
                chosen = [p for p in shown if p.id in set(picked)]
                with ui.element("div").classes("bar"):
                    html(count(len(picked), "foto elegida", "fotos elegidas"), "span")
                    if lib.live:
                        queue_button(lambda: watch(chosen))
                    button("Pasar a un viaje", lambda: to_trip(list(picked)), "wide-only")
                    with menu("Más opciones"):
                        button("Pasar a un viaje", lambda: to_trip(list(picked)), "plain")
                        button("Copiar a una carpeta", lambda: copy_to(names, chosen), "plain")
                        if lib.saver:
                            text = off_television.text(lib, picked)
                            button(text, lambda: take_off(list(picked)), "plain")
                    button("Cancelar", unselect, "only", "close")

        def unselect() -> None:
            picked.clear()
            ui.run_javascript("clearTiles()")
            selection.refresh()

        async def take_off(photos: list[int]) -> None:
            await off_television.turn(lib, photos)
            unselect()

        async def to_trip(photos: list[int]) -> None:
            await trip_move.move(lib, photos, lambda key: unselect())

        async def watch(photos: list[db.Photo]) -> None:
            if await watch_photos(lib, photos):
                unselect()

        async def copy_to(names: str, photos: list[db.Photo]) -> None:
            named = search.people or search.text  # otherwise the years are already in the title
            title = names + (" {}-{}".format(*search.years) if named and search.years else "")
            await copy_out(lib, title, photos)
            unselect()

        content()
        empty = search.is_empty and not db.has_photos(lib.con)
        if empty:
            ui.timer(2, follow)


# It works in the window: see app.js
FILTER = (
    '<input class="field saver-find" type="search" data-filter placeholder="Busca a alguien"'
    ' aria-label="Busca a alguien" autocomplete="off" spellcheck="false">'
)


WHY = (
    "Escribe quién es cada cara. Con los nombres buscas a cualquiera y eliges quién sale en la"
    " tele. Basta con los de casa y los que más veis."
)
MISSING = (
    "<summary>¿Falta alguien?</summary><p>Busca en Fotos a otra persona que salga con ella, abre"
    " una foto en la que estén juntas y toca su cara para ponerle nombre. En menos de un minuto,"
    " Facefinder la busca en todas las demás.</p>"
)


NOT_A_NAME = "Así se llaman los que aún no tienen nombre. Escribe otro."
ENOUGH_NOES = 6  # after these in a row, the rest will not be either


def people_page(lib: Library, limit: int, naming: bool | None = None) -> None:
    """Show everyone, and let the user name the groups found: each thing in its part."""
    show_hidden = show_few = False
    skipped: set[tuple[int, int]] = set()
    wanted: set[int] = set()  # those who are of interest, although they go with others who are not
    seen = lib.work.recognitions
    editing: families.Family | None = None
    old_name = ""  # of the family being changed

    def more() -> None:
        nonlocal limit
        limit += GROUPS_SHOWN
        groups.refresh()
        # In the address, so that they are still there when coming back
        ui.run_javascript(f"history.replaceState(null, '', '/personas?nombrar=1&hasta={limit}')")

    def toggle_hidden() -> None:
        nonlocal show_hidden
        show_hidden = not show_hidden
        hidden.refresh()

    with page(lib, "Personas"):

        def find_unnamed() -> tuple[list[db.Person], list[db.Person]]:
            """Return those that are worth a name, and those who are in few photos."""
            unnamed = [p for p in lib.people() if not people.is_named(p.name) and not p.hidden]
            enough = max(2, min(WORTH_NAMING, lib.work.counts[db.DONE] // 500))
            few = [p for p in unnamed if p.photos < enough]
            return [p for p in unnamed if p.photos >= enough], few

        @ui.refreshable
        def known() -> None:
            parts = lib.families()
            if editing is not None:
                edit_family([part for part in parts
                             if editing.home or not (part[0] and part[0].home)])  # fmt: skip
                return
            any_named = is_anyone_named()
            waiting = len(find_unnamed()[0])
            with ui.element("div").classes("head"):
                html("Personas", "h1")
                if any_named:
                    some = number(waiting) if waiting else ""
                    switch({"Con nombre": False, "Por nombrar": True}, naming, turn, some)
                if any_named and not naming:
                    html(FILTER)
                    ui.element("span").classes("push")
                    groups_menu(parts)
            if not any_named:
                html(WHY, "p").classes("mute")
            if naming or not any_named:
                return
            with ui.element("div").classes("stack wide"):
                family_menu = FamilyMenu(
                    lib, known.refresh, lambda i: change_family(families.Family("", [i]))
                )
                if not any(family for family, _ in parts):
                    cards(parts[0][1], [], family_menu)
                    return
                with ui.element("div").classes("people-grid"):
                    for family, some in parts:
                        one_group(family, some, family_menu)

        def one_group(
            family: families.Family | None, some: list[db.Person], menu: FamilyMenu
        ) -> None:
            with ui.element("section"):
                with ui.element("div").classes("top-row"):
                    html(escape(family.name if family else "Los demás"), "h2")
                    html(number(len(some)), "span").classes("mute")
                    if family:
                        button(f"Cambiar el grupo {family.name}", lambda: change_family(family),
                               "plain only", "edit")  # fmt: skip
                cards(some, family.away if family else [], menu)

        def is_anyone_named() -> bool:
            return any(people.is_named(p.name) and not p.hidden for p in lib.people())

        def turn(value: bool) -> None:
            nonlocal naming
            naming = value
            ui.run_javascript(
                f"history.replaceState(null, '', '/personas?nombrar={int(naming)}'); scrollTo(0, 0)"
            )
            update()

        def groups_menu(parts: list[tuple[families.Family | None, list[db.Person]]]) -> None:
            with menu("Grupos"):
                if not any(family and family.home for family, _ in parts):
                    home = families.Family(families.HOME, [], home=True)
                    button("Elegir a los de casa", lambda: change_family(home), "plain")
                new = families.Family("", [])
                button("Nuevo grupo", lambda: change_family(new), "plain")
                if len([1 for family, _ in parts if family and not family.home]) > 1:
                    button("Ordenar los grupos", order_families, "plain")
                html("Para cambiar a alguien de grupo, pulsa su cara con el botón derecho.",
                     "p").classes("mute")  # fmt: skip

        def order_families() -> None:
            """Choose which groups are shown before. Those of the house are always the first."""

            @ui.refreshable
            def rows() -> None:
                names = [f.name for f in families.list_families(lib.con) if not f.home]
                for i, name in enumerate(names):
                    with ui.element("div").classes("row ordering"):
                        html(escape(name), "b")
                        for text, arrow, by in (("Subir", "up", -1), ("Bajar", "down", 1)):
                            if 0 <= i + by < len(names):
                                button(f"{text} {name}", lambda a=name, b=names[i + by]: go(a, b),
                                       "only", arrow)  # fmt: skip
                            else:
                                ui.element("span").classes("gap")

            def go(name: str, other: str) -> None:
                families.swap(lib.con, name, other)
                rows.refresh()

            with ui.dialog(value=True) as dialog, ui.element("div").classes("ask"):
                html("Ordenar los grupos" + info(
                    "Así salen en Fotos, en Personas y en el salvapantallas. Los de casa van"
                    " siempre los primeros."
                ), "h2")  # fmt: skip
                with ui.element("div"):
                    rows()
                with ui.element("div").classes("row end"):
                    button("Listo", dialog.close, "main")
            dialog.on("hide", lambda: (drop(dialog), known.refresh()))

        def change_family(family: families.Family | None) -> None:
            nonlocal editing, old_name
            editing = copy.deepcopy(family)  # it may not be saved
            old_name = family.name if family and family.people else ""
            update()

        def edit_family(parts: list[tuple[families.Family | None, list[db.Person]]]) -> None:
            """Choose who is in a family, and how it is called."""

            def rename(text: str) -> None:
                editing.name = text.strip()

            def save() -> None:
                taken = [f.name for f in families.list_families(lib.con) if f.name != old_name]
                if not editing.name or editing.name in taken or not editing.people:
                    problem = (
                        "Ese nombre ya existe."
                        if editing.name in taken
                        else ("Escribe un nombre y toca a las personas.")
                    )
                    tell(problem)
                    return
                families.save_family(lib.con, old_name, editing)
                name = editing.name
                change_family(None)
                tell(f"{name}: guardado.")

            def remove() -> None:
                before = next(f for f in families.list_families(lib.con) if f.name == old_name)
                families.save_family(lib.con, old_name, families.Family(old_name, []))
                change_family(None)

                def undo() -> None:
                    families.save_family(lib.con, "", before)
                    update()

                tell(f"Ya no hay un grupo {before.name}. Las personas siguen.", "Deshacer", undo)

            def choose(person: db.Person, item: ui.element) -> None:
                """In the family, in it but not chosen with the others, and out of it."""
                i = person.id
                if i not in editing.people:
                    editing.people.append(i)
                elif i not in editing.away and not editing.home:
                    editing.away.append(i)
                else:
                    editing.people.remove(i)
                    editing.away = [other for other in editing.away if other != i]
                item.classes(remove="on gone", add=state(i))

            def state(i: int) -> str:
                return "gone" if i in editing.away else "on" if i in editing.people else ""

            title = "Cambiar el grupo" if old_name else "Nuevo grupo"
            html(escape(editing.name) if editing.home else title, "h1")
            text = (
                "Toca a los que viven en casa. Salen los primeros y no van en otros grupos."
                if editing.home
                else "Toca a quienes forman parte."
            )
            html(text, "p").classes("mute")
            with ui.element("div").classes("row"):
                hint = "Primos de Burgos, amigos del cole…"
                text_field(rename, f'placeholder="{hint}" aria-label="Nombre" maxlength=40',
                           editing.name).classes("name-of-group")  # fmt: skip
                button("Guardar", save, "main")
                button("Cancelar", lambda: change_family(None), "plain")
                if old_name and not editing.home:
                    button("Eliminar", remove, "plain bad")

            def choices(some: list[db.Person]) -> None:
                with ui.element("div").classes("known choosing"):
                    for person in some:
                        item = card(person)
                        item.classes(state(person.id))
                        item.on("click", lambda person=person, item=item: choose(person, item))

            inside = set(editing.people)
            members = [person for _, some in parts for person in some if person.id in inside]
            if members:
                choices(members)
                if not editing.home:
                    html("Si tocas dos veces a alguien, sigue en el grupo pero no sale con él en"
                         " el salvapantallas.", "p").classes("mute")  # fmt: skip
                html("Añadir a alguien", "h2")
            html(FILTER)
            if not lib.opened.get("Grupo"):  # with nobody in sight, there is nothing to touch
                lib.opened["Grupo"] = parts[-1][0].name if parts[-1][0] else "Los demás"
            folds = Folds(lib, "Grupo")
            for family, some in parts:
                others = [person for person in some if person.id not in inside]
                if others:
                    name = family.name if family else "Los demás"
                    with folds.add(name, [person.id for person in others]):
                        choices(others)

        def cards(some: list[db.Person], away: list[int], menu: FamilyMenu) -> None:
            with ui.element("div").classes("known"):
                for person in some:
                    item = card(person).classes("faint" if person.id in away else "")
                    item.on("click", lambda person=person: ui.navigate.to(f"/persona/{person.id}"))
                    menu.add(item, person)

        def card(person: db.Person) -> ui.element:
            item = ui.element("button")
            with item:
                html(
                    f'<img src="{face_url(person.cover)}" loading="lazy" alt="">'
                    f"<b>{escape(label(person.name))}</b>"
                    f"<small>{count(person.photos, 'foto', 'fotos')}</small>"
                )
            return item

        @ui.refreshable
        def question() -> None:
            """Ask about one pair at a time, the most likely first."""
            if not is_naming():
                return
            everyone = {p.id: p for p in lib.people()}
            pair = next_pair(lib.con, skipped)
            if not pair or not everyone.keys() >= set(pair):
                return
            source, target = (everyone[i] for i in pair)
            named = people.is_named(target.name)
            with ui.element("div").classes("question"):
                html(f"¿Es {escape(target.name)}?" if named else "¿Son la misma persona?", "h2")
                with ui.element("div").classes("pair"):
                    for person in (source, target):
                        link = f'<a href="/persona/{person.id}" title="Ver sus caras">'
                        html(f"{link}{samples(person)}</a>").classes("samples")
                with ui.element("div").classes("row"):
                    button(f"Sí, es {target.name}" if named else "Sí, unir",
                           lambda: same(source, target), "main")  # fmt: skip
                    button("No", lambda: apart(source, target))
                    button("No lo sé", lambda: skip(pair), "plain")

        def same(source: db.Person, target: db.Person) -> None:
            tell_change(lib, "Unidos.", people.merge(lib.con, source.id, target.id))
            for part in (question, known, groups, classmates):
                part.refresh()

        def apart(source: db.Person, target: db.Person) -> None:
            tell_change(
                lib, "Son personas distintas.", people.tell_apart(lib.con, source.id, target.id)
            )
            question.refresh()

        def skip(pair: tuple[int, int]) -> None:
            skipped.add(pair)
            question.refresh()

        def samples(person: db.Person) -> str:
            return "".join(
                f'<img src="{face_url(face)}" loading="lazy" alt="">'
                for face in db.ages_of(lib.con, person.id)
            )

        @ui.refreshable
        def groups() -> None:
            if not is_naming():
                return
            unnamed, few = find_unnamed()
            unnamed += few if show_few else []
            company = db.in_company(lib.con)
            unnamed.sort(key=lambda p: -p.photos - company.get(p.id, 0))
            names = [p.name for p in lib.people() if people.is_named(p.name)]
            html("".join(f'<option value="{escape(n)}">' for n in names), "datalist").props(
                "id=names"
            )
            if not unnamed and lib.is_starting():
                html("Todavía se están mirando tus fotos", "h2")
                html("Las caras irán saliendo aquí.", "p").classes("mute")
                return
            if not lib.people():
                html("No se ha encontrado ninguna cara", "h2")
                html("Saldrán aquí cuando haya fotos con personas.", "p").classes("mute")
                return
            if not unnamed:
                html("No queda nadie importante por nombrar" if few else
                     "No queda nadie por nombrar", "h2")  # fmt: skip
                if few:
                    offer(few)
                return
            left = {person.id for person in unnamed}

            @ui.refreshable
            def title() -> None:
                here = [p for p in lib.people() if p.id in left and not p.hidden]
                here = [p for p in here if not people.is_named(p.name)]
                html(f"{count(len(here), 'persona', 'personas')} por nombrar{info(text)}", "h2")

            share = db.share_named(lib.con)
            text = (
                "No hace falta nombrarlas todas. Los primeros son los que más salen con vuestra"
                " gente. Si escribes un nombre que ya existe, se unen."
            )
            if share:
                text += f" El {share * 100:.0f} % de las fotos ya tiene a alguien con nombre."
            with ui.element("div").classes("stack tight"):
                title()
                html("Empieza por los primeros, que son los que más salen.", "p").classes("mute")
            with ui.element("div").classes("groups"):
                for person in unnamed[:limit]:
                    group(person, title.refresh)
            if len(unnamed) > limit:
                button("Ver más", more)
            elif few and not show_few:
                offer(few)

        def offer(few: list[db.Person]) -> None:
            """Say that there is no need to go on, and let the user do it."""
            text = "Los demás salen en pocas fotos: no hace falta ponerles nombre."
            html(text, "p").classes("mute")
            button(f"Ver a los que salen poco ({number(len(few))})", see_few)

        def see_few() -> None:
            nonlocal show_few
            show_few = True
            groups.refresh()

        def group(person: db.Person, done: Callable[[], None]) -> None:
            with ui.element("div").classes("group") as box:
                pictures = (
                    ui.element("button").classes("samples whole").props('title="Ver sus caras"')
                )
                pictures.on("click", lambda: ui.navigate.to(f"/persona/{person.id}"))
                with pictures:
                    html(samples(person)).classes("samples")
                text_field(
                    lambda text: name(person, text, box, done),
                    'placeholder="¿Quién es?" aria-label="¿Quién es?" list=names maxlength=60',
                )
                with ui.element("div").classes("foot"):
                    html(count(person.photos, "foto", "fotos"), "span").classes("mute")
                    button("No me interesa", lambda: put_away(person, box, done), "plain quiet")

        def name(person: db.Person, text: str, box: ui.element, done: Callable[[], None]) -> None:
            text = text.strip()
            if text and not people.is_named(text):
                tell(NOT_A_NAME)
            elif text and not box.is_deleted:
                change = people.rename(lib.con, person.id, text)
                joined = change.person != person.id
                known.refresh()
                tell_change(lib, f"Unido a {text}." if joined else f"Guardado como {text}.", change)
                drop(box)
                done()

        def put_away(person: db.Person, box: ui.element, done: Callable[[], None]) -> None:
            tell_change(
                lib, "No se volverá a preguntar por esta persona.", people.hide(lib.con, person.id)
            )
            hidden.refresh()
            classmates.refresh()
            drop(box)
            done()

        @ui.refreshable
        def classmates() -> None:
            """Offer to put away at once those who go with others of no interest."""
            if not is_naming():
                return
            here = {p.id: p for p in lib.people()}
            some = [i for i in db.of_no_interest(lib.con) if i in here and i not in wanted][:24]
            if len(some) < 3:
                return
            with ui.element("div").classes("question"):
                html("¿Tampoco te interesan?", "h2")
                html("Salen con gente que has quitado. Toca a quien sí te interese.", "p").classes(
                    "mute"
                )
                with ui.element("div").classes("strip"):
                    for person in some:
                        item = ui.element("button").classes("who on")
                        photos = count(here[person].photos, "foto", "fotos")
                        with item:
                            html(
                                f'<img src="{face_url(here[person].cover)}" alt="Quitar">'
                                f"<small>{photos}</small>"
                            )
                        item.on("click", lambda _, person=person: keep(person))
                button("No me interesa ninguno", lambda: put_all_away(some), "main")

        def keep(person: int) -> None:
            wanted.add(person)
            classmates.refresh()

        def put_all_away(some: list[int]) -> None:
            for person in some:
                people.hide(lib.con, person)
            lib.was_corrected()

            def undo() -> None:
                for person in some:
                    people.hide(lib.con, person, hidden=False)
                update()

            update()
            tell(f"{count(len(some), 'persona quitada', 'personas quitadas')}.", "Deshacer", undo)

        def is_naming() -> bool:
            return editing is None and (naming or not is_anyone_named())

        def update() -> None:
            for part in (known, question, classmates, groups, hidden):
                part.refresh()

        async def follow() -> None:
            """Show what has been recognised meanwhile, unless the user is writing."""
            nonlocal seen
            now = lib.work.recognitions
            if now == seen or lib.work.state == "recognising" or editing is not None:
                return
            writing = "document.activeElement.matches('input') && document.activeElement.value"
            if not await ui.run_javascript(f"Boolean({writing})", timeout=3):
                seen = now
                update()

        @ui.refreshable
        def hidden() -> None:
            if editing is not None:
                return
            if naming and is_anyone_named():  # else there is nobody yet
                html(MISSING, "details").classes("tip")
            away = [p for p in lib.people() if p.hidden]
            if away:
                verb = "Dejar de ver" if show_hidden else "Ver"
                button(f"{verb} los ocultos ({len(away)})", toggle_hidden, "", "eye-off")
            if show_hidden:
                with ui.element("div").classes("known"):
                    for person in away:
                        card(person).on(
                            "click", lambda person=person: ui.navigate.to(f"/persona/{person.id}")
                        )

        if naming is None:  # to begin with, giving names is what there is to do
            named = sum(people.is_named(person.name) for person in lib.people())
            naming = named < ENOUGH and bool(find_unnamed()[0])
        with ui.element("div").classes("stack wide"):
            known()
            question()
            classmates()
            groups()
            hidden()
        ui.timer(3, follow)


def _find_candidates(database: Path, person: int) -> list[Candidate]:
    con = db.connect(database)  # one of its own, as it works in another thread
    try:
        return candidates(con, person)
    finally:
        con.close()


def person_page(lib: Library, person: int) -> None:
    """Show all the faces of a person, to correct them."""
    everyone = {p.id: p for p in lib.people()}
    who = everyone.get(person)
    picked: list[int] = []
    doubtful = False
    with page(lib, ""):
        if who is None:
            with ui.element("div").classes("stack"):
                html("Esta persona ya no existe", "h1")
                button("Ir a Personas", lambda: ui.navigate.to("/personas"), "main")
            return
        viewer = Viewer(lib, ui.navigate.reload)
        named = people.is_named(who.name)
        if lib.joined:  # from the page of the other one, that does not exist any more
            tell_change(lib, *lib.joined)
            lib.joined = None

        def rename(text: str) -> None:
            text = text.strip()
            if text and not people.is_named(text):
                tell(NOT_A_NAME)
            elif text and text != who.name:
                change = people.rename(lib.con, person, text)
                lib.was_corrected()
                if change.person != person:
                    lib.joined = f"Unido a {everyone[change.person].name}.", change
                    ui.navigate.to(f"/persona/{change.person}")
                elif not named:
                    ui.navigate.reload()
                else:
                    who.name = text
                    tell("Guardado.")

        async def join() -> None:
            name = await ask_person(lib, f"¿Con quién unir a {label(who.name)}?", person)
            target = next((p for p in everyone.values() if p.name == name), None)
            if target:
                change = people.merge(lib.con, person, target.id)
                lib.joined = f"Unido a {label(target.name)}.", change
                ui.navigate.to(f"/persona/{target.id}")
            elif name:
                rename(name)

        def hide() -> None:
            tell_change(
                lib,
                "Ya no está oculto." if who.hidden else f"{label(who.name)} está oculto.",
                people.hide(lib.con, person, not who.hidden),
            )
            who.hidden = not who.hidden
            actions.refresh()

        with ui.dialog() as box:
            family_menu = FamilyMenu(lib, lambda: None, box=box)

        @ui.refreshable
        def actions() -> None:
            if named:
                button("Ver sus fotos", lambda: ui.navigate.to(f"/?p={person}"), "main")
            else:
                button("Es alguien que ya tiene nombre", join, "main")
            with menu("Más opciones"):
                if named:
                    button("Es la misma persona que…", join, "plain")
                if named and families.list_families(lib.con):
                    button("Cambiar de grupo", lambda: family_menu.open(who), "plain")
                button("Dejar de ocultar" if who.hidden else "Ocultar", hide, "plain")

        async def choose_cover() -> None:
            with ui.dialog() as dialog, ui.element("div").classes("ask wide"):
                html("Elige la portada", "h2")
                with ui.element("div").classes("portraits"):
                    for face in db.portraits(lib.con, person, 60):
                        with ui.element("button").props('aria-label="Usar esta cara"') as option:
                            option.on("click", lambda _, face=face: dialog.submit(face))
                            html(f'<img src="{face_url(face)}" loading="lazy" alt="">')
            face = await dialog
            drop(dialog)
            if face:
                people.set_cover(lib.con, person, face)
                ui.navigate.reload()

        @ui.refreshable
        def amount() -> None:
            photos = {face[1] for face in db.faces_of(lib.con, person)}
            html(count(len(photos), "foto", "fotos"), "span").classes("mute")

        @ui.refreshable
        def birthday() -> None:
            text = f"Nació {dates.write(who.born)}" if who.born else "Añadir fecha de nacimiento"
            button(text, ask_birthday, "plain quiet")

        async def ask_birthday() -> None:
            with ui.dialog() as dialog, ui.element("div").classes("ask"):
                html(f"¿Cuándo nació {escape(who.name)}?", "h2")
                value = "/".join(reversed(who.born.split("-"))) if who.born else ""
                entry = text_field(
                    lambda text: None, f'value="{value}" placeholder="20/02/2005" autofocus'
                )
                html("Si no sabes el día, escribe solo el año.", "p").classes("mute")
                problem = html("", "p").props("role=alert")

                def save(text: str) -> None:
                    text = text.strip()
                    if text and not dates.parse(text):
                        problem.set_content("Escribe una fecha como 20/02/2005, o solo el año.")
                    else:
                        dialog.submit(text)

                entry.on("keydown.enter", lambda e: save(e.args), js_handler=WRITTEN)
                end_row(dialog, "Guardar", save, WRITTEN)
            text = await dialog
            drop(dialog)
            if text is None:
                return
            born = dates.parse(text)
            people.set_born(lib.con, person, born)
            who.born = born
            birthday.refresh()

        whole = ui.element("div").classes("person")
        with whole, ui.element("header").classes("about-one"):
            with (
                ui.element("button").classes("portrait").props('title="Cambiar la portada"') as face
            ):
                face.on("click", choose_cover)
                html(f'<img src="{face_url(who.cover)}" alt="Portada"><span>Cambiar</span>')
            with ui.element("div"):
                html(escape(who.name) if named else "Persona sin nombre", "h1").classes("only-read")
                text_field(
                    rename,
                    'placeholder="¿Quién es?" aria-label="Nombre" maxlength=60',
                    who.name if named else "",
                ).classes("title-field", remove="field")
                with ui.element("div").classes("person-facts"):
                    amount()
                    if named:
                        birthday()
            with ui.element("div").classes("row"):
                actions()

        def life(faces: list[tuple]) -> None:
            """Show one face per year: they grow up from left to right."""
            best = {}
            for face, _, year, *_ in faces:
                best.setdefault(year, face)
            if len(best) > 2:
                html(
                    "".join(
                        f'<a href="#y{y}"><img src="{face_url(best[y])}" alt="">{y}</a>'
                        for y in sorted(y for y in best if y)
                    )
                ).classes("life")

        def set_doubtful(value: bool) -> None:
            nonlocal doubtful
            doubtful = value
            picked.clear()  # they are drawn again without their marks
            selection.refresh()
            grid.refresh()

        @ui.refreshable
        def grid() -> None:
            faces = db.faces_of(lib.con, person)
            if not doubtful:
                life(faces)
            with ui.element("div").classes("row"):
                html(f"Toca las caras que no sean de {escape(who.name)}." if named
                     else "Toca las caras que sean de otra persona.", "p")  # fmt: skip
                ui.element("span").classes("push")
                switch({"Por año": False, "Las dudosas primero": True}, doubtful, set_doubtful)

            def cells(group) -> list[str]:
                see = '<span class="open" data-open>Ver foto</span>'
                return [tile(f[0], face_url(f[0]), f[4], see) for f in group]

            photo_of = {f[0]: f[1] for f in faces}
            if doubtful:
                unsure = sorted((f for f in faces if f[3] is not None), key=lambda f: f[3])
                sections = [("Menos parecidas primero", cells(unsure))]
                if not unsure:
                    sections = [("Procesa las fotos para poder ordenarlas por parecido", [])]
            else:
                by_year = sorted(faces, key=lambda f: (-(f[2] or 0), f[4]))
                sections = [(y, cells(g)) for y, g in groupby(by_year, key=lambda f: f[2])]
            tiles(sections, "faces", lambda e: clicked(e.args, photo_of), always=True)

        async def clicked(args: dict, photo_of: dict[int, int]) -> None:
            if "open" in args:
                photos = list(dict.fromkeys(photo_of.values()))
                moments = {f[1]: f[5] for f in db.faces_of(lib.con, person) if f[5] is not None}
                await viewer.open(photos, photo_of[args["open"]], moments)
            else:
                picked[:] = args["selected"]
                selection.refresh()

        def after(text: str, change: people.Change) -> None:
            picked.clear()
            tell_change(lib, text, change)
            amount.refresh()
            grid.refresh()
            selection.refresh()

        async def move() -> None:
            amount = count(len(picked), "esta cara", "estas caras").partition(" ")[2]
            name = await ask_person(
                lib, f"¿De quién {'es' if len(picked) == 1 else 'son'} {amount}?", person
            )
            if name:
                total = count(len(picked), "cara movida", "caras movidas")
                after(f"{total} a {name}.", people.move(lib.con, picked, name))

        def separate() -> None:
            total = count(len(picked), "cara separada", "caras separadas")
            after(f"{total} como otra persona sin nombre.", people.separate(lib.con, picked))

        def remove() -> None:
            total = count(len(picked), "cara quitada", "caras quitadas")
            after(f"{total}.", people.remove(lib.con, person, picked))

        def cover() -> None:
            people.set_cover(lib.con, person, picked[0])
            ui.navigate.reload()

        def unselect() -> None:
            picked.clear()
            ui.run_javascript("clearTiles()")
            selection.refresh()

        @ui.refreshable
        def selection() -> None:
            if picked:
                with ui.element("div").classes("bar"):
                    html(count(len(picked), "cara elegida", "caras elegidas"), "span")
                    button("Es otra persona…", move)
                    button(f"No es {who.name}" if named else "Quitar", remove)
                    with menu("Más opciones"):
                        button("Separar en alguien nuevo", separate, "plain")
                        if len(picked) == 1:
                            button("Usar de portada", cover, "plain")
                    button("Cancelar", unselect, "only", "close")

        waiting: list[Candidate] = []
        noes = 0  # in a row
        searching = searched = False

        async def look_for_more() -> None:
            nonlocal searching, searched, noes
            searching, noes = True, 0
            more.refresh()
            with ui.context.client:
                found = await run.io_bound(_find_candidates, lib.database, person)
                waiting[:] = found
                searching, searched = False, True
                more.refresh()

        def answer(one: Candidate, yes: bool) -> None:
            nonlocal noes
            waiting.remove(one)
            noes = 0 if yes else noes + 1
            if one.group and yes:
                people.merge(lib.con, one.group, person)
            elif one.group:
                people.tell_apart(lib.con, one.group, person)
            elif yes:
                people.move(lib.con, one.faces, who.name)
            else:
                people.refuse(lib.con, person, one.faces)
            lib.was_corrected()
            more.refresh()

        @ui.refreshable
        def more() -> None:
            """Ask about the faces without a name that look most like this person."""
            html(f"¿Hay más fotos de {escape(who.name)}?", "h2")
            if searching:
                html("Buscando las caras que más se parecen…", "p").classes("mute")
                return
            if not searched:
                html("Búscalas si crees que faltan.", "p").classes("mute")
                button("Buscar", look_for_more, "", "search")
                return
            if not waiting:
                html("No queda ninguna que se le parezca.", "p").classes("mute")
                return
            text = "Primero las que más se parecen."
            if noes >= ENOUGH_NOES:
                text = "Llevas varias que no. Puedes parar aquí: las que quedan se parecen menos."
            html(text, "p").classes("mute")
            with ui.element("div").classes("groups"):
                for one in waiting[:8]:
                    with ui.element("div").classes("group"):
                        html(
                            "".join(f'<img src="{face_url(f)}" alt="">' for f in one.faces)
                        ).classes("samples")
                        with ui.element("div").classes("row"):
                            button("Sí", lambda one=one: answer(one, True), "main")
                            button("No", lambda one=one: answer(one, False))

        with whole, ui.element("div").classes("stack sections"):
            with ui.element("div").classes("stack wide"):
                grid()
            if named and not who.hidden:
                with ui.element("div").classes("stack"):
                    more()
        selection()


async def choose_folder(lib: Library, path: Path | None = None) -> None:
    """Add a folder, asking for it if it is not said, and start with its photos."""
    path = path or await ask_folder()
    if not path:
        return
    try:
        folders.add_folder(lib.con, path)
    except ValueError as error:
        tell(str(error))
        return
    lib.work.use_new_folder()
    ui.navigate.to("/procesar")


def welcome_page(lib: Library, here: str) -> None:
    """Show how to begin, in any page, while there is no folder with photos."""
    chosen: list[Path] = []  # nothing begins until the user has said all of them

    @ui.refreshable
    def places() -> None:
        if not chosen:
            html("Encuentra a cualquiera en tus fotos", "h1")
            html("Todo se queda en este ordenador. Tus fotos no se tocan.", "p").classes("mute")
            with ui.element("div").classes("row"):
                button("Elegir carpetas con fotos", add, "main")
                button(
                    "Recuperar una copia de seguridad", lambda: ui.navigate.to("/copia"), "plain"
                )
            copies = [disk.name for disk in lib.externals if disk.here and disk.copy]
            if copies:
                with ui.element("div").classes("place"):
                    html(f"<b>Hay una copia de seguridad en {escape(copies[0])}</b>"
                         "<small>Vuelven las fotos con sus nombres</small>")  # fmt: skip
                    button("Recuperarla", lambda: ui.navigate.to("/copia"))
            return
        html("¿Tienes fotos en algún otro sitio?", "h1")
        html("Otra carpeta, un disco o un USB. También puedes hacerlo luego.", "p").classes("mute")
        with ui.element("div").classes("chosen"):
            for path in chosen:
                with ui.element("div").classes("place"):
                    # A whole disk has no name, only its letter
                    html(
                        f"<b>{escape(path.name or str(path))}</b><small>{escape(str(path))}</small>"
                    )
                    button("Quitar", lambda path=path: remove(path), "plain")
        with ui.element("div").classes("row"):
            button("Añadir otra", add)
            button("No hay más, seguir" if others() else "No hay más, empezar", begin, "main")
        if sys.platform == "win32" and not others():
            on_with_computer()

    def others() -> list[Computer]:
        return list(lib.nearby.computers.values()) if lib.nearby else []

    def on_with_computer() -> None:
        """Say that it opens with the computer, where it can be changed."""
        with ui.element("label").classes("small-choice"):
            box = ui.element("input").props("type=checkbox" + (" checked" if with_it else ""))
            box.on(
                "change", lambda e: choose_boot(e.args), js_handler="(e) => emit(e.target.checked)"
            )
            html("Abrirse al encender el ordenador, para que la tele tenga fotos", "span")

    def choose_boot(on: bool) -> None:
        nonlocal with_it
        with_it = on

    @ui.refreshable
    def share_first() -> None:
        """Offer what other computers know, before processing the same photos again."""
        if code:
            html("Acéptalo en el otro ordenador", "h1")
            html(f"Sale un aviso en una esquina, con el número {code}.", "p").classes("mute")
            return
        html("Otro ordenador ya usa Facefinder", "h1")
        html("Emparéjalos y vendrán los nombres y lo ya procesado. Es mucho más rápido.",
             "p").classes("mute")  # fmt: skip
        with ui.element("div").classes("chosen"):
            for other in others():
                with ui.element("div").classes("place"):
                    html(
                        f"<b>{escape(other.name)}</b><small>"
                        f"{escape(other.house or 'En tu red')}</small>"
                    )
                    button("Emparejar", lambda other=other: pair(other), "main")
        with ui.element("div").classes("row"):
            button("Empezar sin emparejar", start, "plain")
        if sys.platform == "win32":
            on_with_computer()

    async def pair(other: Computer) -> None:
        def wait(number: str) -> None:
            nonlocal code
            code = number
            share_first.refresh()

        if await pair_with(lib, other, wait):
            start()

    async def add() -> None:
        path = await ask_folder()
        if not path:
            return
        try:
            chosen.append(folders.check_new(path, chosen))
        except ValueError as error:
            tell(str(error))
            return
        hush()  # it may still say what was wrong with another one
        places.refresh()

    def remove(path: Path) -> None:
        chosen.remove(path)
        places.refresh()

    def begin() -> None:
        for path in chosen:
            try:
                folders.add_folder(lib.con, path)
            except ValueError as error:  # its disk may have been unplugged meanwhile
                tell(str(error))
                return
        if not others():
            start()
            return
        steps.clear()
        with steps:
            share_first()

    def start() -> None:
        if sys.platform == "win32":
            startup.set_on("hidden" if with_it else "")
            startup.set_stays(lib.con, with_it)
        lib.work.use_new_folder()
        ui.navigate.to("/procesar")

    async def look_around() -> None:
        """Know which computers of the house already have it, for when it is asked."""
        await run.io_bound(lib.nearby.look, local_address())
        if chosen and not code:
            places.refresh()

    code, with_it = "", True
    with page(lib, here), ui.element("div").classes("welcome"):
        with ui.element("div") as steps:
            places()
            if lib.nearby and not lib.nearby.computers:
                ui.timer(0.1, look_around, once=True)
            if lib.fetcher and lib.fetcher.text:
                coming = html(lib.fetcher.text, "p").classes("mute gap")
                ui.timer(2, lambda: coming.set_content(lib.fetcher.text))
        html((STATIC / "welcome.svg").read_text("utf-8")).classes("drawing")
        gains = (
            ("search", "A cada uno, desde pequeño", "Pones nombre a una cara y salen todas sus"
             " fotos. También busca nieve, una tarta o un pueblo."),
            ("trip", "Tus viajes, ya hechos", "Los encuentra solo, por la fecha y el lugar, y dice"
             " quién fue."),
            ("tv", "Tus fotos en la tele", "De salvapantallas, con quien tú elijas. Y si hay"
             " visita, con las suyas."),
        )  # fmt: skip
        html("".join(f"<li>{icon(image)}<b>{title}</b>{text}</li>" for image, title, text in gains),
             "ul")  # fmt: skip
        html("<b>La primera vez tarda, a veces horas.</b> Puedes pausarlo o apagar el ordenador"
             " cuando quieras." + info(
                 "Descarga 1 GB y mira cada foto una vez. Mientras, el ordenador va más cargado, y"
                 " ya puedes usar lo que esté listo."
             ), "p").classes("mute cost")  # fmt: skip


def ago_text(moment: float) -> str:
    """Say how long ago something was."""
    minutes = int((time.time() - moment) / 60)
    if minutes < 60:
        return f"hace {minutes} min"
    hours = minutes // 60
    return f"hace {hours} h" if hours < 48 else f"hace {hours // 24} días"


def activity_page(lib: Library, copies: Callable[[Library], None]) -> None:
    """Show what goes on by itself: to process, to synchronise and to copy, each in its part."""
    work = lib.work
    with page(lib, "Actividad"), ui.element("div").classes("stack wide"):

        @ui.refreshable
        def status() -> None:
            done, pending = work.counts[db.DONE], work.counts[db.PENDING]
            broken, total = work.counts[db.UNREADABLE], sum(work.counts.values())
            share = done / total * 100 if total else 0
            indexing = work.running and work.state in ("starting", "indexing")
            naming = work.running and work.state == "recognising" and not pending
            before = is_synchronising()
            if not total:
                title = "Buscando tus fotos…" if work.running else "Añade una carpeta con fotos"
            elif pending:
                title = f"Procesado el {percent(done, total)}"
            elif naming:  # nothing is left to open: only to know who is who
                share = work.recognised * 100
                title = f"Reconociendo caras, {share:.0f} %"
            else:
                title = "Todo está procesado"
            html("Procesar" + info(" ".join(explain_work(indexing))), "h2")
            html(f"<b>{title}</b>", "p").classes("said").props("role=status")
            if pending or work.running and not before:
                html(f'<i style="width:{share:.2f}%"></i>').classes("meter")
            photos, videos, _ = work.work
            left = [count(photos, "foto", "fotos")] if photos else []
            left += [count(videos, "vídeo", "vídeos")] if videos else []
            everything = count(done, "foto o vídeo", "fotos y vídeos")
            text = f"Faltan {' y '.join(left)}." if left else f"{everything}."
            if naming:
                text += " Ya están todas, y se está viendo quién sale en cada una."
            html(f"{text} {remaining(pending)}", "p")
            if pending and before:
                html(
                    "Empieza al acabar de sincronizar, con lo que nadie haya mirado.", "p"
                ).classes("mute")
            elif pending and (indexing or not work.running):
                html("Puedes seguir usando Facefinder o apagar el ordenador: sigue donde lo dejó."
                     if indexing else "Así se sabe quién sale en cada una y qué se ve.",
                     "p").classes("mute")  # fmt: skip
            if lib.fetcher and lib.fetcher.text:
                html(lib.fetcher.text, "p").classes("mute")
            with ui.element("div").classes("row"):
                if indexing:
                    stop = button("Parando…" if work.stopping else "Pausar", work.stop)
                    stop.props(remove="disabled") if not work.stopping else stop.props("disabled")
                elif pending and not before:
                    text = "Empieza enseguida" if work.queued else "Procesar lo que falta"
                    start = button(text, work.start, "main")
                    if work.queued:
                        start.props("disabled")
                if not work.running:
                    button("Buscar fotos nuevas", work.check_folder)
                button("Ver las carpetas", lambda: ui.navigate.to("/dispositivos"), "plain")
            if work.error:
                html(escape(work.error), "p").props("role=alert").classes("wrong")
            if broken:
                unreadable(broken)

        @ui.refreshable
        def with_others() -> None:
            """Say how it goes with each of the other computers of the house."""
            sharing = lib.sharing
            pairs = sharing.pairs() if sharing else {}
            html("Sincronizar" + info(
                "Los ordenadores de casa se ponen al día solos cuando están abiertos en el mismo"
                " wifi. Cada uno manda lo que sabe. Las fotos no se copian."
            ), "h2")  # fmt: skip
            if is_synchronising():
                synchronising()
            if not pairs:
                with ui.element("div").classes("place"):
                    html("<b>Este ordenador está solo</b>"
                         "<small>Con otro en casa, se reparten el trabajo</small>")  # fmt: skip
                    button("Buscar otro", lambda: ui.navigate.to("/dispositivos"))
            for computer, pair in pairs.items():
                bar, lines = None, []
                state = sharing.said.get(computer, "Buscándolo…").rstrip(".")
                if not sharing.is_off(computer):
                    going, coming = sharing.going, sharing.coming.get(computer)
                    if going and going.name == pair["name"]:
                        bar, state = going.share, "Trayendo lo que ya ha mirado"
                    elif coming:
                        bar = coming[0] / max(1, coming[1])
                        left = number(coming[1] - coming[0])
                        state = f"Recibiendo quién sale en sus fotos, faltan {left}"
                    elif computer in sharing.sending():
                        state = "Le está llegando lo de aquí"
                    at = sharing.agreed.get(computer)
                    ago = "" if not at else ", hace un momento" if time.time() - at < 120 else (
                        f", {ago_text(at)}")  # fmt: skip
                    lines.append((bool(at), f"Personas, viajes y ajustes{ago}"))
                    known = known_of.get(computer, 0)
                    text = f"Sus fotos: {number(known)}" if known else "Sus fotos"
                    lines.append((bool(known) and not coming, text))
                with ui.element("div").classes("place synced"):
                    html(f"<b>{escape(pair['name'])}</b><small role=status>{escape(state)}</small>"
                         + "".join(f'<span class="{"done" if done else ""}">'
                                   f"{icon('check') if done else '<i></i>'}{escape(text)}</span>"
                                   for done, text in lines))  # fmt: skip
                if bar is not None:
                    html(f'<i style="width:{100 * bar:.1f}%"></i>').classes("meter")

        async def count_known() -> None:
            """See how many photos of each one are known here."""
            nonlocal known_of
            if lib.sharing and lib.sharing.pairs():
                known_of = await run.io_bound(
                    lambda: {one: lib.sharing.count_known(one) for one in lib.sharing.pairs()}
                )
                with_others.refresh()

        def explain_work(indexing: bool) -> list[str]:
            """Say the details, only for whoever asks for them."""
            said = ["Mira cada foto una sola vez, para saber quién sale y qué se ve."]
            if lib.sharing and lib.sharing.pairs():
                said.append("Lo que ya ha mirado otro ordenador de casa llega solo.")
            if indexing and work.uses_gpu is not None:
                said.append(
                    "Usa la tarjeta gráfica, que es lo más rápido."
                    if work.uses_gpu
                    else "Usa el procesador, que es más lento que una tarjeta gráfica."
                )
            if work.gpu_problem:
                said.append("La tarjeta gráfica ha fallado, y sigue sin ella.")
            if indexing and work.later:
                left = count(work.later, "foto queda", "fotos quedan")
                said.append(f"Una parte del disco no se lee bien: {left} para el final.")
            if work.videos_unknown:
                said.append("El tiempo que falta no cuenta los vídeos.")
            return said

        def is_synchronising() -> bool:
            return work.running and work.state in ("sharing", "recalling")

        def synchronising() -> None:
            """Show how it goes with another computer, which is not to process anything."""
            recalls = work.state == "recalling"
            going = work.recalled if recalls else lib.sharing and lib.sharing.going
            # What is ready of all, that never goes back. A round may be followed by another one
            ready, files = work.synchronised
            if recalls:
                ready, files = work.counts[db.DONE], files
            done = ready / files if files else 1
            title = f"Sincronizando con {going.name}" if going else "Sincronizando"
            if recalls:
                title = "Identificando tus fotos"
            html(
                f"<b>{escape(title)}, {percent(ready, files) if files else '100 %'}</b>", "p"
            ).classes("said").props("role=status")
            html(f'<i style="width:{100 * done:.2f}%"></i>').classes("meter")
            html(f"Listas {number(ready)} de {number(files)}.", "p")
            text = (
                "Los otros ordenadores no están conectados, pero ya habían dicho quién sale en"
                " muchas. Lo que falte vendrá cuando se conecten."
                if recalls
                else "Trae quién sale, qué se ve y dónde. Las fotos no se copian. Lo que nadie haya"
                " mirado se procesa después."
            )
            short = "Usa lo que ya sabían los otros ordenadores." if recalls else (
                "Trae lo que ya sabe el otro ordenador."
            )  # fmt: skip
            html(short + info(text), "p").classes("mute")
            with ui.element("div").classes("row"):
                button("Parando…" if work.stopping else "Pausar", work.stop)

        def remaining(pending: int) -> str:
            if work.state == "scanning":
                return "Buscando fotos nuevas…"
            if work.state == "recognising":
                return "Reconociendo las caras…" if pending else ""
            if work.state == "starting":
                return "Preparando el reconocimiento…"
            if not pending:
                return ""
            left = work.seconds_left
            if left is None:
                return "El tiempo que falta se calcula al empezar."
            verb = "Quedan" if work.running else "Tardaría"
            hours = "unas " if left >= 3600 else ""
            return f"{verb} {hours}{duration(left)}."

        def unreadable(broken: int) -> None:
            text = count(broken, "archivo no se puede leer", "archivos no se pueden leer")
            fold = button(text, show_unreadable, "plain disclose", "right")
            fold.props(f"aria-expanded={str(broken_seen).lower()}")
            if not broken_seen:
                return
            html(
                "Suelen estar dañadas o a medio copiar. Si son muchas, haz una copia de seguridad"
                " cuanto antes: el disco puede estar fallando.", "p",
            ).classes("mute")  # fmt: skip
            if not work.running:
                button("Volver a intentarlo", work.retry_unreadable)
            rows = lib.con.execute(
                "SELECT path FROM files WHERE state = ? ORDER BY path LIMIT 100", (db.UNREADABLE,)
            )
            more = f"<br>Y {number(broken - 100)} más" if broken > 100 else ""
            html("<br>".join(escape(path) for (path,) in rows) + more).classes("listed")

        def show_unreadable() -> None:
            nonlocal broken_seen
            broken_seen = not broken_seen
            status.refresh()

        @ui.refreshable
        def coverage() -> None:
            rows = lib.con.execute(
                """SELECT year, SUM(hash IS NOT NULL), COUNT(*) FROM album
                   WHERE year IS NOT NULL GROUP BY year ORDER BY year"""
            ).fetchall()
            if any(done < total for _, done, total in rows):  # otherwise it says nothing
                html("Por años", "h3")
                html(
                    "".join(
                        f'<div title="{number(done)} de {number(total)}">'
                        f'<i style="--done:{done / total * 100:.1f}"></i>{year % 100:02}</div>'
                        for year, done, total in rows
                    )
                ).classes("coverage")

        def summary() -> str:
            """Say everything in a line."""
            going = []
            for task in list_tasks(lib):
                last = task.detail.split("\n")[-1]
                left = f" ({last[0].lower()}{last[1:]})" if last.startswith("Falta") else ""
                going.append(task.text + left)
            if going:
                return ". ".join(going)
            pending = work.counts[db.PENDING]
            if pending:
                return f"Nada en marcha. {count(pending, 'foto', 'fotos')} sin procesar"
            return "Todo al día" if sum(work.counts.values()) else "Aún no hay fotos"

        broken_seen = False
        known_of: dict[str, int] = {}
        with ui.element("div").classes("stack tight"):
            html("Actividad", "h1")
            line = html(escape(summary()), "p").classes("activity-now").props("role=status")
        with ui.element("div").classes("activities"):
            with ui.element("section").classes("activity process").props("id=process"):
                status()
                coverage()
            with ui.element("section").classes("activity sync").props("id=sync"):
                with_others()
            copies(lib)
        ui.timer(0.1, count_known, once=True)
        ui.timer(20, count_known)
        if lib.con.execute("SELECT 1 FROM faces WHERE embedding IS NULL LIMIT 1").fetchone():
            html("En las fotos sin procesar, los nombres pueden fallar más.", "p").classes("mute")

        def tick() -> None:
            nonlocal seen, seen_others
            if line.content != (text := escape(summary())):
                line.set_content(text)
            now = (
                work.state,
                work.running,
                work.queued,
                work.stopping,
                tuple(work.counts.values()),
                work.error,
                round(work.recognised, 2),
                lib.fetcher and lib.fetcher.text,
                lib.sharing and lib.sharing.going and round(lib.sharing.going.share, 2),
            )
            if now != seen:
                seen = now
                status.refresh()
                coverage.refresh()
            sharing = lib.sharing
            other = sharing and (
                dict(sharing.said), dict(sharing.coming), tuple(sharing.sending()),
                sharing.going and round(sharing.going.share, 2),
            )  # fmt: skip
            other = other, is_synchronising() and (work.synchronised, work.stopping)
            if other != seen_others:
                seen_others = other
                with_others.refresh()

        seen = seen_others = None
        ui.timer(1, tick)
