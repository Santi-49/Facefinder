"""Groups of people: all in view, or in one line until they are opened if they are many."""

from collections.abc import Callable, Iterator, Set
from contextlib import contextmanager
from html import escape

from nicegui import ui

from .shell import Library, button, html, quoted

FEW = 8  # chosen people that are seen without opening their group
ALL_IN_VIEW = 16  # with more people, each group is opened to see them


class Folds:
    """The groups of a page. The one left open is still open when coming back."""

    def __init__(self, lib: Library, page: str, amount: int = ALL_IN_VIEW + 1) -> None:
        self._opened, self._page, self._flat = lib.opened, page, amount <= ALL_IN_VIEW
        self._parts: dict[str, tuple[ui.element, ui.element]] = {}
        self._box = ui.element("div").classes("folds flat" if self._flat else "folds")

    @contextmanager
    def add(
        self,
        name: str,
        people: Set[int],
        chosen: Set[int] = frozenset(),
        action: tuple[str, Callable] | None = None,
    ) -> Iterator[None]:
        """Create a group, and fill it with its people. The action is on all of them."""
        on = len(people & chosen)
        amount = f"{on} de {len(people)}" if 0 < on < len(people) else str(len(people))
        if self._flat:  # its name does the action
            with self._box, ui.element("section"):
                if action:
                    pill = button(name, action[1], "fold main" if on == len(people) > 0 else "fold")
                    pill.props(f"title={quoted(f'{action[0]}: {name}')}")
                else:
                    html(escape(name), "span").classes("btn fold")
                with ui.element("div").classes("inside"):
                    yield
            return
        with self._box, ui.element("section") as section:
            pill = button(name, lambda: self._toggle(name), "fold")
            pill.classes("main" if on == len(people) > 0 else "some" if on else "")
            pill.props(f'data-amount="{amount}"')
            self._parts[name] = section, pill
            with ui.element("div").classes("inside"):
                if action:
                    button(*action)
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
