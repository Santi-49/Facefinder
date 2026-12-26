"""The photos that are used, and the settings of the program itself."""

import re
import sys
from collections.abc import Callable
from html import escape
from importlib.metadata import version
from pathlib import Path

from nicegui import app, run, ui

from . import config, folders, move, startup
from .disk_page import disk_section
from .export import export
from .nearby import Computer, computer_name, set_computer_name
from .pages import choose_folder
from .saver_web import local_address
from .shell import Library, ask_folder, button, count, html, page, switch, tell, text_field
from .update import restart
from .viewer import show_file

GUIDE = "https://github.com/Santi-49/Facefinder/blob/main/docs/ayuda.md"
RAW_GUIDE = "https://raw.githubusercontent.com/Santi-49/Facefinder/main/docs/ayuda.md"


def last_error(log: str) -> str:
    """Return the kind of the last error, without its text, which may have names or folders."""
    kinds = re.findall(r"^(?:\w+\.)*(\w+(?:Error|Exception))\b", log, re.MULTILINE)
    return kinds[-1] if kinds else ""


def question(log: str) -> str:
    """Return what to say to an assistant so that it can help."""
    error = last_error(log)
    return (
        f"Ayúdame a usar Facefinder {version('facefinder')} en Windows. Lee antes su guía:"
        f" {RAW_GUIDE}\nExplícamelo paso a paso, con los nombres de los botones que pone allí, y no"
        " te inventes ninguno. Si la guía no lo resuelve, dímelo.\n"
        + (f"El último error del programa ha sido {error}.\n" if error else "")
        + "Mi duda es: "
    )


def copy_question() -> None:
    """Leave the question ready to be pasted."""
    log = config.CACHE_DIR / "facefinder.log"
    ui.clipboard.write(question(log.read_text("utf-8", "replace") if log.exists() else ""))
    tell("Copiado. Pégalo en el asistente y escribe tu duda al final.")


def library_page(lib: Library) -> None:
    """Show where the photos are, and choose which are used."""
    work = lib.work
    with page(lib, "Biblioteca"), ui.element("div").classes("work"):

        @ui.refreshable
        def places() -> None:
            html("Dónde están tus fotos", "h1")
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
            name = "Facefinder para otro equipo.zip"
            try:
                target = folders.place_for_copies(lib.con, name, Path.home() / "Downloads")
            except ValueError as error:
                tell(str(error))
                return
            tell("Preparando la copia…")
            await run.io_bound(export, target)
            tell(f"Copia guardada en {target.parent.name}.", "Abrir carpeta",
                 lambda: show_file(target))  # fmt: skip

        @ui.refreshable
        def others() -> None:
            html("Otros ordenadores de casa", "h2").classes("gap")
            if looking:
                html("Buscándolos en el wifi…", "p").classes("mute")
                return
            computers = lib.nearby.computers.values() if lib.nearby else ()
            if not computers:
                html("Aquí salen los que tengan Facefinder abierto con el salvapantallas encendido,"
                     " en el mismo wifi.", "p").classes("mute")  # fmt: skip
            for other in computers:
                with ui.element("div").classes("place"):
                    detail = "Está poniendo fotos en la tele" if other.watching else "Encendido"
                    if asked == other.id:
                        detail = "Acéptalo en ese ordenador. Sale un aviso en una esquina"
                    html(f"<b>{escape(other.name)}</b><small>{detail}</small>")
                    if asked != other.id:
                        button("Ver aquí", lambda other=other: enter(other))
            button("Buscar otra vez", search).style("margin-top:14px")

        async def search() -> None:
            nonlocal looking
            if not lib.nearby or looking:
                return
            looking = True
            others.refresh()
            await run.io_bound(lib.nearby.look, local_address())
            looking = False
            others.refresh()

        async def enter(other: Computer) -> None:
            nonlocal asked
            here = ui.context.client  # as the button that was pressed is drawn again
            if not lib.nearby.key(other.id):
                asked = other.id
                others.refresh()
                try:
                    allowed = await run.io_bound(lib.nearby.join, other)
                except (OSError, ValueError, KeyError):
                    allowed = False
                asked = ""
                others.refresh()
                if not allowed:
                    with here:
                        tell(f"{other.name} no ha dejado ver sus fotos.")
                    return
            with here:
                ui.navigate.to(f"/otro/{other.id}")

        looking, asked = False, ""
        opened: set[tuple[int, str]] = set()  # the folders whose inside is seen
        places()
        others()
        disk_section(lib)
        html("Llevarlo a otro ordenador", "h2").classes("gap")
        html("Crea un archivo con el programa, los nombres y las caras, pero sin las fotos. En el "
             "otro, descomprímelo, abre Facefinder y di dónde están allí las carpetas.",
             "p").classes("mute").style("margin:4px 0 14px")  # fmt: skip
        button("Preparar la copia", pack)
        ui.timer(0.1, search, once=True)

        def tick() -> None:
            nonlocal ran
            if ran and not work.running:
                places.refresh()  # it has just counted them again
            ran = work.running

        ran = work.running
        ui.timer(1, tick)


def other_page(lib: Library, computer: str) -> None:
    """Show what another computer is putting on its television."""
    other = lib.nearby and lib.nearby.computers.get(computer)
    if not other or not lib.nearby.key(computer):
        ui.navigate.to("/biblioteca")
        return
    with page(lib, ""):
        ui.element("iframe").classes("other").props(
            f'src="/pantalla/{computer}/" allow="fullscreen; autoplay" title="{escape(other.name)}"'
        )


def bring_before() -> None:
    """Offer to go on with what was done before in a folder, if there is one."""
    found = move.find_folder()
    if not found:
        return

    async def bring() -> None:
        box.set_visibility(False)
        tell("Trayendo tus datos. Al acabar, Facefinder se cierra y se vuelve a abrir.")
        try:
            await run.io_bound(move.bring, found)
        except (ValueError, OSError) as error:
            tell(str(error))
            box.set_visibility(True)
            return
        restart(app.shutdown)

    with ui.element("div") as box:
        html("Lo de antes", "h2").classes("gap")
        html(f"Ya usabas Facefinder en {escape(str(found))}. Puedes traer los nombres, las caras y"
             " los ajustes. Allí no se cambia nada.", "p").classes("mute")  # fmt: skip
        button("Traerlo", bring).style("margin-top:14px")


def settings_page(lib: Library) -> None:
    """Show the settings that are not about the photos or the television."""
    with page(lib, "Ajustes"), ui.element("div").classes("work"):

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
        def updates() -> None:
            html("Versión", "h2").classes("gap")
            here = f"Facefinder {version('facefinder')}"
            updater = lib.updater
            if not updater:
                html(here, "span").classes("mute")
                return
            html(f"{here}. {updater.text}", "p").classes("mute").props("role=status")
            if updater.coming:
                html(f'<i style="width:{updater.coming[1]:.1%}"></i>').classes("meter")
            with ui.element("div").style("margin-top:14px"):
                if updater.ready:
                    button("Actualizar ahora", lambda: updater.install(app.shutdown), "main")
                elif not updater.looking:
                    button("Buscar actualizaciones", updater.look)

        html("Ajustes", "h1")
        html("Nombre de este ordenador", "h2").classes("gap")
        html("Así lo ven los otros ordenadores de casa.", "p").classes("mute")
        name = text_field(
            lambda text: set_computer_name(lib.con, text),
            'maxlength=40 aria-label="Nombre de este ordenador"',
            computer_name(lib.con),
        )
        name.style("margin-top:12px; max-width:340px")
        if sys.platform == "win32":
            boot()
        if config.FROZEN and move.is_new(lib.con):
            bring_before()
        updates()
        if lib.updater:
            seen = lib.updater.text

            def tick() -> None:
                nonlocal seen
                updater = lib.updater
                now = updater.text
                if now != seen:  # else a click could fall on a button that is being replaced
                    seen = now
                    updates.refresh()

            ui.timer(1, tick)
        html("Ayuda", "h2").classes("gap")
        html("Copia un texto con la guía de Facefinder, pégalo en ChatGPT, Claude u otro"
             " asistente y escribe tu duda al final. No lleva fotos, nombres ni carpetas.",
             "p").classes("mute").style("margin:4px 0 14px")  # fmt: skip
        with ui.element("div").classes("row"):
            button("Copiar para un asistente", copy_question)
            button("Leer la guía", lambda: ui.navigate.to(GUIDE, new_tab=True), "plain")
        html("Lo de la tele, los móviles y el PIN está en Salvapantallas.", "p").classes("mute gap")
