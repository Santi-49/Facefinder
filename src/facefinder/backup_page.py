"""The page of the backup: choose a disk, see what is missing in it, and copy it."""

import logging
import shutil
import threading
import time
from collections.abc import Callable
from html import escape
from pathlib import Path

from nicegui import run, ui

from . import backup, choice, db, externals, folders, idle, remind, vault
from .backup import BackupError
from .choose_page import Chooser
from .disk_page import list_disks
from .drives import is_there
from .pace import Pace, meter, write_size
from .shell import (
    Library,
    ask_folder,
    ask_sure,
    ask_text,
    button,
    count,
    html,
    info,
    number,
    page,
    switch,
    tell,
)
from .update import restart

log = logging.getLogger(__name__)

MOST = 100  # names of photos that are told, of those that are not well
SOON, LOOKING = "Sigue en un momento.", "Mirando lo que falta."  # why it does not go on yet
LAST = remind.BACKUP  # in the settings, where the last copy is and when it was finished


class Copier:
    """Copies in the background, and tells how it goes."""

    def __init__(self, database: Path) -> None:
        self._database = database
        self._thread: threading.Thread | None = None
        self._stop = False
        self.done = self.total = 0  # bytes
        self.pace = Pace()
        self.step, self.step_share = "", 0.0  # what it does, if it is not to copy photos
        self.before = 0  # bytes that were already there
        self.plan: backup.Plan | None = None
        self.text = ""  # how it ended
        self.where: Path | None = None  # what was brought back
        self.opens_again = False  # the names wait for that
        self.place: Path | None = None  # where it is copying or reading
        self.whole_disk = False  # whether the copy is where a television could use it
        self.after: Callable[[], None] | None = None  # what comes then, if it goes well
        self.bring = lambda kind, photo, to: None  # what only another computer has: see share.py
        self.found: backup.Check | None = None  # how the copy is
        self.doing = "Copiando"
        self.failed = self.stopped = False  # and whether it was because of a problem, or the user
        self.alone = False  # nobody has asked for it now: see resume.py
        self.mended = 0  # those that were damaged when it was read
        self.ended = 0  # how many times, as one may begin and end before the page looks

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def copy(
        self, plan: backup.Plan, everything: bool, order: dict | None = None, alone: bool = False
    ) -> None:
        """Copy what is missing. The order is what was asked for, to go on with it if it is cut."""
        if self.running:
            return
        self.place = plan.folder
        left = (order or {}) | {"place": str(plan.folder.parent)}
        self._start(
            lambda con: self._copy(con, plan, everything, left),
            plan.had + plan.needed,
            before=plan.had,
        )
        self.alone, self.plan = alone, plan

    def mend(self, found: backup.Check) -> None:
        """Put back what is not well, without anybody asking for it."""
        self.repair(found)
        self.alone = True

    def check(self, folder: Path, again: bool = False) -> None:
        """Read the copy whole, to see whether it is well."""

        self.place = folder

        def work(con) -> None:
            self.total = backup.weigh(folder)
            found = backup.check(con, folder, self._going, again)
            self.mended = 0 if again else backup.mend(found, con, self._going)
            self.found = found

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

    def _start(self, work: Callable, total: int, doing: str = "Copiando", before: int = 0) -> None:
        if self.running:
            return
        self.doing, self.found = doing, None
        self.done, self.total, self.text, self.pace = before, total, "", Pace()
        self.before, self.plan = before, None
        self._stop, self.where, self.opens_again = False, None, False
        self.whole_disk = self.failed = self.stopped = self.alone = False
        self.mended, self.step, self.step_share = 0, "", 0.0
        self._thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self._thread.start()

    def give_up(self, why: str) -> None:
        """Say why a copy that nobody was looking at cannot be made."""
        self.doing, self.text, self.failed, self.alone = "Copiando", why, True, True
        self.stopped = False
        self.ended += 1

    def _tell(self, step: str, share: float = 0) -> None:
        self.step, self.step_share = step, share

    @property
    def detail(self) -> str:
        """Say how many photos there are, and which ones go now."""
        if not self.plan or self.step:
            return ""
        there = self.plan.there + len(self.plan.outside)
        text = f"{number(there + self.plan.copied)} de {number(there + len(self.plan.missing))}"
        text += " fotos y vídeos"
        if self.plan.now:
            text += f". Ahora, {self.plan.now[0]}"
            if rest := len(self.plan.now) - 1:
                text += f" y {rest} más"
        return text

    def _going(self, size: int) -> None:
        self.done += size
        self.pace.note(self.done)
        if self._stop:
            raise KeyboardInterrupt

    def _run(self, work: Callable) -> None:
        con = db.connect(self._database)  # one of its own, as it works in another thread
        try:
            work(con)
        except KeyboardInterrupt:
            self.stopped = True
            self.text = "Parado. Lo copiado se queda, y cuando quieras sigue por donde iba."
            if self.doing == "Revisando":
                self.text = "Parado. No se ha terminado de revisar."
            elif left := db.read_setting(con, remind.LEFT, {}):
                remind.note_left(con, left | {"stopped": True})
        except BackupError as error:
            self.failed, self.text = True, str(error)
        except Exception:
            self.failed = True
            log.exception("The backup could not be finished")
            self.text = "No se ha podido terminar. Vuelve a empezar."
            if self.doing == "Copiando":
                self.text = "Se ha parado. Se vuelve a intentar solo, y sigue por donde iba."
        else:
            if self.after:
                self.after()
        finally:
            log.info("The backup ends: %d of %d", self.done, self.total)
            self.after = None
            self.ended += 1
            con.close()

    def _copy(self, con, plan: backup.Plan, everything: bool, left: dict) -> None:
        root = plan.folder.anchor.upper()
        disks = externals.list_connected().items()
        disk = next((one for one, (where, _) in disks if where.upper() == root), "")
        remind.note_left(con, left | {"disk": disk})
        last = remind.last_file(con)
        place = plan.folder.parent
        failed = backup.fill(
            plan, con, self._going, self.bring, self._tell,
            lambda moves: disk.follow_moves(place, moves),
        )  # fmt: skip
        self.whole_disk = plan.folder.parent.is_mount()
        self._tell("Comprobando la copia")
        found = backup.check(con, plan.folder)
        fixed = backup.mend(found, con)
        remind.leave_left(con)
        there = plan.there + len(plan.outside) + len(plan.missing) - failed
        self.text = f"Listo: {count(there, 'foto o vídeo', 'fotos y vídeos')} en ese disco."
        if failed:
            self.text += f" {count(failed, 'no se ha podido leer', 'no se han podido leer')}."
        if fixed:
            self.text += f" {count(fixed, 'estaba dañada y se ha', 'estaban dañadas y se han')}"
            self.text += " vuelto a copiar."
        if plan.away:
            self.text += f" Faltan {number(plan.away)}, de un disco o un ordenador sin conectar."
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


def say_when(at: float) -> str:
    days = int((time.time() - at) // 86400)
    return "hoy" if days < 1 else "ayer" if days == 1 else f"hace {number(days)} días"


def copier_of(lib: Library) -> Copier:
    """Return what makes the copies, which goes on without its page."""
    lib.copier = lib.copier or Copier(lib.database)
    return lib.copier


def is_soon(lib: Library) -> bool:
    """Tell whether the copy that was left halfway is about to go on."""
    return lib.paused.startswith((SOON, LOOKING))


def halfway(lib: Library, redraw: Callable[[], object]) -> None:
    """Say that a copy was not finished, and offer to go on with it."""
    left = db.read_setting(lib.con, remind.LEFT, {})
    if not left or copier_of(lib).running:
        return

    def go_on() -> None:
        remind.go_on(lib.con)
        lib.paused = SOON
        ui.navigate.to("/copia")

    def leave() -> None:
        remind.leave_left(lib.con)
        lib.paused = ""
        redraw()

    with ui.element("div").classes("place gap"):
        text = lib.paused or f"En {left['place']}"
        html(f"<b>La copia está a medias</b><small role=status>{escape(text)}</small>")
        if not is_soon(lib):
            button("Seguir", go_on, "main")
        button("Olvidarla", leave, "plain")


def backup_section(lib: Library) -> None:
    """Say how the last copy is, unless the row of its disk already says it."""
    ours = [disk for disk in lib.externals if disk.copy]  # they say it themselves
    left = db.read_setting(lib.con, remind.LEFT, {})
    if left and not any(externals.is_in(left["place"], disk) for disk in ours):
        halfway(lib, lambda: ui.navigate.to("/dispositivos"))
    copier = copier_of(lib)
    if copier.running and any(externals.is_in(copier.place, disk) for disk in ours):
        return
    last = db.read_setting(lib.con, LAST, {})
    if last and any(externals.is_in(last["place"], disk) for disk in ours):
        return
    if last or copier_of(lib).running:
        text = f"La última completa, {say_when(last['at'])}, en {last['place']}" if last else ""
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
    whole = opened = looking = False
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
        asked = path, whole, chosen

        def look() -> tuple[backup.Plan, backup.Check | None]:
            con = db.connect(lib.database)
            try:
                near = lib.sharing.list_near() if lib.sharing else set()
                photos = choice.find_for_copy(con, choice.read_copy(con))
                plan = backup.look(con, path, None, chosen[1] if chosen else photos, whole, near)
                return plan, backup.check(con, plan.folder) if backup.find_copy(path) else None
            finally:
                con.close()

        try:
            found, state = await run.io_bound(look)
        except (BackupError, OSError) as error:
            found = state = None
            said = str(error) if isinstance(error, BackupError) else "No se puede leer ese disco."
        if asked != (place, whole, chosen):  # it was changed meanwhile
            return
        plan, quick, looking, problem = found, state, False, "" if found else said
        if found:  # there may already be one in another folder of the disk
            place = found.folder.parent
        section.refresh()

    async def again() -> None:
        section.refresh()
        if place:
            await choose(place)

    async def pick() -> None:
        if path := await ask_folder():
            await choose(path)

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
        copier.copy(plan, not chosen, {"whole": whole, "photos": chosen and chosen[1]})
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
        less = Chooser(lib, choice.read_copy(lib.con), lambda: None, is_copy=True).tell()
        with ui.element("div").classes("place"):
            html(f"<b>{escape(less) if less else 'Todo'}</b>"
                 "<small>Y siempre los nombres y las caras</small>")  # fmt: skip
            button(
                "Elegir qué fotos", lambda: ui.navigate.to(f"/disco{'?ahora=1' if place else ''}")
            )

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
                text += (
                    f". {count(len(plan.moves), 'cambia', 'cambian')} de nombre o de carpeta"
                    * bool(plan.moves)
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
        if copier.mended:
            html(f"{count(copier.mended, 'estaba dañada y se ha', 'estaban dañadas y se han')}"
                 " vuelto a copiar. Si pasa más veces, cambia de disco.", "p").style(
                "margin-top:14px")  # fmt: skip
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
            html("«Arreglar» las vuelve a copiar." + info(
                f"No borra nada: las que están mal pasan a la carpeta «{backup.ASIDE}» de la copia."
            ), "p").classes("mute").style("margin-top:14px")  # fmt: skip
        if lost:
            html(f"{count(lost, 'no se puede', 'no se pueden')} arreglar ahora, porque la"
                 " original no está conectada.", "p").classes(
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
        nonlocal refresh
        refresh = meter(copier.doing, copier)
        html(f"No desconectes el disco. {idle.explain_awake()}", "p").classes("mute")

    def ended() -> None:
        html(escape(copier.text), "p").props("role=status").classes("gap")
        with ui.element("div").classes("row").style("margin-top:14px"):
            if copier.opens_again:
                button("Abrir de nuevo Facefinder", lambda: restart(lib.leave), "main")
            elif copier.where:
                button("Usar estas fotos", use, "main")
            else:
                if copier.stopped and copier.doing == "Copiando":
                    button("Seguir", resume, "main")
                button("Vale", forget, "plain" if copier.stopped else "main")
                if copier.whole_disk and lib.saver:
                    button("Usarlo también en la tele", for_television)
                    html(info(
                        "Eliges con una búsqueda qué puede enseñar la tele de esta copia. Las fotos"
                        " no se repiten."
                    ), "span")  # fmt: skip

    def resume() -> None:
        remind.go_on(lib.con)
        lib.paused = SOON
        forget()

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
            halfway(lib, section.refresh)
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
        html("Conecta el disco y elige dónde dejar las fotos.", "p").classes("mute lead gap")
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

        def look(only_photos: bool = False) -> backup.Return:
            con = db.connect(lib.database)
            try:
                return backup.look_back(con, copy, target, only_photos)
            finally:
                con.close()

        try:
            try:
                plan = await run.io_bound(look)
            except backup.LockedError:
                text = await ask_text("Código de recuperación. Si no lo tienes, cierra esto.")
                if text and not vault.read_code(lib.con, text):
                    raise BackupError("Ese código no es correcto. Revísalo.") from None
                if not text and not await ask_sure(
                    "¿Recuperar solo las fotos?",
                    "Los nombres van cifrados y sin el código no vuelven. Si otro ordenador de"
                    " casa los tiene, empareja este después y te los pasa. Si no, Facefinder"
                    " vuelve a procesar las fotos y pones los nombres otra vez.",
                    "Recuperar las fotos",
                ):
                    return
                plan = await run.io_bound(look, not text)
            copier.bring_back(plan)
        except (BackupError, OSError) as error:
            tell(str(error))
        section.refresh()

    async def tick() -> None:
        nonlocal seen, disks
        now = copier.running, copier.text, copier.ended, lib.paused
        if now != seen:
            seen = now
            section.refresh()
        elif copier.running and refresh:
            refresh()
        if not copier.running:  # one may be connected now
            found = await run.io_bound(list_disks)
            if found != disks:
                disks = found
                section.refresh()

    seen: tuple | None = None
    refresh: Callable[[], None] | None = None  # brings up to date what is being copied
    with page(lib, "Dispositivos"), ui.element("div").classes("work"):
        html("Copia de seguridad" if places else "Recuperar una copia de seguridad", "h1")
        if places:
            html("Tus fotos y sus nombres, en otro disco. No borra nada.", "p").classes("mute lead")
        section()
        ui.timer(1, tick)
        if there and not copier.running:
            ui.timer(0.1, lambda: choose(there), once=True)
