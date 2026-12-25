"""The pages: photos, people, one person and processing."""

import copy
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from html import escape
from importlib.metadata import version
from itertools import groupby
from pathlib import Path
from typing import Self
from urllib.parse import quote

from nicegui import app, run, ui

from . import config, dates, db, families, folders, move, people, startup
from .absorb import Candidate, candidates
from .export import export
from .family_menu import FamilyMenu
from .folds import FEW, Folds
from .gallery import copy_photos
from .search import Found, split_people
from .shell import (
    Library,
    ask_folder,
    ask_person,
    button,
    count,
    duration,
    face_url,
    html,
    icon,
    label,
    number,
    page,
    percent,
    photo_tile,
    switch,
    tell,
    tell_change,
    text_field,
    tile,
    tiles,
)
from .suggest import next_pair
from .update import restart
from .viewer import Viewer, show_file

GROUPS_SHOWN = 24
MOST_WATCHED = 500  # photos sent to the television at once
WORTH_NAMING = 20  # photos. Less in a small collection


LONG = 10 * 60  # seconds that make a video a long one
KINDS = {"fotos": "Fotos", "videos": "Vídeos", "largos": "Vídeos largos"}
NAMES_SHOWN = 4  # in the title of a search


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
        others = bool(self.kind) + bool(self.month)
        return self.alone + (not self.piles) + len(self.ages) + others

    @property
    def is_empty(self) -> bool:
        """Tell whether there is nothing to look for yet. All the photos would be too many."""
        return not (
            self.people
            or self.text
            or self.years
            or self.month
            or self.kind in ("videos", "largos")
        )

    def title(self, lib: Library) -> str:
        """Say what is being looked for."""
        names = self.names(lib) if self.people else ""
        if names or self.text:
            return ": ".join(part for part in (names, self.text) if part)
        first, last = self.years or (0, 0)
        when = [dates.MONTHS[self.month - 1]] if self.month else []
        when += [f"{first} a {last}" if first < last else str(first)] if first else []
        return " de ".join([KINDS.get(self.kind, "Fotos y vídeos"), *when])

    def allows(self, photo: db.Photo) -> bool:
        """Tell whether a photo is of the kind and the month asked for."""
        if self.kind and (self.kind != "fotos") != (photo.duration is not None):
            return False
        if self.kind == "largos" and photo.duration < LONG:
            return False
        return not self.month or (photo.taken or "")[5:7] == f"{self.month:02}"

    def right_age(self, photo: db.Photo, born: dict[int, str | None]) -> bool:
        """Tell whether everyone could be the age asked for in a photo."""
        for person, (low, high) in self.ages.items():
            if born.get(person):
                youngest, oldest = dates.ages(born[person], photo.taken or "0001")
                if oldest < low or youngest > high:
                    return False
        return True


def read_ages(text: str) -> tuple[int, int] | None:
    """Read '5' or '5-8'."""
    match = re.fullmatch(r"\s*(\d{1,3})(?:\s*(?:-|a)\s*(\d{1,3}))?\s*(?:años)?\s*", text)
    if not match:
        return None
    low, high = int(match[1]), int(match[2] or match[1])
    return min(low, high), max(low, high)


def find_with(lib: Library, search: Search) -> list[db.Photo]:
    """Find the photos of some people, or all of them if there are none."""
    if not search.people:
        return [p for p in db.all_photos(lib.con) if search.allows(p)]
    photos = db.find_photos(lib.con, search.people, search.match_any, alone=search.alone)
    if search.ages:
        born = {p.id: p.born for p in lib.people()}
        photos = [p for p in photos if search.right_age(p, born)]
    return [p for p in photos if search.allows(p)]


def photos_page(lib: Library, search: Search) -> None:
    """Find photos by choosing the people in them."""
    parts = lib.families()
    away = {person for family, _ in parts if family for person in family.away}
    everyone = sorted((p for _, some in parts for p in some), key=lambda p: p.id in away)
    known = {p.id: p for p in lib.people()}
    picked: list[int] = []
    show_filters = False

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

    def find() -> list[Found]:
        """Return the photos of the search, in one group or in one for each reason."""
        if search.is_empty:
            return []
        photos = find_with(lib, search)
        groups = lib.text.find(lib.con, search.text, photos) if search.text else [Found("", photos)]
        if search.piles:
            for group in groups:
                group.photos = db.group_copies(group.photos)
        return groups

    def in_years(photo: db.Photo) -> bool:
        return not search.years or search.years[0] <= (photo.year or 0) <= search.years[1]

    async def look_for(text: str) -> None:
        found, text = split_people(
            text.strip(),
            {p.id: p.name for p in sorted(everyone, key=lambda p: -p.photos)},
        )
        if text and not lib.text.ready:
            note = tell("Preparando la búsqueda. La primera vez descarga un modelo de 300 MB.")
            await run.io_bound(lib.text.prepare)
            if not note.is_deleted:
                note.delete()
        update(text=text, people=[*search.people, *(i for i in found if i not in search.people)])

    with page(lib, "Fotos"):
        viewer = Viewer(lib, lambda: content.refresh())
        with ui.element("div").classes("finder"):
            html(icon("search")).style("display:contents")
            ui.element("input").classes("field").props(
                'type=search aria-label="Buscar con palabras"'
                ' placeholder="Busca con palabras: nieve, tarta, Burgos, un nombre…"'
            ).on("search", lambda e: look_for(e.args), js_handler="(e) => emit(e.target.value)")
            button("Buscar con una foto", lambda: ui.navigate.to("/foto"), "only inside", "camera")
        if search.text:
            show_text()

        @ui.refreshable
        def content() -> None:
            groups = find()
            photos = [p for group in groups for p in group.photos]
            shown = [p for p in photos if in_years(p)]
            if not searching_now():
                with ui.element("div").classes("row").style("margin-bottom:28px"):
                    html(
                        "¿A quién buscas?" if everyone else "Todavía no hay nadie con nombre", "h1"
                    )
                    ui.element("span").classes("push")
                    filters_button()
                if show_filters:
                    filters("")
                    choose_years(db.years(lib.con))
            choose_people(photos)
            if not searching_now():
                html(
                    "Elige a una persona, o a varias para ver las fotos en las que salen juntas."
                    if everyone
                    else "Procesa las fotos y pon nombre a las caras en Personas.",
                    "p",
                ).classes("mute")
                return
            who = search.names(lib) if search.people else ""
            names = search.title(lib)
            words = (
                ("vídeo", "vídeos") if search.kind in ("videos", "largos") else ("foto", "fotos")
            )
            with ui.element("div").classes("row"):
                html(escape(names), "h1")
                html(count(len(shown), *words), "span").classes("mute").style("font-size:20px")
                ui.element("span").classes("push")
                if len(search.people) > 1:
                    switch(
                        {"Juntos": False, "Cualquiera": True},
                        search.match_any,
                        lambda value: update(match_any=value),
                    )
                if any(p.lat is not None for p in shown) and not search.text:
                    button(
                        "Ver en el mapa",
                        lambda: ui.navigate.to(search.address("/mapa")),
                        "only",
                        "map",
                    )
                filters_button()
                if shown:
                    button("Copiar a una carpeta", lambda: copy_to(names, shown), "", "copy")
                    if lib.television:
                        button("Ver en la tele", lambda: watch(shown), "", "tv")
            chips()
            if show_filters:
                filters(who)
            choose_years(Counter(p.year for p in photos if p.year))
            if shown:
                show(groups)
            elif search.text:
                html("No se ha encontrado nada parecido", "h2")
                html(
                    "Solo se puede buscar con palabras entre lo que ya está procesado.", "p"
                ).classes("mute")
            elif search.filters:
                html("Ninguna foto cumple los filtros", "h2")
                button("Quitar los filtros", clear_filters)
            else:
                html("No salen juntos en ninguna foto", "h2")
                html("Prueba con Cualquiera, o quita a alguien de la búsqueda.", "p").classes(
                    "mute"
                )
            selection(names, shown)

        def searching_now() -> bool:
            return not search.is_empty

        def filters_button() -> None:
            item = button("Filtros", toggle_filters, "only", "filter")
            item.props(f"aria-expanded={str(show_filters).lower()}")
            if search.filters:
                item.props(f"data-amount={search.filters}")

        def chips() -> None:
            """Show what is being filtered. Touching it takes it out."""
            used: list[tuple[str, dict]] = []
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
            with ui.element("div").classes("chips").style("margin-top:14px"):
                for text, change in used:
                    chip = ui.element("button").classes("chip").props(f'title="Quitar: {text}"')
                    chip.on("click", lambda _, change=change: update(**change))
                    with chip:
                        html(escape(text) + icon("close"), "span").classes("label").style(
                            "display:inline-flex;align-items:center;gap:8px"
                        )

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

            kind = "strip" if searching_now() else "strip big"
            with ui.element("div"):
                menu = FamilyMenu(lib, move_done)
                if unnamed:
                    face_buttons(unnamed, "strip")
                if not any(family for family, _ in parts):
                    face_buttons(everyone, kind)
                    return
                chosen = set(search.people)
                folds = Folds(lib, "Fotos")
                for family, some in parts:
                    ids = {person.id for person in some if person.id not in away}
                    with folds.add(family.name if family else "Los demás", ids, chosen):
                        if family:
                            text = "Quitar a todos" if ids <= chosen else "Elegir a todos"
                            button(text, lambda ids=ids: toggle_family(list(ids)))
                        face_buttons(some, kind)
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
                ).style("margin-top:10px")

        def choose_years(totals: Counter[int]) -> None:
            if len(totals) < 2:
                ui.element("div").style("height:34px")
                return
            most = max(totals.values())
            first, last = search.years or (0, 0)
            bars = "".join(
                f'<button data-year="{y}" style="--n:{totals[y] / most:.3f}"'
                f' class="{"in" if first <= y <= last else ""}"'
                f' title="{count(totals[y], "foto", "fotos")}"><i></i><span>{y}</span></button>'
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
                else:
                    sections += [(y, list(g)) for y, g in groupby(photos, key=lambda p: p.year)]
            shown = [p.id for _, photos in sections for p in photos]
            moments = {i: second for group in groups for i, second in group.moments.items()}
            tiles(
                [(title, [photo_tile(p, sizes.get(p.stack, 1)) for p in photos])
                 for title, photos in sections],
                "photos",
                lambda e: clicked(e.args, shown, moments),
                always=False,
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
                    if lib.television:
                        button("Ver en la tele", lambda: watch(chosen), "main", "tv")
                    button("Copiar a una carpeta", lambda: copy_to(names, chosen))
                    button("Cancelar", unselect, "plain")

        def unselect() -> None:
            picked.clear()
            ui.run_javascript("clearTiles()")
            selection.refresh()

        async def watch(photos: list[db.Photo]) -> None:
            """Show them on the television, in the order in which they are seen here."""
            some = photos[:MOST_WATCHED]
            tell("Poniéndolo en la tele…")
            problem = await run.io_bound(lib.television, [p.id for p in some])
            if problem:
                tell(problem)
                return
            text = f"En la tele: {count(len(some), 'foto o vídeo', 'fotos y vídeos')}."
            if len(some) < len(photos):
                text += f" Solo caben los {len(some)} primeros."
            tell(text, "Controlarla", lambda: ui.navigate.to("/salvapantallas"))
            unselect()

        async def copy_to(names: str, photos: list[db.Photo]) -> None:
            named = search.people or search.text  # otherwise the years are already in the title
            title = names + (" {}-{}".format(*search.years) if named and search.years else "")
            folder = config.EXPORT_DIR / re.sub(r'[<>:"/\\|?*]', "", title)[:120].strip(". ")
            tell(f"Copiando {count(len(photos), 'foto', 'fotos')}…")
            failed = await run.io_bound(copy_photos, photos, folder)
            done = count(len(photos) - failed, "foto copiada", "fotos copiadas")
            text = f"{done} en {folder.name}."
            if failed:
                text += f" {count(failed, 'no se ha podido leer', 'no se han podido leer')}."
            tell(text, "Abrir carpeta", lambda: show_file(folder))
            unselect()

        content()


# It works in the window: see app.js
FILTER = (
    '<input class="field saver-find" type="search" data-filter placeholder="Busca a alguien"'
    ' aria-label="Busca a alguien" autocomplete="off" spellcheck="false">'
)


WHY = (
    "Los nombres son lo que hace útil el resto: con ellos buscas a cualquiera, eliges quién sale en"
    " la tele y preparas las visitas. No hace falta nombrar a todo el mundo. Con los de casa y los"
    " que más veis ya está casi todo hecho."
)
MISSING = (
    "<summary>¿Falta alguien?</summary><p>Busca en Fotos a otra persona que salga con ella, abre"
    " una foto en la que estén juntas y toca su cara para ponerle nombre. En menos de un minuto,"
    " Facefinder la busca en todas las demás.</p>"
)


ENOUGH_NOES = 6  # after these in a row, the rest will not be either


def people_page(lib: Library, limit: int) -> None:
    """Show everyone, and let the user name the groups found."""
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
        ui.run_javascript(f"history.replaceState(null, '', '/personas?hasta={limit}')")

    def toggle_hidden() -> None:
        nonlocal show_hidden
        show_hidden = not show_hidden
        hidden.refresh()

    with page(lib, "Personas"):

        @ui.refreshable
        def known() -> None:
            named = {p.id: p for p in lib.people() if people.is_named(p.name) and not p.hidden}
            if not named:
                html("Personas", "h1")
                html(WHY, "p").classes("mute").style("margin:12px 0 44px; max-width:62ch")
                return
            parts = lib.families()
            if editing is not None:
                edit_family([part for part in parts
                             if editing.home or not (part[0] and part[0].home)])  # fmt: skip
                return
            with ui.element("div").classes("row"):
                html("Personas", "h1")
                button("Nuevo grupo", lambda: change_family(families.Family("", [])), image="plus")
                html("Con el botón derecho en una cara, la mueves de grupo.", "span").classes(
                    "mute"
                )
                if not any(family and family.home for family, _ in parts):
                    home = families.Family(families.HOME, [], home=True)
                    button("Elegir a los de casa", lambda: change_family(home))
            with ui.element("div"):
                menu = FamilyMenu(
                    lib, known.refresh, lambda i: change_family(families.Family("", [i]))
                )
                if not any(family for family, _ in parts):
                    cards(parts[0][1], [], menu)
                    return
                html(FILTER)
                folds = Folds(lib, "Personas")
                for family, some in parts:
                    name = family.name if family else "Los demás"
                    with folds.add(name, {person.id for person in some}):
                        if family:
                            button("Cambiar el grupo", lambda family=family: change_family(family))
                        cards(some, family.away if family else [], menu)

        def change_family(family: families.Family | None) -> None:
            nonlocal editing, old_name
            editing = copy.deepcopy(family)  # it may not be saved
            old_name = family.name if family and family.people else ""
            known.refresh()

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
                change_family(None)

            def remove() -> None:
                families.save_family(lib.con, old_name, families.Family(old_name, []))
                change_family(None)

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

            html(editing.name if editing.home else "Grupo" if old_name else "Nuevo grupo", "h1")
            text = (
                "Toca a los que viven en casa. Salen los primeros y no van en otros grupos."
                if editing.home
                else "Toca a quienes forman parte. Si tocas dos veces a alguien, sigue en el grupo"
                " pero no sale con él en el salvapantallas."
            )
            html(text, "p").classes("mute")
            with ui.element("div").classes("row family"):
                value = f'value="{escape(editing.name)}" ' if editing.name else ""
                value += 'placeholder="Primos de Burgos, amigos del cole…" aria-label="Nombre"'
                text_field(rename, value)
                button("Guardar", save, "main")
                button("Cancelar", lambda: change_family(None))
                if old_name and not editing.home:
                    button("Eliminar", remove, "plain")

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
                html("Añadir a alguien", "h2")
            html(FILTER)
            folds = Folds(lib, "Grupo")
            for family, some in parts:
                others = [person for person in some if person.id not in inside]
                if others:
                    name = family.name if family else "Los demás"
                    with folds.add(name, {person.id for person in others}):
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
            unnamed = [p for p in lib.people() if not people.is_named(p.name) and not p.hidden]
            company = db.in_company(lib.con)
            unnamed.sort(key=lambda p: -p.photos - company.get(p.id, 0))
            enough = max(2, min(WORTH_NAMING, lib.work.counts[db.DONE] // 500))
            few = [p for p in unnamed if p.photos < enough]
            if not show_few:
                unnamed = [p for p in unnamed if p.photos >= enough]
            names = [p.name for p in lib.people() if people.is_named(p.name)]
            html("".join(f'<option value="{escape(n)}">' for n in names), "datalist").props(
                "id=names"
            )
            if not unnamed:
                html("No queda nadie importante por nombrar" if few else
                     "No queda nadie por nombrar", "h2")  # fmt: skip
                if few:
                    offer(few)
                return
            html(f"{count(len(unnamed), 'persona', 'personas')} por nombrar", "h2")
            share = db.share_named(lib.con)
            text = (
                "Van primero los que más salen con vuestra gente: con esos basta. Si escribes un"
                " nombre que ya existe, se unen."
            )
            if share:
                text = f"Ya hay alguien con nombre en el {percent(share, 1)} de las fotos. " + text
            html(text, "p").classes("mute")
            with ui.element("div").classes("groups"):
                for person in unnamed[:limit]:
                    group(person)
            if len(unnamed) > limit:
                button("Ver más", more)
            elif few and not show_few:
                offer(few)

        def offer(few: list[db.Person]) -> None:
            """Say that there is no need to go on, and let the user do it."""
            html("Los demás salen en pocas fotos: no hace falta ponerles nombre.", "p").classes(
                "mute"
            ).style("margin:10px 0 14px")
            button(f"Ver a los que salen poco ({number(len(few))})", see_few)

        def see_few() -> None:
            nonlocal show_few
            show_few = True
            groups.refresh()

        def group(person: db.Person) -> None:
            with ui.element("div").classes("group") as box:
                pictures = ui.element("button").classes("samples").props('title="Ver sus caras"')
                pictures.on("click", lambda: ui.navigate.to(f"/persona/{person.id}"))
                with pictures:
                    html(samples(person)).style("display:contents")
                text_field(
                    lambda text: name(person, text, box),
                    'placeholder="¿Quién es?" aria-label="¿Quién es?" list=names',
                )
                with ui.element("div").classes("foot"):
                    html(count(person.photos, "foto", "fotos"), "span").classes("mute")
                    button("No me interesa", lambda: put_away(person, box), "plain")

        def name(person: db.Person, text: str, box: ui.element) -> None:
            text = text.strip()
            if text and not box.is_deleted:
                change = people.rename(lib.con, person.id, text)
                joined = change.person != person.id
                known.refresh()
                tell_change(lib, f"Unido a {text}." if joined else f"Guardado como {text}.", change)
                box.delete()

        def put_away(person: db.Person, box: ui.element) -> None:
            tell_change(lib, "Oculto.", people.hide(lib.con, person.id))
            hidden.refresh()
            classmates.refresh()
            box.delete()

        @ui.refreshable
        def classmates() -> None:
            """Offer to put away at once those who go with others of no interest."""
            here = {p.id: p for p in lib.people()}
            some = [i for i in db.of_no_interest(lib.con) if i in here and i not in wanted][:24]
            if len(some) < 3:
                return
            with ui.element("div").classes("question"):
                html("¿Tampoco te interesan?", "h2")
                html("Salen casi siempre con gente que has quitado, como los compañeros de una"
                     " clase. Toca a quien sí te interese.", "p").classes("mute")  # fmt: skip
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
            away = [p for p in lib.people() if p.hidden]
            if away:
                verb = "Dejar de ver" if show_hidden else "Ver"
                button(f"{verb} los ocultos ({len(away)})", toggle_hidden, "plain")
            if show_hidden:
                with ui.element("div").classes("known"):
                    for person in away:
                        card(person)

        known()
        question()
        classmates()
        groups()
        html(MISSING, "details").classes("tip")
        ui.timer(3, follow)
        ui.element("div").classes("gap")
        hidden()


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
            html("Esta persona ya no existe", "h1")
            button("Ir a Personas", lambda: ui.navigate.to("/personas")).style("margin-top:20px")
            return
        viewer = Viewer(lib, ui.navigate.reload)
        named = people.is_named(who.name)

        def rename(text: str) -> None:
            text = text.strip()
            if text and text != who.name:
                change = people.rename(lib.con, person, text)
                lib.was_corrected()
                if change.person != person:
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
                people.merge(lib.con, person, target.id)
                lib.was_corrected()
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

        @ui.refreshable
        def actions() -> None:
            if named:
                button("Ver sus fotos", lambda: ui.navigate.to(f"/?p={person}"), "main")
            button("Es la misma persona que…", join)
            button("Dejar de ocultar" if who.hidden else "Ocultar", hide)

        async def choose_cover() -> None:
            with ui.dialog() as dialog, ui.element("div").classes("ask wide"):
                html("Elige la portada", "h2")
                with ui.element("div").classes("portraits"):
                    for face in db.portraits(lib.con, person, 60):
                        with ui.element("button").props('aria-label="Usar esta cara"') as option:
                            option.on("click", lambda _, face=face: dialog.submit(face))
                            html(f'<img src="{face_url(face)}" loading="lazy" alt="">')
            face = await dialog
            dialog.delete()
            if face:
                people.set_cover(lib.con, person, face)
                ui.navigate.reload()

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
                html("Si no sabes el día, escribe solo el año.", "p").classes("mute").style(
                    "margin:8px 0 16px"
                )
                read = "() => emit(document.querySelector('.ask input').value)"
                entry.on("keydown.enter", lambda e: dialog.submit(e.args), js_handler=read)
                button("Guardar", lambda: None, "main").on(
                    "click", lambda e: dialog.submit(e.args), js_handler=read
                )
            text = await dialog
            dialog.delete()
            if text is None:
                return
            born = dates.parse(text)
            if text.strip() and not born:
                tell("Escribe una fecha como 20/02/2005, o solo el año.")
                return
            people.set_born(lib.con, person, born)
            who.born = born
            birthday.refresh()

        with ui.element("div").classes("row").style("gap:24px"):
            with (
                ui.element("button").classes("portrait").props('title="Cambiar la portada"') as face
            ):
                face.on("click", choose_cover)
                html(f'<img src="{face_url(who.cover)}" alt="Portada"><span>Cambiar</span>')
            with ui.element("div").style("flex:1; min-width:260px"):
                value = f'value="{escape(who.name)}"' if named else ""
                text_field(rename, f'{value} placeholder="¿Quién es?" aria-label="Nombre"').classes(
                    "title-field", remove="field"
                )
                with ui.element("div").classes("row").style("gap:4px"):
                    html(count(who.photos, "foto", "fotos"), "span").classes("mute")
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
            else:
                ui.element("div").style("height:32px")

        def set_doubtful(value: bool) -> None:
            nonlocal doubtful
            doubtful = value
            grid.refresh()

        @ui.refreshable
        def grid() -> None:
            faces = db.faces_of(lib.con, person)
            if not doubtful:
                life(faces)
            with (
                ui.element("div")
                .classes("row")
                .style("margin-bottom:24px" + (";margin-top:32px" if doubtful else ""))
            ):
                html("Elige las caras que estén mal para moverlas, separarlas o quitarlas.", "p")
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
                    button("Mover a…", move)
                    button("Separar", separate)
                    button("Quitar", remove)
                    if len(picked) == 1:
                        button("Usar de portada", cover)
                    button("Cancelar", unselect, "plain")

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
            html(f"¿Hay más fotos de {escape(who.name)}?", "h2").classes("gap")
            if searching:
                html("Buscando las caras que más se parecen…", "p").classes("mute")
                return
            if not searched:
                html("Mira las caras sin nombre que más se parecen y di cuáles son suyas. Es"
                     " opcional: sirve sobre todo si sale en menos fotos de las que esperabas.",
                     "p").classes("mute")  # fmt: skip
                button("Buscar", look_for_more).style("margin-top:14px")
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

        grid()
        selection()
        if named and not who.hidden:
            more()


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
    pictures = Path.home() / "Pictures"
    with page(lib, here), ui.element("div").classes("welcome"):
        html("Encuentra a cualquiera en tus fotos", "h1")
        html("Y ponlas de salvapantallas en la tele. Todo se queda en este ordenador: nada se sube"
             " a internet.", "p").classes("mute")  # fmt: skip
        html(
            "<li><b>Di dónde están tus fotos</b>Una carpeta de este ordenador o de un disco"
            " externo. Se usa también todo lo que tenga dentro.</li>"
            "<li><b>Deja que las mire</b>Lo hace una sola vez. Con muchas fotos puede tardar"
            " horas, pero no hace falta que esperes delante.</li>"
            "<li><b>Pon nombre a las caras</b>Junta las de cada persona y tú dices quién es.</li>",
            "ol",
        )
        found = config.FROZEN and move.is_new(lib.con) and bring_before()
        with ui.element("div").classes("row"):
            kind = "" if found else "main"
            button("Elegir la carpeta de mis fotos", lambda: choose_folder(lib), kind)
            if pictures.is_dir():
                button("Usar Imágenes", lambda: choose_folder(lib, pictures))


def bring_before() -> bool:
    """Offer to go on with what was done before in a folder. Return whether it was found."""
    found = move.find_folder()

    async def bring(folder: Path | None) -> None:
        folder = folder or await ask_folder()
        if not folder:
            return
        box.set_visibility(False)
        tell("Trayendo tus datos. Al acabar, Facefinder se cierra y se vuelve a abrir.")
        try:
            await run.io_bound(move.bring, folder)
        except (ValueError, OSError) as error:
            tell(str(error))
            box.set_visibility(True)
            return
        restart(app.shutdown)

    with ui.element("div").style("margin-bottom:32px") as box:
        html("¿Ya usabas Facefinder desde una carpeta? Trae los nombres, las caras y los ajustes."
             " En esa carpeta no se cambia nada.",
             "p").classes("mute").style("margin-bottom:14px")  # fmt: skip
        with ui.element("div").classes("row"):
            if found:
                button(f"Traer lo de {found}", lambda: bring(found), "main")
            button("Elegir otra" if found else "Elegir esa carpeta", lambda: bring(None))
    return bool(found)


def processing_page(lib: Library) -> None:
    """Show how much is processed, how long is left, and start or pause it."""
    work = lib.work
    with page(lib, "Procesar"), ui.element("div").classes("work"):

        @ui.refreshable
        def status() -> None:
            done, pending = work.counts[db.DONE], work.counts[db.PENDING]
            broken, total = work.counts[db.UNREADABLE], sum(work.counts.values())
            share = done / total * 100 if total else 0
            indexing = work.running and work.state in ("starting", "indexing")
            if not total:
                title = "Buscando tus fotos…" if work.running else "Añade una carpeta con fotos"
            elif pending:
                title = f"Procesado el {percent(done, total)}"
            else:
                title = "Todo está procesado"
            html(title, "h1")
            html(f'<i style="width:{share:.2f}%"></i>').classes("meter")
            photos, videos, _ = work.work
            left = [count(photos, "foto", "fotos")] if photos else []
            left += [count(videos, "vídeo", "vídeos")] if videos else []
            text = f"Faltan {' y '.join(left)}." if left else f"{number(done)} fotos y vídeos."
            html(f"{text} {remaining(pending)}", "p")
            if pending:
                html("Mira cada foto una sola vez, para saber quién sale y qué se ve. Mientras"
                     " tanto puedes usar el programa, pausar o apagar el ordenador: sigue donde lo"
                     " dejó.", "p").classes("mute")  # fmt: skip
            if indexing and work.uses_gpu is not None:
                device = (
                    "la tarjeta gráfica" if work.uses_gpu else "el procesador, que es más lento"
                )
                html(f"Usa {device}.", "p").classes("mute")
            if indexing and work.later:
                left = count(work.later, "foto", "fotos")
                html(
                    "Hay partes del disco que no se leen bien. Para no atascarse, deja"
                    f" {left} de esas zonas para el final.",
                    "p",
                ).classes("mute")
            if work.gpu_problem:
                html(
                    f"La tarjeta gráfica ha fallado: {escape(work.gpu_problem[:300])}", "p"
                ).classes("mute")
            with ui.element("div").classes("row").style("margin-top:22px"):
                if indexing:
                    stop = button("Parando…" if work.stopping else "Pausar", work.stop)
                    stop.props(remove="disabled") if not work.stopping else stop.props("disabled")
                elif pending:
                    text = "Empieza enseguida" if work.queued else "Procesar lo que falta"
                    start = button(text, work.start, "main")
                    if work.queued:
                        start.props("disabled")
                if not work.running:
                    button("Buscar fotos nuevas", work.check_folder)
            if work.error:
                html(f"Se ha parado por un error: {escape(work.error)}", "p").style(
                    "color:var(--bad); margin-top:16px"
                )
            if broken:
                unreadable(broken)

        def remaining(pending: int) -> str:
            if work.state == "scanning":
                return "Buscando fotos nuevas…"
            if work.state == "recognising":
                return "Reconociendo las caras…"
            if work.state == "starting":
                return "Preparando el reconocimiento…"
            if not pending:
                return ""
            left = work.seconds_left
            if left is None:
                return "El tiempo que falta se calcula al empezar."
            verb = "Quedan" if work.running else "Tardaría"
            rest = ", sin contar los vídeos" if work.videos_unknown else ""
            hours = "unas " if left >= 3600 else ""
            return f"{verb} {hours}{duration(left)}{rest}."

        def unreadable(broken: int) -> None:
            text = count(broken, "archivo no se puede leer", "archivos no se pueden leer")
            fold = button(text, show_unreadable, "plain disclose", "right").classes("gap")
            fold.props(f"aria-expanded={str(broken_seen).lower()}")
            if not broken_seen:
                return
            html(
                "Suelen ser fotos dañadas o copiadas a medias. El resto funciona igual. Si son"
                " muchas, haz una copia de seguridad de tus fotos cuanto antes.", "p",
            ).classes("mute").style("margin:4px 0 12px")  # fmt: skip
            if not work.running:
                button("Volver a intentarlo", work.retry_unreadable).style("margin-bottom:12px")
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
            if rows:
                html("Por año", "h2").classes("gap")
                html(
                    "".join(
                        f'<div title="{number(done)} de {number(total)}">'
                        f'<i style="--done:{done / total * 100:.1f}"></i>{year % 100:02}</div>'
                        for year, done, total in rows
                    )
                ).classes("coverage")

        @ui.refreshable
        def updates() -> None:
            here = f"Facefinder {version('facefinder')}"
            updater = lib.updater
            if not updater:
                html(here, "span").classes("mute")
                return
            if updater.ready:
                html(here, "span").classes("mute")
                button(f"Actualizar a la {updater.ready[0]}",
                       lambda: updater.install(app.shutdown), "main")  # fmt: skip
                return
            if updater.coming:
                state = f"Descargando la {updater.coming[0]}, {updater.coming[1]:.0%}"
            elif updater.looking:
                state = "Buscando una versión nueva…"
            else:
                state = "No se ha podido comprobar" if updater.failed else "Es la última versión"
            html(f"{here}. {state}.", "span").classes("mute")
            if not updater.looking:
                button("Buscar actualizaciones", updater.look)

        @ui.refreshable
        def boot() -> None:
            html("Al encender el ordenador", "h2").classes("gap")
            html("Si se abre solo, la tele tiene fotos sin que nadie se acuerde. Mientras el"
                 " ordenador esté apagado, la tele se queda en negro.",
                 "p").classes("mute").style("margin:4px 0 14px")  # fmt: skip
            switch({"No hacer nada": False, "Abrir Facefinder": True}, startup.is_on(), set_boot)

        def set_boot(on: bool) -> None:
            startup.set_on(on)
            boot.refresh()

        @ui.refreshable
        def places() -> None:
            html("Dónde están tus fotos", "h2").classes("gap")
            html("Facefinder mira las fotos y los vídeos de estas carpetas, y de las que tengan"
                 " dentro. Solo los mira: no los mueve, no los cambia y no los sube a internet.",
                 "p").classes("mute").style("margin:4px 0 14px")  # fmt: skip
            for folder in folders.list_folders(lib.con):
                with ui.element("div").classes("place"):
                    if folder.found:
                        detail = count(folder.photos, "foto o vídeo", "fotos y vídeos")
                        if not folder.photos and not work.running:
                            detail = "No hay fotos dentro. Comprueba que es la carpeta correcta"
                    else:
                        detail = "No la encuentro. Si está en un disco externo, conéctalo"
                    left_out = folders.list_ignored(lib.con, folder.id)
                    if left_out:
                        detail += "<br>Menos estas: " + escape(", ".join(left_out))
                    html(f"<b>{escape(str(folder.path))}</b><small>{detail}</small>")
                    here = (folder.id, "")
                    text = "Cerrar" if here in opened else "Elegir qué se usa"
                    if folder.photos or left_out:
                        button(text, lambda here=here: unfold(here)).props(
                            f"aria-expanded={str(here in opened).lower()}"
                        )
                    if not folder.found:
                        button("Está en otro sitio", lambda i=folder.id: relocate(i), "main")
                    button("Quitar", lambda i=folder.id: remove(i), "plain")
                if here in opened:
                    html("Quita la marca de lo que no quieras ver aquí. No se borra nada.",
                         "p").classes("mute")  # fmt: skip
                    with ui.element("div").classes("branches"):
                        branches(folder.id, "")
            button("Añadir otra carpeta", add).style("margin-top:10px")

        def branches(folder: int, path: str, used: bool = True) -> None:
            """Show the folders inside another one, and which are used."""
            for one in folders.list_subfolders(lib.con, folder, path):
                here, name = (folder, one.path), escape(one.path.rsplit("/", 1)[-1])
                included = used and not one.ignored
                with ui.element("div").classes("branch" if included else "branch out"):
                    if one.inside:
                        fold = button(f"Ver dentro de {name}", lambda here=here: unfold(here),
                                      "plain only small", "right")  # fmt: skip
                        fold.props(f"aria-expanded={str(here in opened).lower()}")
                    detail = count(one.photos, "foto o vídeo", "fotos y vídeos")
                    if included and one.left_out:
                        detail += f", {count(one.left_out, 'carpeta', 'carpetas')} sin usar"
                    html(f"<b>{name}</b><small>{detail if included else 'No se usa'}</small>")
                    if used:
                        box = (
                            ui.element("button")
                            .classes("tick")
                            .on("click", lambda _, one=one: include(folder, one))
                        )
                        box.props(
                            f"role=checkbox aria-checked={str(included).lower()}"
                            f' aria-label="Usar {name}"'
                        )
                if one.inside and here in opened:
                    with ui.element("div").classes("branches"):
                        branches(folder, one.path, included)

        def unfold(here: tuple[int, str]) -> None:
            opened.symmetric_difference_update({here})
            places.refresh()

        def include(folder: int, one: folders.Subfolder) -> None:
            folders.set_ignored(lib.con, folder, one.path, not one.ignored)
            changed()

        def changed() -> None:
            places.refresh()
            work.check_folder()

        async def pick(action: Callable[[Path], None]) -> None:
            """Ask for a folder and do something with it."""
            path = await ask_folder()
            if path:
                try:
                    action(path)
                except ValueError as error:
                    tell(str(error))
                changed()

        async def add() -> None:
            await choose_folder(lib)

        async def relocate(folder: int) -> None:
            await pick(lambda path: folders.move_folder(lib.con, folder, path))

        def remove(folder: int) -> None:
            folders.remove_folder(lib.con, folder)
            changed()

            def undo() -> None:
                folders.restore_folder(lib.con, folder)
                changed()

            tell("Ya no se usa esa carpeta. Las fotos siguen en su sitio.", "Deshacer", undo)

        async def pack() -> None:
            target = Path.home() / "Downloads" / "Facefinder para otro equipo.zip"
            tell("Preparando la copia…")
            await run.io_bound(export, target)
            tell(f"Copia guardada en {target.parent.name}.", "Abrir carpeta",
                 lambda: show_file(target))  # fmt: skip

        broken_seen = False
        opened: set[tuple[int, str]] = set()  # the folders whose inside is seen
        status()
        places()
        coverage()
        if lib.con.execute("SELECT 1 FROM faces WHERE embedding IS NULL LIMIT 1").fetchone():
            html("Las fotos sin procesar ya se pueden buscar, pero con los nombres del programa"
                 " antiguo, que fallan más.", "p").classes("mute gap")  # fmt: skip

        if sys.platform == "win32":
            boot()
        html("Otro equipo", "h2").classes("gap")
        html("Crea un archivo con el programa, los nombres y las caras, pero sin las fotos. En el "
             "otro equipo, descomprímelo, abre Facefinder y di dónde están allí las carpetas.",
             "p").classes("mute").style("margin:4px 0 14px")  # fmt: skip
        button("Preparar copia para otro equipo", pack)
        with ui.element("div").classes("row gap"):
            updates()

        def tick() -> None:
            nonlocal seen
            now = (
                work.state,
                work.running,
                work.queued,
                work.stopping,
                tuple(work.counts.values()),
                work.error,
            )
            if lib.updater:
                updates.refresh()
            if now != seen:
                seen = now
                status.refresh()
                coverage.refresh()
                if not work.running:
                    places.refresh()

        seen = None
        ui.timer(1, tick)
