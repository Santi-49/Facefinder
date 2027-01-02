"""The menu that moves a person to a family, with the right button on their face."""

from collections.abc import Callable
from html import escape

from nicegui import ui
from nicegui.events import GenericEventArguments

from . import db, families
from .shell import Library, button, html, tell


class FamilyMenu:
    """One menu for all the faces inside the element where it is created."""

    def __init__(
        self,
        lib: Library,
        changed: Callable[[], None],
        create: Callable[[int], None] | None = None,
        box: ui.dialog | None = None,
    ) -> None:
        self._lib, self._changed, self._create = lib, changed, create
        self._person: db.Person | None = None
        # It opens when it is full: if it opened empty, its place would not count with its height
        with box or ui.context_menu().props("no-parent-event").classes("family-menu") as self._menu:
            self._content = ui.element("div").classes("ask" if box else "")

    def add(self, face: ui.element, person: db.Person) -> None:
        """Open it with the right button on this face."""

        def show(event: GenericEventArguments) -> None:
            self._fill(person)
            self._menu.run_method("show", event.args)

        face.on("contextmenu.prevent", show, ["clientX", "clientY"])

    def open(self, person: db.Person) -> None:
        """Open it as a dialog, for whoever does not know about the right button."""
        self._fill(person)
        self._menu.open()

    def _fill(self, person: db.Person) -> None:
        self._person = person
        everyone = families.list_families(self._lib.con)
        now = next((family for family in everyone if person.id in family.people), None)
        self._content.clear()
        with self._content:
            html(f"¿En qué grupo va {escape(person.name)}?", "p").classes("mute")
            for family in everyone:
                if family is not now:
                    self._line(family.name, lambda name=family.name: self._move(name))
            if self._create:
                self._line("Nuevo grupo…", lambda: self._create(person.id))
            if now:
                self._line("Quitar del grupo", lambda: self._move(None))
            if now and not now.home:
                out = person.id in now.away
                text = "Que salga con el grupo" if out else "Que no salga con el grupo"
                self._line(text, lambda: self._set_away(not out))

    def _line(self, text: str, action: Callable[[], None]) -> None:
        def run() -> None:
            self._menu.close()
            action()

        button(text, run, "plain")

    def _move(self, name: str | None) -> None:
        families.move(self._lib.con, self._person.id, name)
        self._changed()
        where = f"está ahora en {name}" if name else "ya no está en ningún grupo"
        tell(f"{self._person.name} {where}.")

    def _set_away(self, away: bool) -> None:
        families.set_away(self._lib.con, self._person.id, away)
        self._changed()
