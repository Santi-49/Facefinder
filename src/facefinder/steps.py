"""The first steps, seen in Fotos until they are done or somebody hides them."""

from nicegui import ui

from . import db, people
from .cloud import list_house_folders
from .shell import Library, button, html, icon

ENOUGH = 5  # people with a name
MOST = 90  # per cent of the photos
HIDDEN = "steps_hidden"  # in the settings


def _list(lib: Library) -> list[tuple[bool, str, str, str]]:
    """Return whether each step is done, what it is, how it goes, and where it is done."""
    pending, done = lib.work.counts[db.PENDING], lib.work.counts[db.DONE]
    if not pending + done:  # it may only see those of another computer
        done = sum(folder.photos for folder in list_house_folders(lib.con))
    named = sum(people.is_named(person.name) for person in lib.people())
    television = lib.con.execute("SELECT value FROM settings WHERE key = 'tv_ip'").fetchone()
    share = 100 * done // (done + pending) if done + pending else 0
    return [
        (share >= MOST, "Mirar tus fotos", f"{share} %", "/procesar"),
        (
            named >= ENOUGH,
            f"Poner nombre a {ENOUGH} personas",
            f"{min(named, ENOUGH)} de {ENOUGH}",
            "/personas?nombrar=1",
        ),
        (bool(television and television[0]), "Ver las fotos en la tele", "", "/salvapantallas"),
    ]


def first_steps(lib: Library) -> None:
    """Show what comes next to who has just begun."""

    def hide() -> None:
        with lib.con:
            lib.con.execute("INSERT OR REPLACE INTO settings VALUES (?, 'true')", (HIDDEN,))

    @ui.refreshable
    def card() -> None:
        steps = _list(lib)
        if db.read_setting(lib.con, HIDDEN, False):
            return
        if all(done for done, *_ in steps):
            hide()  # they do not come back when there are more photos
            return
        left = [(text, place) for done, text, _, place in steps if not done]
        if len(left) == 1:  # it does not need so much room
            with ui.element("section").classes("steps one"), ui.element("div").classes("row"):
                html(f'<a href="{left[0][1]}">{left[0][0].lower()}</a>')
                button("Ocultar", lambda: (hide(), card.refresh()), "plain")
            return
        with ui.element("section").classes("steps"):
            with ui.element("div").classes("row"):
                html("Primeros pasos", "h2")
                ui.element("span").classes("push")
                button("Ver el tutorial", lambda: ui.navigate.to("/tutorial"), "plain")
                button("Ocultar", lambda: (hide(), card.refresh()), "plain")
            html("".join(
                f'<li class="{"done" if done else ""}"><a href="{place}">'
                f"<i>{icon('check') if done else ''}</i><b>{text}</b>"
                f"<small>{'Hecho' if done else how}</small></a></li>"
                for done, text, how, place in steps
            ), "ol")  # fmt: skip

    card()
    before = _list(lib)

    def look() -> None:
        nonlocal before
        if before != (now := _list(lib)):
            before = now
            card.refresh()

    if not all(done for done, *_ in before) and not db.read_setting(lib.con, HIDDEN, False):
        ui.timer(4, look)
