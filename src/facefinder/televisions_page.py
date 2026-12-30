"""The televisions of the house, among the rest of the devices: see settings.py."""

import logging
from html import escape

from nicegui import run, ui

from . import db, televisions
from .shell import (
    Library,
    ask_sure,
    ask_text,
    button,
    html,
    icon,
    info,
    menu,
    switch,
    tell,
)

log = logging.getLogger(__name__)

START = {"5 min": 5, "10 min": 10, "15 min": 15, "30 min": 30}
OFF = {"1 h": 60, "2 h": 120, "4 h": 240, "8 h": 480, "Nunca": 0}
LOOK_EVERY = 15  # seconds between two questions to all of them


def name_of(one: dict) -> str:
    """Return how a television is called."""
    return one["name"] or f"Tele {one['ip']}"


def describe(one: dict, is_showing: bool) -> str:
    """Say how a television is now."""
    if is_showing:
        return "Mostrando las fotos"
    if one["here"]:
        return "Conectada"
    where = f". Es del wifi {one['network']}" if one["network"] else ""
    return f"No está conectada{where}"


def televisions_section(lib: Library) -> None:
    """Show the televisions, and what is set once in each one."""
    if not lib.saver:
        return
    known: list[dict] | None = None
    showing: set[str] = set()

    def ask() -> tuple[list[dict], set[str]]:
        con = db.connect(lib.database)
        try:
            return televisions.look(con), set(lib.saver.list_showing())
        finally:
            con.close()

    @ui.refreshable
    def rows() -> None:
        if known is None:
            html("Buscando las teles…", "p").classes("mute empty")
        elif not known:
            html("Aún no hay ninguna. Vale cualquiera con Android TV o Google TV.", "p").classes(
                "mute empty"
            )
        for one in known or ():
            with ui.element("div").classes("place disk" + (" here" if one["here"] else "")):
                html(icon("tv")).style("display:contents")
                text = describe(one, one["ip"] in showing and one["here"])
                html(f"<b>{escape(name_of(one))}</b><small role=status>{escape(text)}</small>")
                with menu(f"Más de {name_of(one)}"):
                    button("Cambiar el nombre", lambda one=one: rename(one), "plain")
                    if one["here"]:
                        button("Cuándo se enciende y se apaga", lambda one=one: times(one), "plain")
                    button("Quitar", lambda one=one: forget(one), "plain")

    async def look() -> None:
        nonlocal known, showing
        found = await run.io_bound(ask)
        if found and found != (known, showing):
            known, showing = found
            rows.refresh()

    async def rename(one: dict) -> None:
        name = await ask_text("¿Cómo se llama esta tele?", name_of(one))
        if name:
            televisions.rename(lib.con, one["id"], name)
            await look()

    async def forget(one: dict) -> None:
        text = "Las fotos dejan de salir desde los ordenadores de casa. La app se queda en la tele."
        if await ask_sure(f"¿Quitar «{name_of(one)}»?", text, "Quitar"):
            televisions.forget(lib.con, one["id"])
            await look()

    async def times(one: dict) -> None:
        def read() -> tuple[dict, str]:
            try:
                return lib.connect_television(one["ip"]).look(), ""
            except Exception as error:  # it may be off, or not let this computer in
                log.info("The times of a television could not be read: %s", error)
                return {}, "La tele no contesta. Enciéndela y vuelve a probar."

        tell("Preguntando a la tele…")
        now, problem = await run.io_bound(read)
        if problem or not lib.connect_television:
            tell(problem)
            return

        async def change(key: str, value: int) -> None:
            now[key] = value
            choices.refresh()
            try:
                await run.io_bound(
                    lambda: lib.connect_television(one["ip"]).set_times(**{key: value})
                )
            except Exception as error:
                log.info("The times of a television could not be set: %s", error)
                tell("No se ha podido guardar en la tele. Vuelve a probar.")

        @ui.refreshable
        def choices() -> None:
            html("Las fotos empiezan sin tocar la tele", "h3").classes("group")
            switch(START, now.get("start"), lambda value: change("start", value))
            why = info("Cuenta desde la última vez que se tocó el mando.")
            html(f"Se apaga sola{why}", "h3").classes("group")
            switch(OFF, now.get("off"), lambda value: change("off", value))

        with ui.dialog() as dialog, ui.element("div").classes("sheet"):
            html(escape(name_of(one)), "h2")
            choices()
            with ui.element("div").classes("row").style("margin-top:22px"):
                button("Listo", dialog.close, "main")
        dialog.open()

    with ui.element("section").classes("devices").props("id=teles"):
        with ui.element("div").classes("top-row"):
            html("Teles" + info(
                "Ponen tus fotos cuando nadie las usa. Qué fotos salen se elige en Salvapantallas."
                " Las que ya has usado se encuentran solas, y su app se actualiza sola."
            ), "h2")  # fmt: skip
            button("Añadir tele", lambda: ui.navigate.to("/salvapantallas?guia=tele"))
        with ui.element("div").classes("card"):
            rows()
    ui.timer(0.1, look, once=True)
    ui.timer(LOOK_EVERY, look)
