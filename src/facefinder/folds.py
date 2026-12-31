"""Groups of people that take one line until they are opened, one at a time."""

from collections.abc import Collection, Iterator, Set
from contextlib import contextmanager

from nicegui import ui

from .shell import Library, button, face_url, html

FACES = 3  # of a group, seen before opening it
FEW = 8  # chosen people that are seen without opening their group


class Folds:
    """The groups of a page. The one left open is still open when coming back."""

    def __init__(self, lib: Library, page: str) -> None:
        self._opened, self._page = lib.opened, page
        self._covers = {person.id: person.cover for person in lib.people()}
        self._parts: dict[str, tuple[ui.element, ui.element]] = {}
        self._box = ui.element("div").classes("folds")

    @contextmanager
    def add(
        self, name: str, people: Collection[int], chosen: Set[int] = frozenset()
    ) -> Iterator[None]:
        """Create a group, and fill it with what is seen once it is opened."""
        if self._page == "Personas":  # people are what one comes to see: the first group is open
            self._opened.setdefault(self._page, name)
        on = len(chosen & set(people))
        amount = f"{on} de {len(people)}" if 0 < on < len(people) else str(len(people))
        with self._box, ui.element("section") as section:
            pill = button(name, lambda: self._toggle(name), "fold")
            pill.classes("main" if on == len(people) > 0 else "some" if on else "")
            pill.props(f'data-amount="{amount}"')
            covers = [self._covers[i] for i in people if i in self._covers][:FACES]
            faces = "".join(f'<img src="{face_url(cover)}" alt="">' for cover in covers)
            with pill:
                html(faces, "span").classes("few")
            self._parts[name] = section, pill
            with ui.element("div").classes("inside"):
                yield
        self._show()

    def _toggle(self, name: str) -> None:
        self._opened[self._page] = "" if self._opened.get(self._page) == name else name
        self._show()

    def _show(self) -> None:
        for name, (section, pill) in self._parts.items():
            here = self._opened.get(self._page) == name
            section.classes(add="unfolded") if here else section.classes(remove="unfolded")
            pill.props(f"aria-expanded={str(here).lower()}")

    def chosen(self) -> ui.element:
        """Create the place for the chosen people, seen while everything is closed."""
        with self._box:
            return ui.element("div").classes("strip chosen")
