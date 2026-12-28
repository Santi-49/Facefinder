"""The page of the backup: choose a disk, see what is missing in it, and copy it."""

import logging
import shutil
import threading
import time
from collections.abc import Callable
from html import escape
from pathlib import Path

from nicegui import run, ui

from . import backup, cloud, db, folders, remind
from .backup import BackupError
from .disk_page import _size as write_size
from .disk_page import list_disks
from .drives import is_there
from .shell import Library, ask_folder, button, count, html, info, number, page, switch, tell
from .update import restart

log = logging.getLogger(__name__)

MOST = 100  # names of photos that are told, of those that are not well
LAST = remind.BACKUP  # in the settings, where the last copy is and when it was finished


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
        self.place: Path | None = None  # where it is copying or reading
        self.whole_disk = False  # whether the copy is where a television could use it
        self.after: Callable[[], None] | None = None  # what comes then, if it goes well
        self.bring = lambda kind, photo, to: None  # what only another computer has: see share.py
        self.found: backup.Check | None = None  # how the copy is
        self.doing = "Copiando"
        self.ended = 0  # how many times, as one may begin and end before the page looks

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def copy(self, plan: backup.Plan, everything: bool) -> None:
        """Copy what is missing."""
        self.place = plan.folder
        self._start(lambda con: self._copy(con, plan, everything), plan.needed)

    def check(self, folder: Path, again: bool = False) -> None:
        """Read the copy whole, to see whether it is well."""

        self.place = folder

        def work(con) -> None:
            self.total = backup.weigh(folder)
            self.found = backup.check(con, folder, self._going, again)

        self._start(work, 0, "Revisando")

    def repair(self, found: backup.Check) -> None:
        """Put back what is not well in the copy."""

        self.place = found.folder

        def work(con) -> None:
            failed = backup.repair(found, con, self._going)
            fixed = len(found.problems) + len(found.names) - failed
            self.text = f"{count(fixed, 'arreglada', 'arregladas')}."
            if failed:
                self.text += f" {count(failed, 'sigue', 'siguen')} igual: aquí no está la original."

        needed = sum(p.sources[0].stat().st_size for p in found.fixable if is_there(p.sources[0]))
        self._start(work, needed, "Arreglando")

    def bring_back(self, plan: backup.Return) -> None:
        """Bring back all that there is in a copy."""
        self.place = plan.folder
        self._start(lambda con: self._bring_back(con, plan), plan.needed)

    def stop(self) -> None:
        """Stop. What is copied stays."""
        self._stop = True

    def _start(self, work: Callable, total: int, doing: str = "Copiando") -> None:
        if self.running:
            return
        self.doing, self.found = doing, None
        self.done, self.total, self.text = 0, total, ""
        self._stop, self.where, self.opens_again = False, None, False
        self.whole_disk = False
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
            if self.doing == "Revisando":
                self.text = "Parado. No se ha terminado de revisar."
        except BackupError as error:
            self.text = str(error)
        except Exception:
            log.exception("The backup could not be finished")
            self.text = "No se ha podido terminar. Vuelve a empezar: sigue por donde iba."
        else:
            if self.after:
                self.after()
        finally:
            log.info("The backup ends: %d of %d", self.done, self.total)
            self.after = None
            self.ended += 1
            con.close()

    def _copy(self, con, plan: backup.Plan, everything: bool) -> None:
        last = remind.last_file(con)
        failed = backup.fill(plan, con, self._going, self.bring)
        self.whole_disk = plan.folder.parent.is_mount()
        there = plan.there + len(plan.outside) + len(plan.missing) - failed
        self.text = f"Listo: {count(there, 'foto o vídeo', 'fotos y vídeos')} en ese disco."
        if failed:
            self.text += f" {count(failed, 'no se ha podido leer', 'no se han podido leer')}."
        if plan.away:
            self.text += f" Faltan {number(plan.away)}, de un disco o un ordenador que no contesta."
        elif everything and not failed:
            remind.note(con, LAST, str(plan.folder.parent), last)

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


def copier_of(lib: Library) -> Copier:
    """Return what makes the copies, which goes on without its page."""
    lib.copier = lib.copier or Copier(lib.database)
    return lib.copier


def backup_section(lib: Library) -> None:
    """Offer to prepare a disk, and say in the library when the last copy was made."""
    html("Discos" + info(
        "Un disco externo o un USB puede guardar tus fotos por si el ordenador se estropea, hacer"
        " que la tele las ponga con el ordenador apagado, o las dos cosas. Vale uno que ya tenga"
        " cosas: no se tocan."
    ), "h2").classes("gap")  # fmt: skip
    with ui.element("div").classes("row").style("margin:14px 0"):
        button("Preparar un disco", lambda: ui.navigate.to("/disco"))
    last = db.read_setting(lib.con, LAST, {})
    if last or copier_of(lib).running:
        text = f"La última completa, {_when(last['at'])}, en {last['place']}" if last else ""
        if copier_of(lib).running:
            text = "Se está copiando"
        with ui.element("div").classes("place"):
            html(f"<b>Copia de seguridad</b><small>{escape(text)}</small>")
            button("Abrir", lambda: ui.navigate.to("/copia"))


def backup_page(
    lib: Library, chosen: tuple[str, list[int]] | None = None, there: Path | None = None
) -> None:
    """Copy everything, some folders, or the photos of a search. The disk may be chosen already."""
    copier = copier_of(lib)
    places = folders.list_folders(lib.con)
    theirs = cloud.list_house_folders(lib.con) if places else []
    used = {folder.id for folder in places}  # the folders that are copied
    some = whole = opened = looking = False
    disks: list[tuple[Path, str]] = []
    place: Path | None = None
    plan: backup.Plan | None = None
    quick: backup.Check | None = None  # what is seen of the copy without reading it whole
    problem = ""

    async def choose(path: Path) -> None:
        """See what is missing in a disk."""
        nonlocal place, plan, quick, looking, problem
        place, plan, looking, problem = path, None, True, ""
        section.refresh()
        asked = path, set(used), whole, chosen

        def look() -> tuple[backup.Plan, backup.Check | None]:
            con = db.connect(lib.database)
            try:
                only = sorted(used) if some else None
                near = lib.sharing.list_near() if lib.sharing else set()
                plan = backup.look(con, path, only, chosen and chosen[1], whole, near)
                return plan, backup.check(con, plan.folder) if backup.find_copy(path) else None
            finally:
                con.close()

        try:
            found, state = await run.io_bound(look)
        except (BackupError, OSError) as error:
            found = state = None
            said = str(error) if isinstance(error, BackupError) else "No se puede leer ese disco."
        if asked != (place, used, whole, chosen):  # it was changed meanwhile
            return
        plan, quick, looking, problem = found, state, False, "" if found else said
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
        used.clear()  # each one is chosen, so that nothing is copied without knowing it
        if not value:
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
        copier.bring = lib.media.away
        copier.copy(plan, not chosen and {folder.id for folder in places} <= used)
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
        names = {one: pair["name"] for one, pair in lib.sharing.pairs().items()} if theirs else {}
        here = [(folder.id, str(folder.path), folder.photos) for folder in places]
        house, ours = (
            [(one.id, f"{one.name}, en {names.get(one.computer, 'otro ordenador')}", one.photos)
             for one in theirs if one.is_only_ours == only]
            for only in (False, True)
        )  # fmt: skip
        for title, group in (
            ("Este ordenador", here), ("De la casa", house), ("Solo contigo", ours),
        ):  # fmt: skip
            if group and theirs:
                html(title, "h3").classes("group")
            for one in group:
                one_folder(*one)
        if theirs:
            html("Las de otro ordenador se traen por el wifi, así que tardan más, y tiene que estar"
                 " encendido.", "p").classes("mute")  # fmt: skip

    def one_folder(folder: int, path: str, many: int) -> None:
        on, name = folder in used, escape(path)
        with ui.element("div").classes("place"):
            html(f"<b>{name}</b><small>{count(many, 'foto o vídeo', 'fotos y vídeos')}</small>")
            box = ui.element("button").classes("tick").on("click", lambda: turn(folder))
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
            html("Conecta un disco o un USB a este ordenador y saldrá aquí.", "p").classes("mute")
        if not place:
            button("Elegir una carpeta", pick, "plain" if disks else "").style("margin-top:14px")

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
            text = f"{number(plan.away)} no se pueden copiar ahora: su disco o su ordenador no"
            text += " contesta."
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
        if quick:
            health(quick)

    def health(found: backup.Check) -> None:
        """Say how the copy that there was is, and offer to read it whole."""
        html("La copia que ya tenías" + info(
            "Un disco puede estropear una foto sin avisar. «Revisar la copia» las lee todas y las"
            " compara con las que copiaste. Con muchas tarda, y se puede parar."
        ), "h2").classes("gap")  # fmt: skip
        many = len(found.problems)
        text = f"{count(many, 'foto falta o ha cambiado', 'fotos faltan o han cambiado')}."
        html(text if many else "A simple vista no falta nada.", "p").classes("mute").style(
            "margin:4px 0 14px"
        )
        with ui.element("div").classes("row"):
            if many:
                button("Ver qué ha pasado", lambda: show(found))
            button("Revisar la copia", lambda: revise(found.folder), "plain" if many else "")

    def show(found: backup.Check) -> None:
        copier.found = found
        section.refresh()

    def revise(folder: Path, again: bool = False) -> None:
        copier.check(folder, again)
        section.refresh()

    def checked(found: backup.Check) -> None:
        """Say what is not well in the copy, and ask what to do."""
        problems, outside = found.problems, found.outside
        bad = len(problems) + len(found.names)
        seen = count(found.seen, "foto o vídeo", "fotos y vídeos")
        html("La copia tiene algo que mirar" if bad else "La copia está bien", "h2").classes("gap")
        if not bad:
            html(f"{seen}, como los dejaste.", "p").classes("mute").props("role=status")
        for kind, one, more, why in (
            (backup.MISSING, "falta", "faltan", "Se han borrado de la copia."),
            (backup.DAMAGED, "está dañada", "están dañadas",
             "El disco ya no devuelve lo que se copió. Si pasa más veces, cambia de disco."),
            (backup.CHANGED, "ha cambiado", "han cambiado", "Alguien las ha modificado ahí."),
        ):  # fmt: skip
            if some := found.of(kind):
                with ui.element("div").classes("place"):
                    html(f"<b>{count(len(some), one, more)}</b><small>{why}</small>")
                with ui.element("details").classes("tip").style("margin:0 0 10px"):
                    html("Cuáles son", "summary")
                    names = "<br>".join(escape(problem.path) for problem in some[:MOST])
                    rest = len(some) - MOST
                    html(names + (f"<br>Y {number(rest)} más" if rest > 0 else ""), "p")
        if found.names:
            html("Los nombres y las caras de la copia están dañados.", "p").style("margin-top:14px")
        if outside:
            text = count(outside, "foto que estaba", "fotos que estaban")
            html(f"{text} en otra carpeta de ese disco ya no está ahí. Pulsa «Copiar» para tenerla"
                 " en la copia." if outside == 1 else
                 f"{text} en otras carpetas de ese disco ya no están ahí. Pulsa «Copiar» para"
                 " tenerlas en la copia.", "p").style("margin-top:14px")  # fmt: skip
        if found.ignored:
            with ui.element("div").classes("row").style("margin-top:14px"):
                text = count(found.ignored, "que ignoraste sigue", "que ignoraste siguen")
                html(f"{text} igual.", "span").classes("mute")
                button("Verlas", lambda: revise(found.folder, True), "plain")
        lost = len(problems) - len(found.fixable)
        if bad:
            html("«Arreglar» vuelve a copiar las de este ordenador. No borra nada: las que están"
                 f" mal pasan a la carpeta «{backup.ASIDE}» de la copia.", "p").classes(
                "mute").style("margin-top:14px")  # fmt: skip
        if lost:
            html(f"{count(lost, 'no se puede', 'no se pueden')} arreglar ahora: la foto original no"
                 " está en este ordenador, o su disco no está conectado.", "p").classes(
                "mute")  # fmt: skip
        with ui.element("div").classes("row").style("margin-top:18px"):
            if found.fixable or found.names:
                button("Arreglar", lambda: mend(found), "main")
            if problems:
                button("Ignorar", lambda: leave(found))
            button("Ahora no" if bad else "Vale", back, "plain" if bad else "main")

    def mend(found: backup.Check) -> None:
        copier.repair(found)
        section.refresh()

    async def leave(found: backup.Check) -> None:
        try:
            await run.io_bound(backup.ignore, found)
        except OSError:
            tell("No se puede escribir en ese disco. Comprueba que está conectado.")
            return
        tell("No se te volverá a avisar, salvo que cambien otra vez.")
        await back()

    async def back() -> None:
        copier.found = None
        section.refresh()
        await again()

    def going() -> None:
        share = copier.done / copier.total if copier.total else 0
        text = f"{write_size(copier.done)} de {write_size(copier.total)}"
        with ui.element("div").classes("place gap"):
            html(f"<b>{copier.doing}</b><small role=status>{text}</small>")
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
                if copier.whole_disk and lib.saver:
                    button("Usarlo también en la tele", for_television)
                    html(info(
                        "Eliges con una búsqueda qué puede enseñar la tele de esta copia. Las fotos"
                        " no se repiten."
                    ), "span")  # fmt: skip

    def for_television() -> None:
        forget()
        ui.navigate.to("/disco?para=tele")

    def forget() -> None:
        nonlocal place, plan, looking
        copier.found = None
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
        elif copier.found:
            checked(copier.found)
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
            html("Recuperar una copia de seguridad", "summary")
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
        now = copier.running, copier.done // 10_000_000, copier.text, copier.ended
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
        html("Copia de seguridad" if places else "Recuperar una copia de seguridad", "h1")
        if places:
            html("Tus fotos y vídeos originales, con los nombres y las caras, en otro disco. La"
                 " copia nunca borra nada.", "p").classes("mute lead")  # fmt: skip
        section()
        ui.timer(1, tick)
        if there and not copier.running:
            ui.timer(0.1, lambda: choose(there), once=True)
