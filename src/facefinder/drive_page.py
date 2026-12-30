"""The page that prepares a disk: which one, what for, and that is all."""

import asyncio
import shutil
from html import escape
from pathlib import Path

from nicegui import background_tasks, run, ui

from . import backup, choice, db, disk
from .backup import BackupError
from .backup_page import copier_of
from .choose_page import Chooser
from .disk_page import SOME, Filler, has_exfat, list_disks
from .disk_page import _size as write_size
from .eject import eject_button
from .shell import (
    Library,
    ask_folder,
    button,
    count,
    html,
    icon,
    info,
    number,
    page,
    quoted,
    switch,
)

USUAL = 2000  # photos for a television, which are enough for months and fit anywhere


CALM = 1.0  # seconds without changing anything, to look at the disk again


def drive_page(
    lib: Library,
    only_television: bool = False,
    there_already: bool = False,
    first: Path | None = None,
) -> None:
    """Prepare a disk to keep the photos, to have them on the television, or for both."""
    copier, saver = copier_of(lib), lib.saver
    if saver:
        lib.filler = lib.filler or Filler(saver, lib.media)
    filler = lib.filler
    disks: list[tuple[Path, str]] = []
    place: Path | None = None
    in_television = there_already  # the disk is there, and the photos go through the network
    keeps, shows = not only_television, only_television or lib.has_television()
    plan: backup.Plan | None = None
    problem = ""
    opened = "tv" if there_already else ""  # for which of them the photos are being chosen
    looked = 0, 0  # photos, while it sees what there is in the disk, and how many there are
    looking: ui.element | None = None  # where that is said
    at_once = False  # whether to begin as soon as it is known
    asked = 0  # so that only the last thing that was asked is told
    weights: dict[str, tuple[int, int]] = {}  # how many photos of each, and their bytes
    most = saver.disk_most if saver and saver.has_disk else USUAL
    original = saver.disk_original if saver else False
    guests = not (saver and saver.has_disk) or bool(saver.disk_people)
    in_it: dict | None = None

    def there() -> dict | None:
        """Return the disk that is in the television now, if it can be used."""
        return in_it

    def look_in_television() -> dict | None:
        told = saver and saver.state()["disk"]
        return told if told and told["there"] and saver.disk_wish != "on" else None

    async def choose(path: Path) -> None:
        nonlocal place, in_television, keeps, shows
        place, in_television = path, False
        had = bool(backup.find_copy(path)), (path / disk.OURS).is_dir()
        if any(had) and not only_television:  # what it is already used for
            keeps, shows = had
        await measure()

    def choose_television() -> None:
        nonlocal in_television, place, plan
        in_television, place, plan = True, None, None
        background_tasks.create(measure())

    async def pick() -> None:
        if path := await ask_folder():
            await choose(path)

    def forget() -> None:
        nonlocal place, in_television, plan, problem, opened
        copier.text = ""
        if filler:
            filler.text = ""
        place, in_television, plan, problem, opened = None, False, None, "", ""
        section.refresh()

    async def measure() -> None:
        """See how much goes to the disk and what is missing in it, once nothing changes."""
        nonlocal plan, problem, asked, weights, looked, at_once
        asked += 1
        mine, plan, problem, looked, at_once = asked, None, "", (0, 0), False
        section.refresh()
        await asyncio.sleep(CALM if weights else 0)
        if mine != asked:
            return
        where = place if keeps and not in_television else None
        both = keeps and not in_television
        ours, theirs = copy.choice, television.choice if television else None

        def weigh(what: str) -> tuple[int, int]:
            if what == "tv":
                many, small, whole = disk.weigh_choice(saver, theirs, 0 if both else most)
                return many, whole if original else small
            con = db.connect(lib.database)
            try:
                return choice.weigh_copy(con, ours)
            finally:
                con.close()

        def going(done: int, total: int) -> None:
            nonlocal looked
            if mine != asked:  # something else was chosen meanwhile
                raise KeyboardInterrupt
            looked = done, total

        def see() -> backup.Plan | None:
            con = db.connect(lib.database)
            try:
                photos = choice.find_for_copy(con, ours)
                near = lib.sharing.list_near() if lib.sharing else set()
                return backup.look(con, where, photos=photos, near=near, going=going)
            except KeyboardInterrupt:
                return None
            finally:
                con.close()

        found, seen_plan, said = {}, None, ""
        try:
            for what, wanted in (("copy", both), ("tv", shows and theirs)):
                if wanted:
                    found[what] = await run.io_bound(weigh, what)
                    if mine != asked:
                        return
                    weights = weights | found  # each number as soon as it is known
                    section.refresh()
            if where:
                seen_plan = await run.io_bound(see)
        except (BackupError, OSError) as error:
            found = {}
            said = str(error) if isinstance(error, BackupError) else "No se puede leer ese disco."
        if mine != asked:
            return
        weights, plan, problem = found, seen_plan, said
        ready, at_once = at_once and not problem and (not plan or plan.fits), False
        section.refresh()
        if ready:
            begin()

    def start(now: bool) -> None:
        """Begin as soon as it has looked at everything, or not."""
        nonlocal at_once
        at_once = now
        section.refresh()

    def say_looked() -> str:
        done, total = looked
        if not total:
            return "Mirando lo que ya tiene…"
        return f"Mirando lo que ya tiene: {number(done)} de {number(total)}"

    def changed() -> None:
        background_tasks.create(measure())

    def is_whole() -> bool:
        """Tell whether it is a disk and not one of its folders, that a television does not see."""
        return bool(place) and (place.is_mount() or place in [path for path, _ in disks])

    async def turn(what: str) -> None:
        nonlocal keeps, shows
        if what == "keeps":
            keeps = not keeps
        else:
            shows = not shows
        await measure()

    def begin() -> None:
        choice.keep_copy(lib.con, copy.choice)
        many = 0 if keeps and not in_television else most  # those of the copy take no room
        if shows or in_television:
            known = [person["id"] for person in saver.list_people()[0]]
            out = set(television.choice.without)
            saver.choose_disk(television.choice)
            saver.choose_disk_people([one for one in known if guests and one not in out])
        if in_television:
            saver.use_disk(True, many, original)
            ui.navigate.to("/biblioteca")
            return
        target = place

        def fill() -> None:  # it may be in the thread that has made the copy
            filler.start(target, many, original)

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
                called = next((name for path, name in disks if path == place), "")
                name = f"{called} ({place.drive or place})" if called else str(place)
                name = "El que está en la tele" if in_television else name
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

    def purpose(what: str, on: bool, image: str, name: str, text: str, chooser: Chooser) -> None:
        """Show one of the two things that the disk can be for, with its own photos."""
        here = opened == what and on
        with ui.element("section").classes("purpose on" if on else "purpose"):
            with ui.element("div").classes("place"):
                html(icon(image)).style("display:contents")
                with ui.element("div"):
                    html(f"<b>{name}</b><small>{text}</small>")
                if not in_television:
                    box = ui.element("button").classes("tick").on("click", lambda: turn_on(what))
                    box.props(
                        f"role=checkbox aria-checked={str(on).lower()} aria-label={quoted(name)}"
                    )
            if not on:
                return
            with ui.element("div").classes("row chosen"):
                many = weights.get(what)
                said = "Calculando…" if not many else count(
                    many[0], "foto o vídeo", "fotos y vídeos")  # fmt: skip
                less = chooser.tell()
                html(f"<b>{'Todo' if not less else said}</b>"
                     f"<small>{escape(less) if less else said}</small>")  # fmt: skip
                button("Listo" if here else "Elegir qué fotos", lambda: open_choice(what),
                       "main" if here else "",
                       ).props(f"aria-expanded={str(here).lower()}")  # fmt: skip
            if here:
                with ui.element("div").classes("chooser"):
                    title = "Qué se guarda en la copia" if what == "copy" else "Qué sale en la tele"
                    html(title, "h2")
                    html("Está todo marcado. Quita lo que no quieras.", "p").classes("mute")
                    chooser.draw()
                    if what == "tv":
                        for_television()
                    button("Listo", lambda: open_choice(what), "main").style("margin-top:22px")

    def for_television() -> None:
        """What only matters in a television."""
        with ui.element("div"):
            html("En la tele", "h3").classes("group")
            if in_television or not keeps:  # else the photos are those of the copy
                with ui.element("div").classes("row option-row"):
                    html(
                        "Cuántas"
                        + info("Con 2.000 hay para meses. Se reparten entre todos los años."),
                        "span",
                    )
                    switch(SOME, most, set_most)
                with ui.element("div").classes("row option-row"):
                    html("Calidad" + info(
                        "A tamaño de tele se ven igual en la pantalla y ocupan mucho menos."
                    ), "span")  # fmt: skip
                    switch({"Tamaño de tele": False, "Original": True}, original, set_original)
            with ui.element("div").classes("row option-row"):
                html("Elegir invitados sin el ordenador" + info(
                    "Con el mando o el móvil. Para eso, el disco guarda el nombre y la cara de la"
                    " gente que has dejado marcada."
                ), "span")  # fmt: skip
                switch({"Sí": True, "No": False}, guests, set_guests)

    def set_most(value: int) -> None:
        nonlocal most
        most = value
        changed()

    def set_original(value: bool) -> None:
        nonlocal original
        original = value
        changed()

    def set_guests(value: bool) -> None:
        nonlocal guests
        guests = value
        section.refresh()

    async def turn_on(what: str) -> None:
        nonlocal opened
        opened = "" if opened == what else opened
        await turn("keeps" if what == "copy" else "shows")

    def open_choice(what: str) -> None:
        nonlocal opened
        opened = "" if opened == what else what
        section.refresh()

    def what_for() -> None:
        html("Para qué" + info(
            "Con las dos cosas, la tele usa las fotos de la copia, sin repetirlas. Cada una se"
            " recuerda, y al volver a conectar el disco se ponen al día las dos."
        ), "h2").classes("gap")  # fmt: skip
        if not in_television:
            purpose("copy", keeps, "disk", "Copia de seguridad",
                    "Tus originales, por si se estropea el ordenador", copy)  # fmt: skip
        if saver and (in_television or is_whole()):
            purpose("tv", shows or in_television, "tv", "Verlas en la tele",
                    "Con el ordenador apagado", television)  # fmt: skip

    def summary() -> bool:
        """Say what is going to be copied. Return whether it can begin."""
        nonlocal looking
        looking = None
        if problem:
            html(escape(problem), "p").props("role=status")
            return False
        if not weights or keeps and place and not plan:
            looking = html(say_looked(), "p").classes("mute").props("role=status")
            return False
        if keeps and plan:
            many = count(len(plan.missing), "foto o vídeo", "fotos y vídeos")
            text = f"Se copian {many}, {write_size(plan.needed)}. Hay {write_size(plan.free)}"
            text = f"{text} libres." if plan.missing else "La copia ya tiene todas estas fotos."
            html(text, "p").classes("total")
            if plan.away:
                html(f"{number(plan.away)} no se copian ahora: su disco o su ordenador no está"
                     " conectado.", "p").classes("mute")  # fmt: skip
            if not plan.fits:
                html("No caben todas. Usa otro disco o quita algo de la copia.", "p")
        elif many := weights.get("tv"):
            text = f"Van {count(many[0], 'foto', 'fotos')}, unos {write_size(many[1])}."
            html(text, "p").classes("total")
        if shows and is_whole() and not has_exfat(place):
            html("Puede que tu tele no lea este disco." + info(
                "Está en formato NTFS, que muchas teles no leen. Con exFAT sí, pero cambiarlo borra"
                " todo lo que tenga."
            ), "p").style("margin-top:10px")  # fmt: skip
        return True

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
        what_for()
        if not (keeps or shows or in_television):
            return
        with ui.element("div").classes("go"):
            ready = summary()
            if opened or problem:
                return
            known = place and backup.find_copy(place)
            name = "Ponerlo al día" if known or in_television else "Preparar el disco"
            if ready:
                button(name, begin, "main")
            elif at_once:
                html("Empieza solo en cuanto acabe de mirar.", "p").props("role=status")
                button("Cancelar", lambda: start(False))
            else:
                button(name, lambda: start(True), "main")

    seen: tuple = ()

    async def tick() -> None:
        nonlocal disks, seen, in_it
        if looking:
            looking.set_content(say_looked())
        # In another thread, as it may be choosing among all the photos
        in_it = await run.io_bound(look_in_television)
        now = (
            copier.running, copier.done // 10_000_000, copier.text,
            *((filler.running, filler.done // 5, filler.text) if filler else ()),
            bool(there()),
        )  # fmt: skip
        found = await run.io_bound(list_disks) if not (place or copier.running) else disks
        if (now, found) != (seen, disks) and not opened:
            seen, disks = now, found
            section.refresh()

    copy = Chooser(lib, choice.read_copy(lib.con), changed, is_copy=True)
    television = Chooser(lib, saver.disk_choice, changed, is_copy=False) if saver else None
    with page(lib, "Biblioteca"), ui.element("div").classes("work"):
        html("Preparar un disco", "h1")
        html("Sirve uno que ya tenga cosas: no se tocan.", "p").classes("mute lead")
        section()
        ui.timer(1, tick)
        if there_already:
            ui.timer(0.1, measure, once=True)
        elif first:
            ui.timer(0.1, lambda: choose(first), once=True)
