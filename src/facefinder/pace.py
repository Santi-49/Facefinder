"""How something long goes: what is done, how quickly, and how long is left."""

import time
from collections import deque
from collections.abc import Callable
from html import escape

from nicegui import ui

from .shell import button, duration, html, number

RECENT = 120  # seconds that say how quickly it goes now
LEAST = 8  # seconds before saying how long is left, as at the beginning it is not known


def write_size(size: float) -> str:
    """Write some bytes as people say them."""
    big = size >= 1e9
    return f"{size / (1e9 if big else 1e6):.{1 if size < 1e10 and big else 0}f}".replace(
        ".", ","
    ) + (" GB" if big else " MB")


class Pace:
    """Measures how quickly something goes, by what it has done lately."""

    def __init__(self, now: Callable[[], float] = time.monotonic, recent: float = RECENT) -> None:
        self._now, self._recent = now, recent
        self._steps: deque[tuple[float, float]] = deque()

    def note(self, done: float) -> None:
        """Take note of how much is done. It can be told as often as wanted."""
        now = self._now()
        if self._steps and now - self._steps[-1][0] < 1:
            return
        self._steps.append((now, done))
        while now - self._steps[0][0] > self._recent:
            self._steps.popleft()

    @property
    def speed(self) -> float:
        """Return how much it does in a second, or 0 while it is not known."""
        if len(self._steps) < 2 or self._steps[-1][0] - self._steps[0][0] < LEAST:
            return 0
        (began, before), (_, done) = self._steps[0], self._steps[-1]
        return (done - before) / (max(self._now(), began + LEAST) - began)  # also if it has stopped

    def left(self, done: float, total: float) -> float | None:
        """Return how many seconds are left, or nothing while it is not known."""
        speed = self.speed
        return max(0.0, total - done) / speed if speed > 0 else None


def say(done: float, total: float, pace: Pace, in_bytes: bool = True) -> str:
    """Say how it goes, in a line."""
    if not done:
        return "Preparándolo. Puede tardar un poco en empezar."
    share = min(99, int(100 * done / total)) if total > done else 100
    much = f"{write_size(done)} de {write_size(total)}"
    if not in_bytes:
        much = f"{number(int(done))} de {number(int(total))} fotos"
    left = pace.left(done, total)
    if total <= done:
        when = "Acabando"
    else:
        when = "Calculando cuánto queda" if left is None else f"Quedan {duration(left)}"
        when = when.replace("Quedan menos", "Queda menos").replace(
            "Quedan 1 minuto", "Queda 1 minuto"
        )
        if left is not None and in_bytes:
            when += f", a {write_size(pace.speed)} por segundo"
    return f"{share} %. {when}. {much}"


def meter(name: str, one, in_bytes: bool = True, stop: str = "Parar") -> Callable[[], None]:
    """Show how something goes, with a button to stop it. Return what brings it up to date.

    Only the text and the bar change: a button that is drawn again may be missed.
    """
    with ui.element("div").classes("place"):
        with ui.element("div"):
            html(f"<b>{escape(name)}</b>")
            text = html("", "small").props("role=status")
            more = html("", "small")
        ends = button(stop, one.stop)
        with ends:
            leaving = html("Parando…", "span").classes("label")
        words = ends.default_slot.children[0]
    bar = html("").classes("meter")

    def refresh() -> None:
        stopping = one.stopping
        words.set_visibility(not stopping)
        leaving.set_visibility(stopping)
        ends.props(add="disabled") if stopping else ends.props(remove="disabled")
        step, share = getattr(one, "step", ""), min(1, one.done / one.total) if one.total else 0
        if step:  # it is not known by the photos
            share = one.step_share
            step += f": {int(100 * share)} %" if share else "…"
        text.set_content(step or say(one.done, one.total, one.pace, in_bytes))
        more.set_content(escape(getattr(one, "detail", "")))
        bar.classes(add="" if share else "busy", remove="busy" if share else "")
        bar.set_content(f'<i style="width:{100 * share if share else 30:.1f}%"></i>')

    refresh()
    return refresh
