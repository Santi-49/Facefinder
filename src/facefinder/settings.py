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
    db,
    drives,
    externals,
    folders,
    idle,
    move,
    notices,
    remind,
    report,
    starts,
    startup,
    sync,
)
from .backup_page import SOON, backup_section, is_soon, say_when
from .disk_page import disk_section
from .eject import eject_button
from .nearby import Computer, computer_name, set_computer_name
from .pages import choose_folder
from .pairing import pair_with
from .resume import bring_up_to_date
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
    list_tasks,
    menu,
    number,
    page,
    switch,
    tell,
    text_field,
)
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
    with page(lib, "Biblioteca"), ui.element("div").classes("work"):

        @ui.refreshable
        def places() -> None:
            html("Dónde están tus fotos" + info(
                "Se miran estas carpetas y las que tengan dentro. Solo se miran: las fotos no se"
                " mueven, no se cambian y no se suben a internet."
            ), "h1").style("margin-bottom:14px")  # fmt: skip
            in_disks = {folder for disk in lib.externals for folder in disk.folders}
            for folder in folders.list_folders(lib.con):
                if folder.id not in in_disks:
                    show_folder(folder)
            button("Añadir otra carpeta", add).style("margin-top:10px")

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
                html(f"<b>{escape(str(folder.path))}</b><small>{detail}</small>")
                here = (folder.id, "")
                text = "Cerrar" if here in opened else "Elegir qué se usa"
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
                html("Quita la marca de lo que no quieras ver aquí. No se borra nada.",
                     "p").classes("mute")  # fmt: skip
                with ui.element("div").classes("branches"):
                    branches(folder.id, "")

        @ui.refreshable
        def disks() -> None:
            """Show each disk that comes and goes, with what there is in it."""
            told.clear()
            backup_section(lib)
            by_id = {folder.id: folder for folder in folders.list_folders(lib.con)}
            for disk in lib.externals:
                left = {}
                with ui.element("div").classes("place disk" + (" here" if disk.here else "")):
                    html(icon("disk")).style("display:contents")
                    told[disk.id] = disk, html(tell_disk(disk))
                    if is_copying_in(disk):
                        button("Ver", lambda: ui.navigate.to("/copia"))
                    elif disk.copy and disk.here:
                        text, looks = "Ponerla al día", ""
                        if left := find_left(disk):
                            text = "" if is_soon(lib) else "Seguir"
                            looks = "main"
                        elif new_in(disk):
                            looks = "main"
                        if text:
                            button(text, lambda disk=disk: bring(disk), looks)
                    with menu(f"Más de {disk.name}"):
                        if disk.copy and disk.here:
                            place = quote(disk.root)
                            see = lambda p=place: ui.navigate.to(f"/copia?en={p}")  # noqa: E731
                            button("Revisar la copia", see, "plain")
                        if left:
                            button("Dejar la copia a medias", leave_copy, "plain")
                        button("Cambiar el nombre", lambda disk=disk: rename_disk(disk), "plain")
                with ui.element("div").classes("in-disk"):
                    for folder in disk.folders:
                        if folder in by_id:
                            show_folder(by_id[folder], not disk.here)

        def is_copying_in(disk: externals.External) -> bool:
            copier = lib.copier
            return bool(copier and copier.running and externals.is_in(copier.place, disk))

        def find_left(disk: externals.External) -> dict:
            """Return the copy that was left halfway, if it was in this disk."""
            left = db.read_setting(lib.con, remind.LEFT, {})
            same = left and (left.get("disk") or disk.id) == disk.id
            return left if same and externals.is_in(left["place"], disk) else {}

        def find_last(disk: externals.External) -> dict:
            last = db.read_setting(lib.con, remind.BACKUP, {})
            same = last and (last.get("disk") or disk.id) == disk.id
            return last if same and externals.is_in(last["place"], disk) else {}

        def new_in(disk: externals.External) -> int:
            """Return how many photos have come since the last copy in this disk."""
            last = find_last(disk).get("file")
            return remind.count_new(lib.con, last) if last else 0

        def describe_copy(disk: externals.External) -> str:
            if is_copying_in(disk):
                return next(iter(list_tasks(lib))).text
            if find_left(disk):
                return f"La copia está a medias. {lib.paused}"
            if last := find_last(disk):
                text = f"Copia de seguridad de {say_when(last['at'])}"
                new = new_in(disk)
                return (
                    f"{text}. {count(new, 'foto nueva', 'fotos nuevas')} sin guardar"
                    if new
                    else text
                )
            return "Lleva una copia de seguridad"

        def bring(disk: externals.External) -> None:
            if find_left(disk):
                remind.go_on(lib.con)
                lib.paused = SOON
            else:
                bring_up_to_date(lib, Path(disk.root), disk.id)
            disks.refresh()

        def leave_copy() -> None:
            remind.leave_left(lib.con)
            lib.paused = ""
            disks.refresh()

        def tell_disk(disk: externals.External) -> str:
            return f"<b>{escape(disk.name)}</b><small>{describe_disk(disk)}</small>"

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
            if disk.folders and not disk.here:
                text += ". Tus fotos se siguen viendo en pequeño"
            if disk.copy:
                text += f". {describe_copy(disk)}"
            many, alone = in_each.get(disk.id, (0, 0))
            if alone:
                text += (
                    f"<br>{count(alone, 'foto o vídeo solo está', 'fotos y vídeos solo están')}"
                    " en este disco. Haz una copia"
                )
            elif many:
                text += "<br>Todo lo que tiene está también en otro sitio"
            return text

        async def rename_disk(disk: externals.External) -> None:
            name = await ask_text("¿Cómo se llama este disco?", disk.name)
            if name and name != disk.name:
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
                folders.restore_folder(lib.con, folder)
                changed()

            tell("Ya no se usa esa carpeta. Las fotos siguen en su sitio.", "Deshacer", undo)

        @ui.refreshable
        def others() -> None:
            pairs = lib.sharing.pairs() if lib.sharing else {}
            with ui.element("div").classes("row gap"):
                html("Otros ordenadores de casa" + info(
                    "Los ordenadores de una casa comparten los nombres, los grupos, los viajes, la"
                    " tele y lo que ya se ha mirado, para no repetirlo. Te acepta cualquiera y ya"
                    " estás con todos. Se ponen al día solos cuando están abiertos en la misma red."
                    " Las fotos de los demás se ven con una nube, sin copiarlas."
                ), "h2")  # fmt: skip
            computers = lib.nearby.computers.values() if lib.nearby else ()
            for computer, pair in pairs.items():
                with ui.element("div").classes("place"):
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
                    button("Quitar de la casa", lambda c=computer: part(c), "plain")
            for ask in sync.questions(lib.con) if pairs and sync.is_on(lib.con) else []:
                with ui.element("div").classes("place"):
                    html(f"<b>¿{escape(ask.name)} es la misma persona en los dos?</b>"
                         "<small>Se llaman igual, pero no se parecen</small>")  # fmt: skip
                    button("Sí", lambda ask=ask: same(ask), "main")
                    button("No, cambiar el nombre", lambda ask=ask: rename(ask))
            if looking:
                html("Buscando otros en el wifi…", "p").classes("mute").style("margin-top:14px")
                return
            computers = [one for one in computers if one.id not in pairs]
            if not computers and not pairs:
                html(
                    "Abre Facefinder en el otro ordenador, con el mismo wifi, y saldrá aquí.", "p"
                ).classes("mute")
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
            with ui.element("div").classes("row").style("margin-top:14px"):
                button("Buscar otros ordenadores" if pairs else "Buscar otra vez", search)
                if pairs:
                    button("Salir de esta casa", leave, "plain")

        @ui.refreshable
        def others_photos() -> None:
            """Choose whether the photos of the others are seen here."""
            if not (lib.sharing and lib.sharing.pairs()):
                return
            seen = lib.sharing.shows_house(lib.con)
            many = sum(one.photos for one in cloud.list_house_folders(lib.con))
            html("Sus fotos, también aquí" + info(
                "Salen en todas partes con una nube, y se traen al abrirlas. Con el otro ordenador"
                " apagado, la nube está tachada. No salen en la tele desde aquí. Lo que no comparta"
                " contigo no aparece."
            ), "h3").classes("group")  # fmt: skip
            switch({"Verlas": True, "No": False}, seen, lambda on: choose(HOUSE_PHOTOS, on))
            if not seen:
                return
            text = (
                f"{count(many, 'foto o vídeo', 'fotos y vídeos')} que no están en este ordenador."
            )
            if lib.sharing.is_asking():
                text = "Mirando qué fotos tienen…"
            elif not many:
                text = "Todas las suyas están también en este ordenador."
            html(text, "p").classes("mute").style("margin:8px 0 12px")
            small = db.read_setting(lib.con, HOUSE_THUMBS, False)
            html("Miniaturas con el otro apagado" + info(
                "Guarda aquí una copia pequeña de cada una, para verlas aunque ese ordenador esté"
                f" apagado. Ocupan unos {max(many * 31_000, 1e6) / 1e6:.0f} MB."
            ), "h3").classes("group")  # fmt: skip
            switch({"Guardarlas": True, "No": False}, small, lambda on: choose(HOUSE_THUMBS, on))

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

        async def count_disks() -> None:
            nonlocal in_each
            if lib.externals:
                in_each = await run.io_bound(_count_disks, lib)
                disks.refresh()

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
            if not await ask_sure(f"¿Quitar «{name}» de la casa?", text, "Quitar de la casa"):
                return
            lib.sharing.part(computer)
            others.refresh()
            tell("Ya no comparte con los demás. Lo que hay en cada uno se queda.")

        async def leave() -> None:
            text = "No compartirá nada más. Para volver, habrá que emparejarlo otra vez."
            text += " Cambia el enlace de la segunda pantalla: habrá que escanearlo otra vez."
            if not await ask_sure("¿Salir de esta casa?", text, "Salir de esta casa"):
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
        plugged = [(disk.id, disk.here) for disk in lib.externals]
        opened: set[tuple[int, str]] = set()  # the folders whose inside is seen
        in_each: dict[str, tuple[int, int]] = {}  # how many photos of each disk, and only there
        places()
        disks()
        disk_section(lib)
        others()
        others_photos()
        ui.timer(0.1, search, once=True)
        ui.timer(0.1, count_theirs, once=True)
        ui.timer(0.1, count_disks, once=True)

        def tick() -> None:
            nonlocal ran, said, plugged
            if plugged != (plugged := [(disk.id, disk.here) for disk in lib.externals]):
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


def _count_disks(lib: Library) -> dict[str, tuple[int, int]]:
    """Return how many photos each disk has, and how many of them are nowhere else."""
    con = db.connect(lib.database)
    try:
        others = lib.sharing.list_held() if lib.sharing else set()
        return {disk.id: externals.count_alone(con, disk, others) for disk in lib.externals}
    finally:
        con.close()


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

    with ui.element("div") as box:
        html("Lo de antes", "h2").classes("gap")
        html(f"Puedes traer los nombres, las caras y los ajustes de {escape(str(found))}.",
             "p").classes("mute")  # fmt: skip
        button("Traerlo", bring).style("margin-top:14px")


def say_start(told: list[dict]) -> str:
    """Return how long it took to open the last time that somebody waited for it."""
    for one in reversed(told):
        if seconds := one["steps"].get("photos"):
            text = f"{seconds:.1f}".replace(".", ",")
            return f"La última vez tardó {text} segundos en abrirse y enseñar las fotos."
    return ""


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

    with ui.element("details").classes("tip gap"):
        html("Avanzado", "summary")
        if text := say_start(starts.read(config.CACHE_DIR)):
            html(text, "p")
        html("Si algo falla o va lento, guarda un informe para quien te ayude." + info(
            "Lleva los errores y los tiempos. No lleva fotos, y se quitan los nombres, las carpetas"
            " y las claves."
        ), "p")  # fmt: skip
        with ui.element("div").classes("row").style("margin-top:14px"):
            making = button("Guardar el informe", save)
            licences = Path(getattr(sys, "_MEIPASS", "")) / "LICENCIAS.txt"
            if config.FROZEN and licences.is_file():
                button("Licencias", lambda: open_file(licences), "plain")


def settings_page(lib: Library) -> None:
    """Show the settings that are not about the photos or the television."""
    with page(lib, "Ajustes"), ui.element("div").classes("work"):

        @ui.refreshable
        def boot() -> None:
            html("Al encender el ordenador" + info(
                "Si se abre solo, la tele tiene fotos sin que nadie se acuerde. Con el ordenador"
                " apagado, la tele solo pone fotos si tiene un disco preparado."
            ), "h2").classes("gap").style("margin-bottom:14px")  # fmt: skip
            options = {"No abrirse": "", "En segundo plano": "hidden", "Con la ventana": "window"}
            switch(options, startup.how(), set_boot)
            html("Al cerrar la ventana" + info(
                "En segundo plano sigue con la tele y con los otros ordenadores, y gasta muy poco."
                " Hay un icono junto al reloj para volver a abrirlo o cerrarlo del todo."
            ), "h2").classes("gap").style("margin-bottom:14px")  # fmt: skip
            switch({"Seguir en segundo plano": True, "Cerrar del todo": False},
                   startup.stays(lib.con), set_closing)  # fmt: skip

            html("Fotos nuevas" + info(
                "Se procesan cuando llevas cinco minutos sin tocar el ordenador, si está enchufado."
                " En cuanto lo tocas, para. También puedes hacerlo cuando quieras."
            ), "h2").classes("gap").style("margin-bottom:14px")  # fmt: skip
            switch({"Procesarlas cuando no uso el ordenador": True, "Solo cuando lo diga": False},
                   idle.is_wanted(lib.con), set_alone)  # fmt: skip

            html("Mientras la tele saca fotos" + info(
                "Con invitados no se suspende solo, elijas lo que elijas. Si cierras la tapa, lo"
                " suspendes tú o se queda sin batería, la tele deja de tener fotos."
            ), "h2").classes("gap").style("margin-bottom:14px")  # fmt: skip
            switch({"Suspenderse como siempre": False, "Seguir encendido": True},
                   awake.is_wanted(lib.con), set_awake)  # fmt: skip

            html("Avisos" + info(
                "Salen en una esquina de la pantalla cuando no tienes Facefinder delante. De noche"
                " esperan a la mañana, menos los de invitados y los de otros ordenadores."
            ), "h2").classes("gap")  # fmt: skip
            off = notices.read_off(lib.con)
            for group, name, text in (
                (notices.TASKS, "Tareas y fallos", "Cuando algo acaba, se para o te necesita."),
                (notices.IDEAS, "Sugerencias", "Como poner nombres. Dos al día como mucho."),
                (notices.MEMORIES, "Recuerdos", "Tal día como hoy, y los cumpleaños."),
            ):
                with ui.element("div").classes("place"):
                    html(f"<b>{name}</b><small>{text}</small>")
                    switch({"Sí": True, "No": False}, group not in off,
                           lambda on, group=group: set_notices(group, on))  # fmt: skip
            for group, kinds in notices.KINDS.items():
                quiet = [told for kind, told in kinds.items() if kind in off]
                if not quiet or group in off:
                    continue
                html(f"No te avisa de {escape(' ni de '.join(quiet))}.", "p").classes("mute")
                button("Volver a avisar", lambda group=group: set_notices(group, True)).style(
                    "margin-top:10px"
                )

        def set_notices(group: str, wanted: bool) -> None:
            notices.set_wanted(lib.con, group, wanted)
            boot.refresh()

        def set_awake(wanted: bool) -> None:
            awake.set_wanted(lib.con, wanted)
            boot.refresh()

        def set_alone(wanted: bool) -> None:
            idle.set_wanted(lib.con, wanted)
            boot.refresh()

        def set_boot(how: str) -> None:
            startup.set_on(how)
            boot.refresh()

        def set_closing(stays: bool) -> None:
            startup.set_stays(lib.con, stays)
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
        html("Nombre de este ordenador", "h2").classes("gap")
        html("Así lo ven los otros ordenadores de casa.", "p").classes("mute")
        name = text_field(
            call_computer,
            'maxlength=40 aria-label="Nombre de este ordenador"',
            computer_name(lib.con),
        )
        name.style("margin-top:12px; max-width:340px")
        if sys.platform == "win32":
            boot()
        if config.FROZEN and move.is_new(lib.con):
            bring_before(lib)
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
        html("¿Una duda? Copia el texto y pégalo en un asistente de IA." + info(
            "Le explica qué es Facefinder para que te pueda ayudar. No lleva fotos ni nombres."
        ), "p").classes("mute")  # fmt: skip
        with ui.element("div").classes("row").style("margin-top:14px"):
            button("Ver el tutorial", lambda: ui.navigate.to("/tutorial"), "main")
            button("Cómo funciona", lambda: ui.navigate.to("/como-funciona"))
            button("Copiar para un asistente", copy_question)
            button("Guía en internet", lambda: ui.navigate.to(GUIDE, new_tab=True), "plain")
        advanced(lib)
        html("Lo de la tele, los móviles y el PIN está en"
             ' <a href="/salvapantallas">Salvapantallas</a>.', "p").classes(
            "mute gap")  # fmt: skip
