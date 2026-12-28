"""Choose which photos go to a disk. Everything is marked, and the user takes out some.

It is used twice in the same page, for the copy and for the television: see drive_page.py.
"""

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from html import escape

from nicegui import ui

from . import cloud, db
from .choice import Choice
from .folders import list_folders, list_subfolders
from .people import is_named
from .shell import Library, button, count, face_url, html, info, number, quoted

UNNAMED, NOBODY = "Gente sin nombre", "Sin nadie: paisajes, comida, cosas"


class Chooser:
    """What was chosen for one of them, and how it is changed."""

    def __init__(
        self, lib: Library, choice: Choice, on_change: Callable[[], None], is_copy: bool
    ) -> None:
        self.choice = choice
        self._lib, self._on_change, self._is_copy = lib, on_change, is_copy
        self._me = db.library(lib.con) or "first"
        self._opened: set[str] = set()  # the groups and folders whose inside is seen
        self._groups = self._list_groups()
        self._draw = ui.refreshable(self._draw_now)

    def _list_groups(self) -> list[tuple[str, list[tuple[int, str, int]]]]:
        """Return everyone with a name, by groups: their ids, names and faces."""
        if self._lib.saver:
            people, families = self._lib.saver.list_people()
            known = {one["id"]: (one["id"], one["name"], one["face"]) for one in people}
        else:
            known = {
                one.id: (one.id, one.name, one.cover)
                for one in self._lib.people() if is_named(one.name) and not one.hidden
            }  # fmt: skip
            families = []
        groups, seen = [], set()
        for family in families:
            some = [known[i] for i in family["people"] if i in known and i not in seen]
            seen.update(one[0] for one in some)
            groups.append((family["name"], some))
        groups.append(("Los demás", [one for i, one in known.items() if i not in seen]))
        return [(name, some) for name, some in groups if some]

    def tell(self) -> str:
        """Say in a few words what was taken out."""
        choice, parts = self.choice, []
        ours = choice.folders.get(self._me)
        if ours:
            left = len(list_folders(self._lib.con)) - len(ours["in"]) + len(ours["out"])
            parts += [count(left, "carpeta", "carpetas")] if left > 0 else []
        known = {one[0] for _, some in self._groups for one in some}
        if gone := len(known & set(choice.without)):
            parts.append(count(gone, "persona", "personas"))
        parts += [] if choice.unnamed else ["gente sin nombre"]
        parts += [] if choice.nobody else ["fotos sin nadie"]
        text = f"Sin {' ni '.join([', '.join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)}"
        said = [text] if parts else []
        if choice.years:
            first, last = choice.years
            said.append(f"De {first or 'siempre'} a {last if last < 9999 else 'hoy'}")
        return ". ".join(said)

    def draw(self) -> None:
        """Show what there is to choose."""
        self._draw()

    def _change(self, **what) -> None:
        self.choice = replace(self.choice, **what)
        self._draw.refresh()
        self._on_change()

    def _fold(self, key: str) -> None:
        self._opened.symmetric_difference_update({key})
        self._draw.refresh()

    def _tick(self, text: str, on: bool | None, change: Callable[[], None]) -> None:
        state = "mixed" if on is None else str(on).lower()
        box = ui.element("button").classes("tick").on("click", change)
        box.props(f"role=checkbox aria-checked={state} aria-label={quoted(text)}")

    def _open_button(self, key: str, text: str) -> None:
        here = key in self._opened
        button("Cerrar" if here else text, lambda: self._fold(key), "plain").props(
            f"aria-expanded={str(here).lower()}"
        )

    def _draw_now(self) -> None:
        self._folders()
        self._people()
        self._years()

    # The folders

    def _folders(self) -> None:
        html("Carpetas", "h3").classes("group")
        folders = list_folders(self._lib.con)
        ours = self.choice.folders.get(self._me) or {"in": [one.id for one in folders], "out": []}
        for folder in folders:
            on, key = folder.id in ours["in"], f"folder {folder.id}"
            inside = [one for one in ours["out"] if one.startswith(f"{folder.id}/")]
            with ui.element("div").classes("place"):
                name = folder.path.name or str(folder.path)
                many = count(folder.photos, "foto o vídeo", "fotos y vídeos")
                html(f"<b>{escape(name)}</b><small>{many}</small>")
                if on:
                    self._open_button(key, "Ver dentro")
                self._tick(name, None if on and inside else on,
                           lambda i=folder.id: self._turn_folder(ours, i))  # fmt: skip
            if on and key in self._opened:
                with ui.element("div").classes("branches"):
                    for one in list_subfolders(self._lib.con, folder.id):
                        if one.is_ignored:  # it is not used in the program either
                            continue
                        path = f"{folder.id}/{one.path}"
                        used = path not in ours["out"]
                        with ui.element("div").classes("branch" if used else "branch out"):
                            html(f"<b>{escape(one.path)}</b><small>{number(one.photos)}</small>")
                            self._tick(one.path, used, lambda p=path: self._turn_inside(ours, p))
        self._others()

    def _others(self) -> None:
        """Those of the other computers of the house, which a copy only has if it is asked."""
        sharing = self._lib.sharing
        every = sharing.folders() if sharing else {}
        there = {one.computer for one in cloud.list_house_folders(self._lib.con)}
        for computer, (name, some) in every.items():
            if not some or self._is_copy and computer not in there:
                continue
            ids = [one for one, _ in some]
            wanted = self.choice.folders.get(computer, {}).get("in", [] if self._is_copy else ids)
            for one, called in some:
                with ui.element("div").classes("place"):
                    html(f"<b>{escape(called)}</b><small>En {escape(name)}</small>")
                    self._tick(called, one in wanted,
                               partial(self._turn_other, computer, wanted, one, ids))  # fmt: skip

    def _keep_folders(self, computer: str, some: dict | None) -> None:
        folders = {one: told for one, told in self.choice.folders.items() if one != computer}
        self._change(folders=folders | ({computer: some} if some else {}))

    def _turn_folder(self, ours: dict, folder: int) -> None:
        inside = f"{folder}/"
        is_partial = any(one.startswith(inside) for one in ours["out"])
        out = [one for one in ours["out"] if not one.startswith(inside)]
        some = set(ours["in"])
        if not is_partial:  # else it becomes whole
            some ^= {folder}
        self._keep_ours({"in": sorted(some), "out": out})

    def _turn_inside(self, ours: dict, path: str) -> None:
        self._keep_ours(ours | {"out": sorted(set(ours["out"]) ^ {path})})

    def _keep_ours(self, some: dict) -> None:
        """Without anything taken out it is not said: so do the folders that are added later."""
        every = {one.id for one in list_folders(self._lib.con)}
        whole = not some["out"] and set(some["in"]) >= every
        self._keep_folders(self._me, None if whole else some)

    def _turn_other(self, computer: str, wanted: list[int], folder: int, every: list[int]) -> None:
        some = sorted(set(wanted) ^ {folder})
        usual = [] if self._is_copy else sorted(every)
        self._keep_folders(computer, None if some == usual else {"in": some, "out": []})

    # The people

    def _people(self) -> None:
        choice = self.choice
        everyone = [one[0] for _, some in self._groups for one in some]
        with ui.element("div").classes("row group-row"):
            html("Quién sale" + info(
                "Una foto va si sale alguien marcado, aunque salga más gente. A quien pongas nombre"
                " más adelante también va."
            ), "h3").classes("group")  # fmt: skip
            if len(everyone) > 1:
                none = set(everyone) <= set(choice.without)
                button("Marcar a todos" if none else "Quitar a todos",
                       lambda: self._turn(everyone, none), "plain")  # fmt: skip
        for name, some in self._groups:
            ids = [one[0] for one in some]
            on = [one for one in ids if one not in choice.without]
            key = f"group {name}"
            with ui.element("div").classes("place"):
                part = f"{len(on)} de " if len(on) < len(ids) else ""
                html(f"<b>{escape(name)}</b>"
                     f"<small>{part}{count(len(ids), 'persona', 'personas')}</small>")  # fmt: skip
                self._open_button(key, "Ver quién")
                self._tick(name, None if 0 < len(on) < len(ids) else bool(on),
                           partial(self._turn, ids, len(on) < len(ids)))  # fmt: skip
            if key in self._opened:
                self._faces(some)
        for text, on, field in (
            (UNNAMED, choice.unnamed, "unnamed"), (NOBODY, choice.nobody, "nobody"),
        ):  # fmt: skip
            with ui.element("div").classes("place"):
                html(f"<b>{text}</b>")
                self._tick(text, on, lambda f=field, on=on: self._change(**{f: not on}))

    def _faces(self, some: list[tuple[int, str, int]]) -> None:
        with ui.element("div").classes("strip pick"):
            for person, name, face in some:
                on = person not in self.choice.without
                one = ui.element("button").classes("who on" if on else "who none")
                one.props(f"aria-pressed={str(on).lower()}")
                with one.on("click", lambda _, i=person, on=on: self._turn([i], not on)):
                    html(f'<img src="{face_url(face)}" alt=""><b>{escape(name)}</b>').style(
                        "display:contents"
                    )

    def _turn(self, people: list[int], on: bool) -> None:
        self._change(without=self.choice.turn_people(people, on).without)

    # The years

    def _years(self) -> None:
        years = [y for (y,) in self._lib.con.execute(
            "SELECT DISTINCT year FROM photos WHERE year > 0 ORDER BY year")]  # fmt: skip
        if len(years) < 2:
            return
        first, last = self.choice.years or (0, 9999)
        html("Años", "h3").classes("group")
        with ui.element("div").classes("row"):
            for text, chosen, none, change in (
                ("Desde", first, 0, lambda y: self._set_years(y, last)),
                ("Hasta", last, 9999, lambda y: self._set_years(first, y)),
            ):
                word = "Desde el principio" if none == 0 else "Hasta hoy"
                options = f'<option value="{none}">{word}</option>' + "".join(
                    f'<option value="{y}"{" selected" if y == chosen else ""}>{text} {y}</option>'
                    for y in years
                )
                html(options, "select").classes("field").style("width:auto").props(
                    f'aria-label="{text}"'
                ).on(
                    "change", lambda e, change=change: change(int(e.args)),
                    js_handler="(e) => emit(e.target.value)",
                )  # fmt: skip

    def _set_years(self, first: int, last: int) -> None:
        first, last = min(first, last), max(first, last)
        self._change(years=None if (first, last) == (0, 9999) else (first, last))
