"""The page that prepares a disk: which one, what for, and that is all."""

import shutil
from html import escape
from pathlib import Path

from nicegui import run, ui

from . import backup, db
from .backup import BackupError
from .backup_page import copier_of
from .disk_page import Filler, disk_section, has_exfat, list_disks
from .disk_page import _size as write_size
from .eject import eject_button
from .shell import Library, ask_folder, button, count, html, info, number, page

USUAL = 2000  # photos for a television, which are enough for months and fit anywhere


def drive_page(lib: Library, only_television: bool = False) -> None:
    """Prepare a disk to keep the photos, to have them on the television, or for both."""
    copier, saver = copier_of(lib), lib.saver
    if saver:
        lib.filler = lib.filler or Filler(saver, lib.media)
    filler = lib.filler
    disks: list[tuple[Path, str]] = []
    place: Path | None = None
    in_television = False  # the disk is there, and the photos go through the network
    keeps, shows = not only_television, only_television or lib.has_television()
    plan: backup.Plan | None = None
    problem, choosing = "", False
    in_it: dict | None = None

    def there() -> dict | None:
        """Return the disk that is in the television now, if it can be used."""
        return in_it

    def look_in_television() -> dict | None:
        told = saver and saver.state()["disk"]
        return told if told and told["there"] and saver.disk_wish != "on" else None

    async def choose(path: Path) -> None:
        nonlocal place, in_television
        place, in_television = path, False
        await look()

    def choose_television() -> None:
        nonlocal in_television, place, plan
        in_television, place, plan = True, None, None
        section.refresh()

    async def pick() -> None:
        if path := await ask_folder():
            await choose(path)

    def forget() -> None:
        nonlocal place, in_television, plan, problem, choosing
        copier.text = ""
        if filler:
            filler.text = ""
        place, in_television, plan, problem, choosing = None, False, None, "", False
        section.refresh()

    async def look() -> None:
        """See what is missing in it."""
        nonlocal plan, problem
        plan, problem = None, ""
        section.refresh()
        if not keeps or not place:
            return
        asked = place

        def see() -> backup.Plan:
            con = db.connect(lib.database)
            try:
                return backup.look(con, asked)
            finally:
                con.close()

        try:
            found, said = await run.io_bound(see), ""
        except (BackupError, OSError) as error:
            found = None
            said = str(error) if isinstance(error, BackupError) else "No se puede leer ese disco."
        if asked == place and keeps:
            plan, problem = found, said
            section.refresh()

    def is_whole() -> bool:
        """Tell whether it is a disk and not one of its folders, that a television does not see."""
        return bool(place) and (place.is_mount() or place in [path for path, _ in disks])

    async def turn(what: str) -> None:
        nonlocal keeps, shows
        if what == "keeps":
            keeps = not keeps
        else:
            shows = not shows
        await look()

    def begin() -> None:
        chosen = bool(db.read_setting(lib.con, "disk_show", {}))  # it was said which photos
        original, most = saver.disk_original if saver else False, USUAL
        if chosen:
            most = saver.disk_most
        elif keeps and not in_television:
            most = 0  # those that are in the copy take no room
        if in_television:
            saver.use_disk(True, most, original)
            ui.navigate.to("/biblioteca")
            return
        target = place

        def fill() -> None:  # it may be in the thread that has made the copy
            filler.start(target, most, original)

        if keeps:
            copier.after, copier.bring = fill if shows and is_whole() else None, lib.media.away
            copier.copy(plan, True)
        else:
            fill()
        section.refresh()

    def which() -> None:
        html("Qué disco", "h2").classes("gap")
        if place or in_television:
            with ui.element("div").classes("place"):
                name = "El que está en la tele" if in_television else str(place)
                text = "Las fotos llegan por la red" if in_television else ""
                html(f"<b>{escape(name)}</b><small>{text}</small>")
                button("Cambiar", forget)
            return
        for path, name in disks:
            with ui.element("div").classes("place"):
                try:
                    free = f"{write_size(shutil.disk_usage(path).free)} libres"
                except OSError:  # it has just been unplugged, or it is damaged
                    continue
                if backup.find_copy(path):
                    free += ". Ya tiene una copia"
                html(f"<b>{escape(name)} ({path.drive or escape(str(path))})</b>"
                     f"<small>{free}</small>")  # fmt: skip
                button("Elegir", lambda path=path: choose(path), "main")
        if there():
            with ui.element("div").classes("place"):
                html("<b>El que está en la tele</b><small>Solo para la tele</small>")
                button("Elegir", choose_television, "main")
        if not disks:
            html("Conecta un disco o un USB a este ordenador y saldrá aquí.", "p").classes("mute")
        with ui.element("div").classes("row").style("margin-top:14px"):
            button("Elegir una carpeta", pick, "plain")
            button("Recuperar una copia de seguridad", lambda: ui.navigate.to("/copia"), "plain")

    def tick_row(what: str, on: bool, name: str, text: str) -> None:
        with ui.element("div").classes("place"):
            html(f"<b>{name}</b><small>{text}</small>")
            box = ui.element("button").classes("tick").on("click", lambda: turn(what))
            box.props(f'role=checkbox aria-checked={str(on).lower()} aria-label="{name}"')

    def what_for() -> None:
        html("Para qué" + info(
            "Con las dos cosas, la tele usa las fotos de la copia, sin repetirlas."
        ), "h2").classes("gap")  # fmt: skip
        tick_row("keeps", keeps, "Guardar mis fotos",
                 "Los originales, con los nombres y las caras")  # fmt: skip
        if saver and is_whole():
            tick_row("shows", shows, "Ponerlas en la tele con el ordenador apagado",
                     "Quien tenga el disco puede ver esas fotos")  # fmt: skip

    def summary() -> bool:
        """Say what is going to be copied. Return whether it can begin."""
        if problem:
            html(escape(problem), "p").props("role=status")
            return False
        if keeps and place and not plan:
            html("Mirando lo que ya tiene…", "p").classes("mute").props("role=status")
            return False
        if keeps and plan:
            many = count(len(plan.missing), "foto o vídeo", "fotos y vídeos")
            text = f"Se copian {many}: {write_size(plan.needed)}, y hay {write_size(plan.free)}"
            text = f"{text} libres." if plan.missing else "Tus fotos ya están todas."
            html(text, "p").style("margin-top:18px")
            if plan.away:
                html(f"{number(plan.away)} no se copian ahora: su disco no está conectado.",
                     "p").classes("mute")  # fmt: skip
            if not plan.fits:
                html("No caben todas. Usa otro disco, o pulsa «Elegir qué lleva».", "p")
        if shows and is_whole() and not has_exfat(place):
            html("Puede que tu tele no lea este disco." + info(
                "Está en formato NTFS, que muchas teles no leen. Con exFAT sí, pero cambiarlo borra"
                " todo lo que tenga."
            ), "p").style("margin-top:10px")  # fmt: skip
        return True

    def chosen() -> None:
        nonlocal choosing
        choosing = False
        section.refresh()

    def open_choice() -> None:
        nonlocal choosing
        choosing = True
        section.refresh()

    def progress(name: str, done: str, share: float, stop) -> None:
        with ui.element("div").classes("place gap"):
            html(f"<b>{name}</b><small role=status>{done}</small>")
            button("Parar", stop)
        html(f'<i style="width:{100 * share:.1f}%"></i>').classes("meter")
        html("Puedes seguir usando Facefinder. No desconectes el disco.", "p").classes("mute")

    @ui.refreshable
    def section() -> None:
        if copier.running:
            text = f"{write_size(copier.done)} de {write_size(copier.total)}"
            share = copier.done / copier.total if copier.total else 0
            progress("Guardando tus fotos", text, share, copier.stop)
            return
        if filler and filler.running:
            text = f"{number(filler.done)} de {number(filler.total)} fotos"
            share = filler.done / filler.total if filler.total else 0
            progress("Preparando las de la tele", text, share, filler.stop)
            return
        said = [text for text in (copier.text, filler and filler.text) if text]
        if said:
            for text in said:
                html(escape(text), "p").props("role=status").classes("gap")
            with ui.element("div").classes("row").style("margin-top:14px"):
                button("Vale", forget, "main")
                if used := copier.place or (filler and filler.disk):
                    eject_button(lib, used, forget)
            return
        which()
        if not (place or in_television):
            return
        if not in_television:
            what_for()
            if not (keeps or shows):
                return
        ready = summary()
        if choosing:
            html("Qué lleva para la tele", "h2").classes("gap")
            disk_section(lib, chosen)
            return
        with ui.element("div").classes("row").style("margin-top:18px"):
            if ready:
                button("Preparar el disco", begin, "main")
            if keeps and not in_television:
                button("Elegir qué se guarda",
                       lambda: ui.navigate.to(f"/copia?en={place}"), "plain")  # fmt: skip
            if in_television or shows and is_whole():
                button("Elegir qué sale en la tele", open_choice, "plain")

    seen: tuple = ()

    async def tick() -> None:
        nonlocal disks, seen, in_it
        # In another thread, as it may be choosing among all the photos
        in_it = await run.io_bound(look_in_television)
        now = (
            copier.running, copier.done // 10_000_000, copier.text,
            *((filler.running, filler.done // 5, filler.text) if filler else ()),
            bool(there()),
        )  # fmt: skip
        found = await run.io_bound(list_disks) if not (place or copier.running) else disks
        if (now, found) != (seen, disks) and not choosing:
            seen, disks = now, found
            section.refresh()

    with page(lib, "Biblioteca"), ui.element("div").classes("work"):
        html("Preparar un disco", "h1")
        html("Sirve uno que ya tenga cosas: no se tocan.", "p").classes("mute lead")
        section()
        ui.timer(1, tick)
