"""How the backup of each disk is, and what can be done with it: a disk only has one."""

from collections.abc import Callable
from html import escape
from pathlib import Path

from nicegui import ui

from . import db, externals, idle, remind
from .backup_page import SOON, halfway, is_soon, say_when
from .pace import meter
from .resume import bring_up_to_date
from .shell import Library, button, count, html, info, list_tasks


def is_copying_in(lib: Library, disk: externals.External) -> bool:
    """Tell whether its backup is being made, read or repaired now."""
    copier = lib.copier
    return bool(copier and copier.running and externals.is_in(copier.place, disk))


def find_left(lib: Library, disk: externals.External) -> dict:
    """Return the copy that was left halfway, if it was in this disk."""
    left = db.read_setting(lib.con, remind.LEFT, {})
    same = left and (left.get("disk") or disk.id) == disk.id
    return left if same and externals.is_in(left["place"], disk) else {}


def _find_last(lib: Library, disk: externals.External) -> dict:
    last = db.read_setting(lib.con, remind.BACKUP, {})
    same = last and (last.get("disk") or disk.id) == disk.id
    return last if same and externals.is_in(last["place"], disk) else {}


def _count_new(lib: Library, disk: externals.External) -> int:
    """Return how many photos have come since the last copy in this disk."""
    last = _find_last(lib, disk).get("file")
    return remind.count_new(lib.con, last) if last else 0


def describe(lib: Library, disk: externals.External) -> str:
    """Say how the backup of a disk is."""
    if is_copying_in(lib, disk):
        return next(task.text for task in list_tasks(lib) if task.kind == "copy")
    if find_left(lib, disk):
        return f"La copia está a medias. {lib.paused}"
    if last := _find_last(lib, disk):
        text = f"Copia de seguridad de {say_when(last['at'])}"
        new = _count_new(lib, disk)
        return text + (f". {count(new, 'foto nueva', 'fotos nuevas')} sin guardar" if new else "")
    return "Tiene una copia de seguridad"


def bring_button(lib: Library, disk: externals.External, redraw: Callable[[], object]) -> None:
    """Offer to bring the backup of a disk up to date, or to go on with it."""
    if not disk.copy or not disk.here or is_copying_in(lib, disk):
        return
    left = find_left(lib, disk)
    if left and is_soon(lib):
        return

    def bring() -> None:
        if left:
            remind.go_on(lib.con)
            lib.paused = SOON
        else:
            bring_up_to_date(lib, Path(disk.root), disk.id)
        redraw()

    text = "Seguir" if left else "Ponerla al día"
    button(text, bring, "main" if left or _count_new(lib, disk) else "")


def copies_section(lib: Library) -> None:
    """Show what is being copied, and how the backup of each disk is."""

    @ui.refreshable
    def section() -> None:
        nonlocal going
        going = []
        html("Copias" + info(
            "La copia de seguridad guarda tus fotos en otro disco. El disco de la tele lleva las"
            " que se ven en ella sin el ordenador. Si algo se corta, la copia sigue sola."
        ), "h2")  # fmt: skip
        copier, filler = lib.copier, lib.filler
        if copier and copier.running:
            going.append(meter(copier.doing, copier))
        if filler and filler.running:
            going.append(meter("Disco de la tele", filler, in_bytes=False))
        if going:
            html(f"No desconectes el disco. {idle.explain_awake()}", "p").classes("mute")
        if lib.exporting:
            html("Copiando fotos a una carpeta…", "p").classes("mute")
        disks = [disk for disk in lib.externals if disk.copy]
        for disk in disks:
            if is_copying_in(lib, disk):
                continue
            here = "" if disk.here else ". No está conectado"
            with ui.element("div").classes("place"):
                text = escape(describe(lib, disk) + here)
                html(f"<b>{escape(disk.name)}</b><small role=status>{text}</small>")
                bring_button(lib, disk, section.refresh)
        if not any(find_left(lib, disk) for disk in disks):
            halfway(lib, section.refresh)
        if not disks and not going:
            with ui.element("div").classes("place"):
                html("<b>Aún no hay ninguna copia</b><small>Vale cualquier disco externo</small>")
                button("Preparar un disco", lambda: ui.navigate.to("/disco"))

    def look() -> tuple:
        running = [bool(one and one.running) for one in (lib.copier, lib.filler)]
        disks = [(disk.id, disk.here, disk.copy) for disk in lib.externals]
        doing = lib.copier and lib.copier.doing
        return running, doing, disks, lib.paused, bool(lib.exporting)

    def tick() -> None:
        nonlocal seen
        if (now := look()) != seen:
            seen = now
            section.refresh()
        for refresh in going:
            refresh()

    going: list[Callable[[], None]] = []
    seen = look()
    with ui.element("section").classes("activity copy").props("id=copy"):
        section()
    ui.timer(1, tick)
