"""The page of the backup: choose a disk, see what is missing in it, and copy it."""

import json
import logging
import shutil
import threading
import time
from collections.abc import Callable
from html import escape
from pathlib import Path

from nicegui import run, ui

from . import backup, db, folders
from .backup import BackupError
from .disk_page import _size as write_size
from .disk_page import list_disks
from .shell import Library, ask_folder, button, count, html, info, number, page, switch, tell
from .update import restart

log = logging.getLogger(__name__)

LAST = "backup"  # in the settings, where the last copy is and when it was finished


class Copier:
    """Copies in the background, and tells how it goes."""

    def __init__(self, database: Path) -> None:
        self._database = database
        self._thread: threading.Thread | None = None
        self._stop = False
        self.done = self.total = 0  # bytes
        self.text = ""  # how it ended
        self.where: Path | None = None  # what was brought back
        self.opens_again = False  # the names wait for that

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def copy(self, plan: backup.Plan, everything: bool) -> None:
        """Copy what is missing."""
        self._start(lambda con: self._copy(con, plan, everything), plan.needed)

    def bring_back(self, plan: backup.Return) -> None:
        """Bring back all that there is in a copy."""
        self._start(lambda con: self._bring_back(con, plan), plan.needed)

    def stop(self) -> None:
        """Stop. What is copied stays."""
        self._stop = True

    def _start(self, work: Callable, total: int) -> None:
        if self.running:
            return
        self.done, self.total, self.text = 0, total, ""
        self._stop, self.where, self.opens_again = False, None, False
        self._thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self._thread.start()

    def _going(self, size: int) -> None:
        self.done += size
        if self._stop:
            raise KeyboardInterrupt

    def _run(self, work: Callable) -> None:
        con = db.connect(self._database)  # one of its own, as it works in another thread
        try:
            work(con)
        except KeyboardInterrupt:
            self.text = "Parado. Lo copiado se queda, y si vuelves a empezar sigue por donde iba."
        except BackupError as error:
            self.text = str(error)
        except Exception:
            log.exception("The backup could not be finished")
            self.text = "No se ha podido terminar. Vuelve a empezar: sigue por donde iba."
        finally:
            con.close()

    def _copy(self, con, plan: backup.Plan, everything: bool) -> None:
        failed = backup.fill(plan, con, self._going)
        there = plan.there + len(plan.outside) + len(plan.missing) - failed
        self.text = f"Listo: {count(there, 'foto o vídeo', 'fotos y vídeos')} en ese disco."
        if failed:
            self.text += f" {count(failed, 'no se ha podido leer', 'no se han podido leer')}."
        if plan.away:
            self.text += f" Faltan {number(plan.away)} de un disco que no está conectado."
        elif everything and not failed:
            last = json.dumps({"place": str(plan.folder.parent), "at": time.time()})
            with con:
                con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (LAST, last))

    def _bring_back(self, con, plan: backup.Return) -> None:
        self.opens_again = backup.bring_back(plan, con, self._going)
        self.where = plan.target
        self.text = f"Listo. Tus fotos están en {plan.target}."
        if plan.lost:
            self.text += (
                f" Faltan {number(plan.lost)}: no se copiaron porque ya estaban en ese disco, y"
                " alguien las ha quitado."
            )


def _when(at: float) -> str:
    days = int((time.time() - at) // 86400)
    return "hoy" if days < 1 else "ayer" if days == 1 else f"hace {number(days)} días"


def _copier(lib: Library) -> Copier:
    lib.copier = lib.copier or Copier(lib.database)
    return lib.copier


def backup_section(lib: Library) -> None:
    """Say in the library when the last copy was made."""
    html("Copia de seguridad", "h2").classes("gap")
    last = db.read_setting(lib.con, LAST, {})
    text = "Guarda tus fotos y los nombres en otro disco, por si este se estropea."
    if last:
        text = f"La última completa, {_when(last['at'])}, en {last['place']}."
    if _copier(lib).running:
        text = "Se está copiando."
    html(escape(text), "p").classes("mute").style("margin:4px 0 14px")
    button("Abrir" if last or _copier(lib).running else "Hacer una copia",
           lambda: ui.navigate.to("/copia"))  # fmt: skip


def backup_page(lib: Library, chosen: tuple[str, list[int]] | None = None) -> None:
    """Copy everything, some folders, or the photos of a search."""
    copier = _copier(lib)
    places = folders.list_folders(lib.con)
    used = {folder.id for folder in places}  # the folders that are copied
    some = whole = opened = looking = False
    disks: list[tuple[Path, str]] = []
    place: Path | None = None
    plan: backup.Plan | None = None
    problem = ""

    async def choose(path: Path) -> None:
        """See what is missing in a disk."""
        nonlocal place, plan, looking, problem
        place, plan, looking, problem = path, None, True, ""
        section.refresh()
        asked = path, set(used), whole, chosen

        def look() -> backup.Plan:
            con = db.connect(lib.database)
            try:
                only = None if len(used) == len(places) else sorted(used)
                return backup.look(con, path, only, chosen and chosen[1], whole)
            finally:
                con.close()

        try:
            found = await run.io_bound(look)
        except (BackupError, OSError) as error:
            found = None
            said = str(error) if isinstance(error, BackupError) else "No se puede leer ese disco."
        if asked != (place, used, whole, chosen):  # it was changed meanwhile
            return
        plan, looking, problem = found, False, "" if found else said
        section.refresh()

    async def again() -> None:
        section.refresh()
        if place:
            await choose(place)

    async def pick() -> None:
        if path := await ask_folder():
            await choose(path)

    async def set_some(value: bool) -> None:
        nonlocal some
        some = value
        used.update(folder.id for folder in places)
        await again()

    async def turn(folder: int) -> None:
        used.symmetric_difference_update({folder})
        await again()

    async def set_whole(value: bool) -> None:
        nonlocal whole
        whole = value
        await again()

    async def take_all() -> None:
        nonlocal chosen
        chosen = lib.to_copy = None
        await again()

    def begin() -> None:
        copier.copy(plan, not chosen and len(used) == len(places))
        section.refresh()

    def what() -> None:
        """Choose which photos are copied."""
        html("Qué se copia", "h2").classes("gap")
        if chosen:
            with ui.element("div").classes("place"):
                many = count(len(chosen[1]), "foto o vídeo", "fotos y vídeos")
                html(f"<b>{escape(chosen[0])}</b><small>{many}, y las casi iguales</small>")
                button("Copiar todas las fotos", take_all)
            return
        with ui.element("div").classes("row").style("margin:14px 0"):
            switch({"Todo": False, "Solo algunas carpetas": True}, some, set_some)
            html(info(
                "Lo que has quitado en Biblioteca no se copia. Para copiar solo a alguien, unos"
                " años o un viaje, búscalo en Fotos o ábrelo en Viajes: está en los tres puntos."
            ), "span")  # fmt: skip
        if not some:
            total = count(sum(folder.photos for folder in places), "foto o vídeo", "fotos y vídeos")
            html(f"{total}, y siempre los nombres y las caras.", "p").classes("mute")
            return
        for folder in places:
            on, name = folder.id in used, escape(str(folder.path))
            with ui.element("div").classes("place"):
                photos = count(folder.photos, "foto o vídeo", "fotos y vídeos")
                html(f"<b>{name}</b><small>{photos}</small>")
                box = ui.element("button").classes("tick")
                box.on("click", lambda _, i=folder.id: turn(i))
                box.props(f'role=checkbox aria-checked={str(on).lower()} aria-label="{name}"')

    def where() -> None:
        """Choose the disk."""
        html("En qué disco" + info(
            "Vale uno que ya tenga cosas: no se tocan. Todo va en una carpeta que se llama"
            f" «{backup.FOLDER}», con tus mismas carpetas dentro. Si luego borras o cambias una"
            " foto en el ordenador, en la copia sigue la de antes."
        ), "h2").classes("gap")  # fmt: skip
        for path, name in disks:
            if path == place:
                continue
            with ui.element("div").classes("place"):
                try:
                    free = f"{write_size(shutil.disk_usage(path).free)} libres"
                except OSError:  # it has just been unplugged
                    continue
                if backup.find_copy(path):
                    free += ". Ya tiene una copia"
                html(f"<b>{escape(name)} ({path.drive or escape(str(path))})</b>"
                     f"<small>{free}</small>")  # fmt: skip
                button("Elegir", lambda path=path: choose(path), "" if place else "main")
        if not disks and not place:
            html("Conecta un disco o un USB a este ordenador.", "p").classes("mute")
        if not place:
            button("Elegir otra carpeta", pick, "plain").style("margin-top:8px")

    def result() -> None:
        """Say what is missing in the disk, before copying anything."""
        with ui.element("div").classes("place"):
            text = "Mirando lo que ya tiene…" if looking else problem
            if plan:
                text = (
                    f"Faltan {count(len(plan.missing), 'foto o vídeo', 'fotos y vídeos')}:"
                    f" {write_size(plan.needed)}, y hay {write_size(plan.free)} libres"
                    if plan.missing
                    else "Ya está todo. Se pondrán al día los nombres y las caras"
                )
            html(f"<b>{escape(str(place))}</b><small role=status>{escape(text)}</small>")
            button("Cambiar", forget)
        if not plan:
            return
        if plan.away:
            text = f"{number(plan.away)} no se pueden copiar ahora: su disco no está conectado."
            html(text, "p").classes("mute")
        if plan.outside or whole:
            many = count(len(plan.outside), "ya está", "ya están")
            text = f"{many} en ese disco, fuera de la copia. No se repiten: si las borras de ahí,"
            text += " se pierden."
            if plan.only_here:
                text = f"{count(plan.only_here, 'foto solo está', 'fotos solo están')} en ese disco"
                text += ". Si se estropea, se pierden: haz la copia en otro."
            if whole:
                text = "Se copia todo, aunque ya esté en otra carpeta de ese disco."
            html(text, "p").style("margin-top:10px")
            switch({"Solo lo que falta": False, "Copia completa": True}, whole, set_whole)
        if not plan.fits:
            short = write_size(plan.needed + backup.FREE - plan.free)
            html(f"No cabe todo: faltan {short}. Elige menos fotos u otro disco.", "p").style(
                "margin-top:14px"
            )
        text = "Copiar" if plan.missing else "Poner al día"
        button(text if plan.fits else "Copiar lo que quepa", begin,
               "main" if plan.fits else "").style("margin-top:18px")  # fmt: skip

    def going() -> None:
        share = copier.done / copier.total if copier.total else 0
        text = f"{write_size(copier.done)} de {write_size(copier.total)}"
        with ui.element("div").classes("place gap"):
            html(f"<b>Copiando</b><small role=status>{text}</small>")
            button("Parar", copier.stop)
        html(f'<i style="width:{100 * share:.1f}%"></i>').classes("meter")
        html("Puedes seguir usando Facefinder. No desconectes el disco.", "p").classes("mute")

    def ended() -> None:
        html(escape(copier.text), "p").props("role=status").classes("gap")
        with ui.element("div").classes("row").style("margin-top:14px"):
            if copier.opens_again:
                button("Abrir de nuevo Facefinder", lambda: restart(lib.leave), "main")
            elif copier.where:
                button("Usar estas fotos", use, "main")
            else:
                button("Vale", forget, "main")

    def forget() -> None:
        nonlocal place, plan, looking
        copier.text, place, plan, looking = "", None, None, False
        section.refresh()

    def use() -> None:
        try:
            folders.add_folder(lib.con, copier.where)
        except ValueError as error:
            tell(str(error))
            return
        copier.text = ""
        lib.work.use_new_folder()
        ui.navigate.to("/procesar")

    @ui.refreshable
    def section() -> None:
        if copier.running:
            going()
        elif copier.text:
            ended()
        elif places:
            what()
            where()
            if place:
                result()
            recover_box()
        else:
            recover()

    def recover_box() -> None:
        with ui.element("details").classes("tip gap").props("open" if opened else ""):
            html("Recuperar una copia", "summary")
            recover()

    def recover() -> None:
        html("Conecta el disco de la copia y elige dónde dejar las fotos. No se borra ni se cambia"
             " nada de lo que haya.", "p").classes("mute lead gap")  # fmt: skip
        found = [(path, name) for path, name in disks if backup.find_copy(path)]
        for path, name in found:
            with ui.element("div").classes("place"):
                html(f"<b>{escape(name)} ({path.drive or escape(str(path))})</b>"
                     "<small>Tiene una copia</small>")  # fmt: skip
                button("Recuperar", lambda path=path: bring_back(path), "" if places else "main")
        button("Está en otra carpeta", find, "plain")

    async def find() -> None:
        if path := await ask_folder():
            await bring_back(path)

    async def bring_back(path: Path) -> None:
        """Ask where to leave the photos, and bring them back there."""
        nonlocal opened
        opened = True
        copy = backup.find_copy(path)
        if not copy:
            tell("Ahí no hay ninguna copia de Facefinder.")
            return
        tell("Elige dónde dejar las fotos.")
        target = await ask_folder()
        if not target:
            return
        tell("Mirando la copia…")

        def look() -> backup.Return:
            con = db.connect(lib.database)
            try:
                return backup.look_back(con, copy, target)
            finally:
                con.close()

        try:
            copier.bring_back(await run.io_bound(look))
        except (BackupError, OSError) as error:
            tell(str(error))
        section.refresh()

    async def tick() -> None:
        nonlocal seen, disks
        now = copier.running, copier.done // 10_000_000, copier.text
        if now != seen:
            seen = now
            section.refresh()
        if not copier.running:  # one may be connected now
            found = await run.io_bound(list_disks)
            if found != disks:
                disks = found
                section.refresh()

    seen: tuple | None = None
    with page(lib, "Biblioteca"), ui.element("div").classes("work"):
        html("Copia de seguridad" if places else "Recuperar una copia", "h1")
        if places:
            html("Tus fotos y vídeos originales, con los nombres y las caras, en otro disco. La"
                 " copia nunca borra nada.", "p").classes("mute lead")  # fmt: skip
        section()
        ui.timer(1, tick)
