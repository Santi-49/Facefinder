"""The photos that are used, and the settings of the program itself."""

import asyncio
import json
import logging
import re
import sqlite3
import sys
from collections.abc import Callable
from html import escape
from importlib.metadata import version
from pathlib import Path
from urllib.parse import quote

from nicegui import run, ui

from . import (
    awake,
    cloud,
    config,
    copies,
    db,
    drives,
    externals,
    folders,
    idle,
    move,
    notices,
    register,
    remind,
    report,
    starts,
    startup,
    sync,
    vault,
)
from .backup_page import backup_section, is_soon
from .disk_page import disk_section
from .eject import eject_button
from .nearby import Computer, computer_name, set_computer_name
from .pages import choose_folder
from .pairing import pair_with
from .saver_web import local_address
from .share import FAR, HOUSE_PHOTOS, HOUSE_THUMBS
from .shell import (
    Library,
    ask_folder,
    ask_sure,
    ask_text,
    ask_who,
    button,
    count,
    html,
    icon,
    info,
    menu,
    number,
    page,
    switch,
    tell,
    text_field,
)
from .televisions_page import televisions_section
from .update import restart
from .viewer import open_file, show_file

log = logging.getLogger(__name__)

GUIDE = "https://github.com/Santi-49/Facefinder/blob/main/docs/ayuda.md"
RAW_GUIDE = "https://raw.githubusercontent.com/Santi-49/Facefinder/main/docs/ayuda.md"

SETTLE = 1  # seconds without choosing folders before counting and looking for photos again
MOST_NAMED = 24  # folders, of those that are not used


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
    turns, saving = 0, asyncio.Lock()
    told: dict[str, tuple] = {}  # what is said of each disk, and where
    seen: tuple = lib.is_copying(), is_soon(lib) or lib.paused
    with page(lib, "Dispositivos"):

        @ui.refreshable
        def places() -> None:
            with ui.element("div").classes("top-row"):
                html("Este ordenador" + info(
                    "Se miran estas carpetas y las que tengan dentro. Solo se miran: las fotos no"
                    " se mueven, no se cambian y no se suben a internet."
                ), "h2")  # fmt: skip
                button("Añadir carpeta", add)
            in_disks = {folder for disk in lib.externals for folder in disk.folders}
            mine = [one for one in folders.list_folders(lib.con) if one.id not in in_disks]
            with ui.element("div").classes("card"):
                for folder in mine:
                    show_folder(folder)
                if not mine:
                    html("No hay ninguna carpeta en este ordenador.", "p").classes("mute empty")

        def redraw() -> None:
            places.refresh()
            disks.refresh()

        def show_folder(folder: folders.Folder, unplugged: bool = False) -> None:
            """Show a folder and what can be done with it."""
            sharing = bool(lib.sharing and lib.sharing.pairs())
            with ui.element("div").classes("place"):
                if folder.found:
                    detail = count(folder.photos, "foto o vídeo", "fotos y vídeos")
                    if not folder.photos and not work.running:
                        detail = "No hay fotos dentro. Comprueba que es la carpeta correcta"
                elif drives.is_left(folder.path):
                    detail = "Facefinder no usa este disco. Ya lo puedes expulsar"
                elif unplugged:
                    detail = count(folder.photos, "foto o vídeo", "fotos y vídeos")
                else:
                    detail = "No la encuentro. Si está en un disco externo, conéctalo"
                if sharing and (told := say_who(folder.id)):
                    detail += f". {escape(told)}"
                left_out = folders.list_ignored(lib.con, folder.id)
                if left_out:
                    names = ", ".join(left_out[:MOST_NAMED])
                    if rest := len(left_out) - MOST_NAMED:
                        names += f" y {number(rest)} más" if rest > 0 else ""
                    many = count(len(left_out), "carpeta sin usar", "carpetas sin usar")
                    detail += f"<br>{many}{info(names)}"
                name = folder.path.name or str(folder.path)
                html(f"<b>{escape(name)}{info(str(folder.path))}</b><small>{detail}</small>")
                here = (folder.id, "")
                text = "Cerrar" if here in opened else "Elegir carpetas"
                if folder.photos or left_out:
                    button(text, lambda here=here: unfold(here)).props(
                        f"aria-expanded={str(here in opened).lower()}"
                    )
                if drives.is_left(folder.path):
                    button("Volver a usarlo", lambda path=folder.path: use(path), "main")
                elif not folder.found and not unplugged:
                    button("Está en otro sitio", lambda i=folder.id: relocate(i), "main")
                with menu(f"Más de {folder.path.name or folder.path}"):
                    if sharing:
                        button("Compartir", lambda f=folder: choose_who(f), "plain")
                    if folder.found and not drives.is_left(folder.path):
                        eject_button(lib, folder.path, redraw)
                    if unplugged:
                        button("Está en otro sitio", lambda i=folder.id: relocate(i), "plain")
                    button("Quitar", lambda i=folder.id: remove(i), "plain")
            if here in opened:
                html("Quita la marca de lo que no quieras ver aquí. No se borra nada."
                     + info("Lo que ocultas en Windows tampoco se ve aquí, pero sí entra en la"
                            " copia de seguridad."), "p").classes("mute")  # fmt: skip
                with ui.element("div").classes("branches"):
                    branches(folder.id, "")

        @ui.refreshable
        def disks() -> None:
            """Show each disk that comes and goes, with what there is in it."""
            told.clear()
            with ui.element("div").classes("top-row"):
                html("Discos" + info(
                    "Discos externos y memorias USB de toda la casa, estén donde estén. Pueden"
                    " tener fotos, una copia de seguridad o las fotos de la tele. Conéctalos en"
                    " cualquier ordenador de casa: no hay que configurar nada."
                ), "h2")  # fmt: skip
                button("Añadir disco", lambda: ui.navigate.to("/disco"))
                with menu("Más de los discos"):
                    recover = lambda: ui.navigate.to("/copia?recuperar=1")  # noqa: E731
                    button("Recuperar una copia", recover, "plain")
                    button("Código de recuperación", lambda: ask_recovery(lib), "plain")
            with ui.element("div").classes("card"):
                backup_section(lib)
                show_disks()
                show_strangers()
                if not lib.externals and not (lib.disks and lib.disks.strangers):
                    html("Conecta uno para guardar una copia de tus fotos.", "p").classes(
                        "mute empty"
                    )

        def show_disks() -> None:
            by_id = {folder.id: folder for folder in folders.list_folders(lib.con)}
            for disk in lib.externals:
                with ui.element("div").classes("place disk" + (" here" if disk.here else "")):
                    html(icon("disk")).classes("bare")
                    told[disk.id] = disk, html(tell_disk(disk))
                    if copies.is_copying_in(lib, disk):
                        button("Ver", lambda: ui.navigate.to("/procesar#copy"))
                    copies.bring_button(lib, disk, disks.refresh)
                    with menu(f"Más de {disk.name}"):
                        if disk.copy and disk.here:
                            place = quote(disk.root)
                            change = lambda p=place: ui.navigate.to(f"/disco?en={p}")  # noqa: E731
                            button("Modificar la copia o la tele", change, "plain")
                            see = lambda p=place: ui.navigate.to(f"/copia?en={p}")  # noqa: E731
                            button("Revisar la copia", see, "plain")
                        if copies.find_left(lib, disk):
                            button("Dejar la copia a medias", leave_copy, "plain")
                        button("Cambiar el nombre", lambda disk=disk: rename_disk(disk), "plain")
                        if lib.disks and disk.here and disk.root in lib.disks.strangers:
                            theirs = lambda r=disk.root: take_over(r)  # noqa: E731
                            button("Usarlo en esta casa", theirs, "plain")
                        if lib.disks and not disk.here:
                            gone = lambda disk=disk: lose_disk(disk)  # noqa: E731
                            button("Ya no tengo este disco", gone, "plain")
                with ui.element("div").classes("in-disk"):
                    for folder in disk.folders:
                        if folder in by_id:
                            show_folder(by_id[folder], not disk.here)

        def show_strangers() -> None:
            """Those that were written by the computers of another house."""
            ours = {disk.root for disk in lib.externals if disk.here}
            for root, name in dict(lib.disks.strangers if lib.disks else {}).items():
                if root in ours:  # it is used here too, and its row says it
                    continue
                with ui.element("div").classes("place disk"):
                    html(icon("disk")).classes("bare")
                    called = f"<b>{escape(name or 'Disco')}{info(STRANGER)}</b>"
                    html(f"{called}<small>Es de otra casa</small>")
                    with menu(f"Más de {name or 'este disco'}"):
                        button("Tengo el código de recuperación", ask_code, "plain")
                        button("Usarlo en esta casa", lambda r=root: take_over(r), "plain")

        async def ask_code() -> None:
            if not (text := await ask_text("¿Cuál es el código de recuperación?")):
                return
            if vault.read_code(lib.con, text):
                tell("Hecho. El disco aparecerá en unos segundos.")
            else:
                tell("Ese código no es correcto. Revísalo y prueba otra vez.")

        async def take_over(root: str) -> None:
            if await ask_sure(
                "¿Usar este disco en esta casa?",
                "Sus fotos y sus copias no se tocan. La otra casa dejará de reconocerlo.",
                "Usarlo",
            ):
                await run.io_bound(lib.disks.take_over, Path(root))
                disks.refresh()

        async def lose_disk(disk: externals.External) -> None:
            if await ask_sure(
                f"¿Quitar {disk.name}?",
                "Deja de salir en todos los ordenadores de casa, y también las fotos que solo"
                " estén en él. En el disco no se borra nada: si lo conectas, vuelve.",
                "Quitarlo",
                takes_out=True,
            ):
                lib.disks.forget(lib.con, disk)
                lib.externals = [one for one in lib.externals if one.id != disk.id]
                redraw()

        def leave_copy() -> None:
            remind.leave_left(lib.con)
            lib.paused = ""
            disks.refresh()

        def tell_disk(disk: externals.External) -> str:
            return f"<b>{escape(disk.name)}</b><small>{describe_disk(disk)}</small>"

        def list_plugged() -> list:
            some = [
                (disk.id, disk.name, disk.here, disk.where, lib.is_on(disk.place), disk.photos)
                for disk in lib.externals
            ]
            return [*some, *(lib.disks.strangers if lib.disks else ())]

        def follow() -> None:
            """Bring up to date how the copy goes, without drawing the buttons again."""
            nonlocal seen
            now = lib.is_copying(), is_soon(lib) or lib.paused
            if now != seen:
                seen = now
                disks.refresh()
            elif lib.is_copying() or lib.paused:
                for disk, line in told.values():
                    line.set_content(tell_disk(disk))

        def describe_disk(disk: externals.External) -> str:
            text = "Conectado" if disk.here else "No está conectado"
            if lib.disks and disk.uid:
                text = escape(lib.disks.say_where(disk))
            elif lib.disks and disk.here and disk.root in lib.disks.strangers:
                text += ". Lo ha usado otra casa" + info(STRANGER)
            if disk.copy:
                text += f". {escape(copies.describe(lib, disk))}"
            elif disk.photos and not disk.folders:
                text += f". {count(disk.photos, 'foto', 'fotos')}"
            if disk.is_tv:
                text += ". Fotos para la tele"
            return text

        async def rename_disk(disk: externals.External) -> None:
            name = await ask_text("¿Cómo se llama este disco?", disk.name)
            if name and name != disk.name:
                if disk.uid:
                    register.decide(lib.con, disk.uid, name)
                else:
                    externals.rename(lib.con, disk.id, name)
                disk.name = name
                disks.refresh()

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
                            .on(
                                "click",
                                lambda e, one=one: include(folder, one.path, e.args),
                                js_handler="(e) => emit(turnTick(e.currentTarget))",
                            )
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
            redraw()

        async def include(folder: int, path: str, used: bool) -> None:
            """Use a folder or not. The mark changes before, and the rest waits for the last."""
            nonlocal turns
            turns += 1
            turn = turns

            def save() -> None:
                con = db.connect(lib.database)  # one of its own, as it works in another thread
                try:
                    folders.set_ignored(con, folder, path, not used)
                finally:
                    con.close()

            async with saving:  # in the order they were pressed
                await run.io_bound(save)
            await asyncio.sleep(SETTLE)
            if turn == turns:
                changed()

        def say_who(folder: int) -> str:
            """Say who knows of a folder, unless it is all the house, which is the usual thing."""
            some = lib.sharing.shared_with(folder)
            if some is None:
                return ""
            pairs = lib.sharing.pairs()
            names = [pairs[one]["name"] for one in some]
            text = " y ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
            return f"Compartida solo con {text}" if some else "Solo en este ordenador"

        async def choose_who(folder: folders.Folder) -> None:
            if await ask_who(lib, folder):
                redraw()
                tell("Guardado. Lo que otro ordenador ya sabía se queda allí.")

        def use(path: Path) -> None:
            drives.use_again(path)
            changed()

        def changed() -> None:
            redraw()
            work.look_again()  # also if it is already looking, as it may have passed by there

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
                try:
                    folders.restore_folder(lib.con, folder)
                except ValueError as error:
                    tell(str(error))
                changed()

            tell("Ya no se usa esa carpeta. Las fotos siguen en su sitio.", "Deshacer", undo)

        @ui.refreshable
        def others() -> None:
            pairs = lib.sharing.pairs() if lib.sharing else {}
            with ui.element("div").classes("top-row"):
                html("Otros ordenadores" + info(
                    "Los ordenadores de una casa comparten los nombres, los grupos, los viajes, la"
                    " tele y lo que ya se ha mirado, para no repetirlo. Se ponen al día solos"
                    " cuando están abiertos en el mismo wifi."
                ), "h2")  # fmt: skip
                if not looking:
                    button("Añadir ordenador", search)
                if pairs:
                    with menu("Más de la casa"):
                        button("Salir de esta casa", leave, "plain")
            with ui.element("div").classes("card"):
                show_others(pairs)

        def show_others(pairs: dict) -> None:
            computers = lib.nearby.computers.values() if lib.nearby else ()
            for computer, pair in pairs.items():
                is_on = not lib.sharing.is_off(computer)
                with ui.element("div").classes("place disk" + (" here" if is_on else "")):
                    html(icon("computer")).classes("bare")
                    now = lib.sharing.said.get(computer, "Buscándolo…")
                    going = lib.sharing.going
                    if going and going.name == pair["name"]:
                        now = f"Sincronizando, {going.share:.0%}".replace("%", " %")
                    elif computer in lib.sharing.sending():
                        now = "Le está llegando lo procesado aquí"
                    which, ours = lib.sharing.versions.get(computer, ""), version("facefinder")
                    if which and which != ours:
                        now = now.rstrip(".…") + ". Tiene otra versión"
                    details = [f"Tiene la versión {which}, y este la {ours}."] if which else []
                    if now.startswith(FAR):
                        details = ["Puede estar apagado, con Facefinder cerrado o en otro wifi. Al"
                                   " volver se pone al día solo.", *details]  # fmt: skip
                    if depends := say_missing(*missing.get(computer, (0, 0)), len(pairs)):
                        details = [depends, *details]
                    html(f"<b>{escape(pair['name'])}</b><small role=status>{escape(now)}"
                         f"{info(chr(10).join(details)) if details else ''}</small>")  # fmt: skip
                    with menu(f"Más de {pair['name']}"):
                        button("Quitar de la casa", lambda c=computer: part(c), "plain")
            for ask in sync.questions(lib.con) if pairs and sync.is_on(lib.con) else []:
                with ui.element("div").classes("place"):
                    html(f"<b>¿{escape(ask.name)} es la misma persona en los dos?</b>"
                         "<small>Se llaman igual, pero no se parecen</small>")  # fmt: skip
                    button("Sí", lambda ask=ask: same(ask), "main")
                    button("No, cambiar el nombre", lambda ask=ask: rename(ask))
            if looking:
                html("Buscando otros en el wifi…", "p").classes("mute empty")
                return
            computers = [one for one in computers if one.id not in pairs]
            if not computers and not pairs:
                html(
                    "Abre Facefinder en el otro ordenador, con el mismo wifi, y saldrá aquí.", "p"
                ).classes("mute empty")
            for other in computers:
                with ui.element("div").classes("place"):
                    detail = "Está poniendo fotos en la tele" if other.watching else "Abierto"
                    if other.house:
                        detail += f". Es de «{escape(other.house)}»"
                    if asked == other.id:
                        detail = "Acéptalo en ese ordenador. Sale un aviso en una esquina"
                        detail += f", con el número {code}" if code else ""
                    html(f"<b>{escape(other.name)}</b><small>{detail}</small>")
                    if asked != other.id:
                        button("Emparejar", lambda other=other: join(other), "main")

        @ui.refreshable
        def others_photos() -> None:
            """Choose whether the photos of the others are seen here."""
            if not (lib.sharing and lib.sharing.pairs()):
                return
            seen = lib.sharing.shows_house(lib.con)
            many = sum(one.photos for one in cloud.list_house_folders(lib.con))
            small = db.read_setting(lib.con, HOUSE_THUMBS, False)
            text = count(many, "foto que no está aquí", "fotos que no están aquí")
            if lib.sharing.is_asking():
                text = "Mirando qué fotos tienen…"
            elif not many:
                text = "Todas las suyas están también aquí"
            with ui.element("div").classes("card"):
                with ui.element("div").classes("place"):
                    html("<b>Ver aquí sus fotos" + info(
                        "Salen con una nube y se traen al abrirlas, sin copiarlas. Lo que no"
                        " comparten contigo no aparece."
                    ) + f"</b><small>{text if seen else 'Solo ves las tuyas'}</small>")  # fmt: skip
                    switch({"Sí": True, "No": False}, seen, lambda on: choose(HOUSE_PHOTOS, on))
                if seen:
                    room = max(many * 31_000, 1e6) / 1e6
                    with ui.element("div").classes("place"):
                        html("<b>Verlas en pequeño sin conexión" + info(
                            "Guarda una copia pequeña de cada una, para verlas aunque el otro esté"
                            " apagado."
                        ) + f"</b><small>Ocupa unos {room:.0f} MB</small>")  # fmt: skip
                        switch({"Sí": True, "No": False}, small,
                               lambda on: choose(HOUSE_THUMBS, on))  # fmt: skip

        def choose(key: str, on: bool) -> None:
            with lib.con:
                lib.con.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(on))
                )
            lib.sharing.look_again()
            others_photos.refresh()

        async def search() -> None:
            nonlocal looking
            if not lib.nearby or looking:
                return
            lib.answer_others()  # and the others will find this one
            looking = True
            others.refresh()
            await run.io_bound(lib.nearby.look, local_address())
            looking = False
            others.refresh()

        async def count_theirs() -> None:
            """Say of each computer what would not be seen without it."""
            nonlocal missing
            if lib.sharing and lib.sharing.pairs():
                missing = await run.io_bound(lib.sharing.count_missing)
                others.refresh()

        async def join(other: Computer) -> None:
            def wait(number: str) -> None:
                nonlocal asked, code
                asked, code = other.id if number else "", number
                others.refresh()

            if await pair_with(lib, other, wait):
                redraw()

        async def part(computer: str) -> None:
            name = lib.sharing.pairs()[computer]["name"]
            text = "No compartirá nada más con los demás. Lo que hay en cada uno se queda."
            text += " Cambia el enlace de la segunda pantalla: habrá que escanearlo otra vez."
            if not await ask_sure(f"¿Quitar «{name}» de la casa?", text, "Quitar de la casa", True):
                return
            lib.sharing.part(computer)
            others.refresh()
            tell("Ya no comparte con los demás. Lo que hay en cada uno se queda.")

        async def leave() -> None:
            text = "No compartirá nada más. Para volver, habrá que emparejarlo otra vez."
            text += " Cambia el enlace de la segunda pantalla: habrá que escanearlo otra vez."
            if not await ask_sure("¿Salir de esta casa?", text, "Salir de esta casa", True):
                return
            await run.io_bound(lib.sharing.leave_house)
            others.refresh()
            tell("Este ordenador ya no comparte nada. Lo que sabe se queda.")

        def same(ask: sync.Ask) -> None:
            sync.answer(lib.con, ask.uid, True)
            others.refresh()

        async def rename(ask: sync.Ask) -> None:
            name = await ask_text(f"¿Cómo se llama el otro {ask.name}?")
            if name:
                try:
                    sync.answer(lib.con, ask.uid, False, name)
                except sync.SyncError as error:
                    tell(str(error))
                others.refresh()

        looking, asked, code = False, "", ""
        missing: dict[str, tuple[int, int]] = {}
        said: tuple = ()
        plugged = list_plugged()
        opened: set[tuple[int, str]] = set()  # the folders whose inside is seen
        with ui.element("div").classes("head"), ui.element("div").classes("stack tight"):
            html("Dispositivos", "h1")
            html("Los ordenadores, discos y teles de casa. Tus fotos pueden estar en varios.",
                 "p").classes("mute")  # fmt: skip
        with ui.element("div").classes("cards two"):
            with ui.element("div").classes("column"):
                with ui.element("section").classes("devices").props("id=ordenador"):
                    places()
                with ui.element("section").classes("devices").props("id=discos"):
                    disks()
                    disk_section(lib)
            with ui.element("div").classes("column"):
                with ui.element("section").classes("devices").props("id=ordenadores"):
                    others()
                    others_photos()
                televisions_section(lib)
        ui.timer(0.1, search, once=True)
        ui.timer(0.1, count_theirs, once=True)

        def tick() -> None:
            nonlocal ran, said, plugged
            if plugged != (plugged := list_plugged()):
                redraw()
            follow()
            if lib.sharing:
                now = dict(lib.sharing.said), lib.sharing.going, len(lib.sharing.pairs())
                now = (now[0], now[1] and (now[1].name, round(now[1].share, 2)), now[2])
                now = *now, tuple(lib.sharing.sending())
                if now != said:
                    said = now
                    others.refresh()
                    others_photos.refresh()
            if ran and not work.running:
                redraw()  # it has just counted them again
            ran = work.running

        ran = work.running
        ui.timer(1, tick)


def say_missing(photos: int, only: int, computers: int) -> str:
    """Say how much of what is seen here depends on another computer."""
    if not photos:
        return ""
    text = f"Tiene {count(photos, 'foto o vídeo', 'fotos y vídeos')} que no están aquí"
    if computers > 1:  # else it is clear
        text += f", y {number(only)} no están en ningún otro" if only else ", y otro también"
    return f"{text}."


def bring_before(lib: Library) -> None:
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
        restart(lib.leave)

    with ui.element("section").classes("card stack") as box:
        html("Lo de antes", "h2")
        html(f"Puedes traer los nombres, las caras y los ajustes de {escape(str(found))}.",
             "p").classes("mute")  # fmt: skip
        button("Traerlo", bring)


STRANGER = (
    "Lo ha usado Facefinder en un ordenador que no está emparejado con este. Si los dos son de"
    " casa, empareja los ordenadores. Si has cambiado de ordenador, elige «Usarlo en esta casa»."
)
CODE = """CÓDIGO DE RECUPERACIÓN DE FACEFINDER

{}

Sirve para recuperar en un ordenador nuevo los nombres de tus copias de seguridad.
Imprímelo o guárdalo en otro sitio: no en este ordenador ni en el disco de la copia.
Si lo pierdes, tus fotos se pueden abrir igual, pero no se sabrá quién sale en ellas.
"""


def say_start(told: list[dict]) -> str:
    """Return how long it took to open the last time that somebody waited for it."""
    for one in reversed(told):
        if seconds := one["steps"].get("photos"):
            text = f"{seconds:.1f}".replace(".", ",")
            return f"La última vez tardó {text} segundos en abrirse y enseñar las fotos."
    return ""


async def ask_recovery(lib: Library) -> None:
    """Offer the code that opens the names of the copies without any computer of the house."""
    if not await ask_sure(
        "Código de recuperación",
        "Los nombres de tus copias van cifrados, y solo los abren los ordenadores de casa. Si los"
        " pierdes todos, con este código los recuperas en uno nuevo. Es opcional: sin él vuelven"
        " las fotos, pero hay que poner los nombres otra vez. Guárdalo fuera de este ordenador.",
        "Descargar el código",
    ):
        return
    path = config.EXPORT_DIR / "Código de recuperación de Facefinder.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(CODE.format(vault.write_code(lib.con)), "utf-8")
    except OSError as error:
        log.warning("The code could not be written: %s", error)
        tell("No se ha podido guardar. Prueba otra vez.")
        return
    vault.keep_code(lib.con)
    tell("Código guardado en Imágenes, Facefinder.", "Ver dónde", lambda: show_file(path))


def advanced(lib: Library) -> None:
    """Show what is only needed when something fails."""

    async def save() -> None:
        making.props("disabled")
        try:
            path = await run.io_bound(
                report.build,
                lib.database,
                config.CACHE_DIR,
                config.EXPORT_DIR,
                version("facefinder"),
            )
        except (OSError, sqlite3.Error) as error:
            log.warning("The report could not be written: %s", error)
            tell("No se ha podido guardar. Prueba otra vez.")
            return
        finally:
            making.props(remove="disabled")
        tell("Informe guardado en Imágenes, Facefinder.", "Ver dónde", lambda: show_file(path))

    with ui.element("details").classes("tip stacked"):
        html("Avanzado", "summary")
        if text := say_start(starts.read(config.CACHE_DIR)):
            html(text, "p")
        html("Si algo falla o va lento, guarda un informe para quien te ayude." + info(
            "Lleva los errores y los tiempos. No lleva fotos, y se quitan los nombres, las carpetas"
            " y las claves."
        ), "p")  # fmt: skip
        with ui.element("div").classes("row"):
            making = button("Guardar el informe", save)
            licences = Path(getattr(sys, "_MEIPASS", "")) / "LICENCIAS.txt"
            if config.FROZEN and licences.is_file():
                button("Licencias", lambda: open_file(licences), "plain")


def settings_page(lib: Library) -> None:
    """Show the settings that are not about the photos or the television."""
    with page(lib, "Ajustes").classes("reading"), ui.element("div").classes("stack"):

        def choose(name: str, about: str, options: dict, current: object, on: Callable) -> None:
            """Show something that can be chosen, in a line."""
            with ui.element("div").classes("place"):
                html(f"<b>{name}{info(about)}</b>")
                switch(options, current, on)

        @ui.refreshable
        def boot() -> None:
            choose("Al encender el ordenador",
                   "Si se abre solo, la tele tiene fotos sin que nadie se acuerde. Con el ordenador"
                   " apagado, la tele solo pone fotos si tiene un disco preparado.",
                   {"No abrirse": "", "En segundo plano": "hidden", "Con la ventana": "window"},
                   startup.how(), set_boot)  # fmt: skip
            choose("Al cerrar la ventana",
                   "En segundo plano sigue con la tele y con los otros ordenadores, y gasta muy"
                   " poco. Hay un icono junto al reloj para volver a abrirlo o cerrarlo del todo.",
                   {"Seguir en segundo plano": True, "Cerrar del todo": False},
                   startup.stays(lib.con), set_closing)  # fmt: skip
            choose("Mientras la tele saca fotos",
                   "Con invitados no se suspende solo, elijas lo que elijas. Si cierras la tapa, lo"
                   " suspendes tú o se queda sin batería, la tele deja de tener fotos.",
                   {"Suspenderse": False, "Seguir encendido": True},
                   awake.is_wanted(lib.con), set_awake)  # fmt: skip

        @ui.refreshable
        def notes() -> None:
            choose("Procesar las fotos nuevas",
                   "Cuando no usas el ordenador: a los cinco minutos sin tocarlo, si está"
                   " enchufado. En cuanto lo tocas, para.",
                   {"Cuando no lo uso": True, "Solo cuando lo diga": False},
                   idle.is_wanted(lib.con), set_alone)  # fmt: skip
            off = notices.read_off(lib.con)
            for group, name, text in (
                (notices.TASKS, "Avisos de tareas y fallos", "Algo acaba, se para o te necesita."),
                (notices.IDEAS, "Avisos con sugerencias", "Como poner nombres. Pocos al día."),
                (notices.MEMORIES, "Avisos con recuerdos", "Tal día como hoy, y los cumpleaños."),
            ):
                with ui.element("div").classes("place"):
                    html(f"<b>{name}</b><small>{text}</small>")
                    switch({"Sí": True, "No": False}, group not in off,
                           lambda on, group=group: set_notices(group, on))  # fmt: skip
            for group, kinds in notices.KINDS.items():
                quiet = [told for kind, told in kinds.items() if kind in off]
                if not quiet or group in off:
                    continue
                with ui.element("div").classes("place"):
                    html(f"<small>No te avisa de {escape(' ni de '.join(quiet))}.</small>")
                    button("Volver a avisar", lambda group=group: set_notices(group, True))

        def set_notices(group: str, wanted: bool) -> None:
            notices.set_wanted(lib.con, group, wanted)
            notes.refresh()

        def set_awake(wanted: bool) -> None:
            awake.set_wanted(lib.con, wanted)
            boot.refresh()

        def set_alone(wanted: bool) -> None:
            idle.set_wanted(lib.con, wanted)
            notes.refresh()

        def set_boot(how: str) -> None:
            startup.set_on(how)
            boot.refresh()

        def set_closing(stays: bool) -> None:
            startup.set_stays(lib.con, stays)
            boot.refresh()

        @ui.refreshable
        def updates() -> None:
            here = f"Facefinder {version('facefinder')}"
            updater = lib.updater
            if not updater:
                html(here, "span").classes("mute")
                return
            html(f"{here}. {updater.text}", "p").classes("mute").props("role=status")
            if updater.coming:
                html(f'<i style="width:{updater.coming[1]:.1%}"></i>').classes("meter")
            with ui.element("div").classes("row"):
                if updater.coming:

                    def turn() -> None:
                        updater.at_end = not updater.at_end
                        updates.refresh()

                    button("No instalar todavía" if updater.at_end else "Actualizar al terminar",
                           turn, "" if updater.at_end else "main")  # fmt: skip
                elif updater.ready:
                    waits = updater.at_end and bool(lib.doing())

                    def ask() -> None:
                        updater.ask(lib.leave)
                        updates.refresh()

                    def cancel() -> None:
                        updater.at_end = False
                        updates.refresh()

                    if not waits:
                        button("Actualizar", ask, "main")
                    else:
                        with ui.element("div").classes("row"):
                            if lib.may_be_cut():
                                button("Instalar ya", lambda: updater.install(lib.leave))
                            button("Cancelar", cancel, "plain")
                elif not updater.looking:
                    button("Buscar actualizaciones", updater.look)

        def call_computer(text: str) -> None:
            set_computer_name(lib.con, text)
            tell("Nombre guardado.")

        html("Ajustes", "h1")
        with ui.element("section").classes("card"):
            html("Este ordenador", "h2")
            with ui.element("div").classes("place"):
                html("<b>Nombre</b><small>Así lo ven los otros ordenadores de casa</small>")
                text_field(call_computer, 'maxlength=40 aria-label="Nombre de este ordenador"',
                           computer_name(lib.con))  # fmt: skip
            if sys.platform == "win32":
                boot()
        if sys.platform == "win32":
            with ui.element("section").classes("card"):
                html("Fotos nuevas y avisos" + info(
                    "Los avisos salen en una esquina de la pantalla cuando no tienes Facefinder"
                    " delante. De noche esperan a la mañana, menos los de invitados y los de otros"
                    " ordenadores."
                ), "h2")  # fmt: skip
                notes()
        if config.FROZEN and move.is_new(lib.con):
            bring_before(lib)
        with ui.element("section").classes("card"):
            html("Versión", "h2")
            with ui.element("div").classes("stack"):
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
        with ui.element("section").classes("card"):
            html("Ayuda", "h2")
            for name, text, image, go in (
                ("Ver el tutorial", "Todos los botones, pantalla a pantalla", "play",
                 lambda: ui.navigate.to("/tutorial")),
                ("Cómo funciona", "Qué hace Facefinder y dónde están tus cosas", "help",
                 lambda: ui.navigate.to("/como-funciona")),
                ("Copiar para un asistente", "Pégalo en una IA y escribe tu duda. No lleva fotos"
                 " ni nombres", "edit", copy_question),
                ("Guía en internet", "La ayuda completa", "folder",
                 lambda: ui.navigate.to(GUIDE, new_tab=True)),
            ):  # fmt: skip
                with ui.element("button").classes("place go-to").on("click", go):
                    html(icon(image)).classes("bare")
                    html(f"<b>{name}</b><small>{text}</small>")
                    html(icon("right")).classes("bare")
            advanced(lib)
        html("La tele, los móviles y el PIN se cambian en"
             ' <a href="/salvapantallas">Salvapantallas</a>, y los discos y otros ordenadores en'
             ' <a href="/dispositivos">Dispositivos</a>.', "p").classes("mute")  # fmt: skip
