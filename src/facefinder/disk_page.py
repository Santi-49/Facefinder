"""Prepare the disk of the television from the library, wherever it is connected."""

import ctypes
import logging
import os
import shutil
import sys
import threading
from html import escape
from pathlib import Path

from nicegui import run, ui

from . import disk
from .media import Media
from .saver import Saver
from .shell import Library, button, count, html, info, number, switch, tell

log = logging.getLogger(__name__)

REMOVABLE, FIXED = 2, 3  # what GetDriveTypeW calls them
SOME = {"500": 500, "2.000": 2000, "Todas": 0}


def _size(size: float) -> str:
    """Write some bytes as people say them."""
    big = size >= 1e9
    return f"{size / (1e9 if big else 1e6):.{1 if size < 1e10 and big else 0}f}".replace(
        ".", ","
    ) + (" GB" if big else " MB")


def list_disks() -> list[tuple[Path, str]]:
    """Return the disks where the photos can be left, with their names, but not the system one."""
    if sys.platform != "win32":
        return []
    kernel, found = ctypes.windll.kernel32, []
    for number_ in range(26):
        if not kernel.GetLogicalDrives() >> number_ & 1:
            continue
        path = f"{chr(65 + number_)}:\\"
        system = path[:2].upper() == os.environ.get("SystemDrive", "C:").upper()
        if system or kernel.GetDriveTypeW(path) not in (REMOVABLE, FIXED):
            continue
        name = ctypes.create_unicode_buffer(261)
        if kernel.GetVolumeInformationW(path, name, 261, None, None, None, None, 0):
            found.append((Path(path), name.value or "Disco"))
    return found


class Filler:
    """Fills a disk in the background, and tells how it goes."""

    def __init__(self, saver: Saver, media: Media) -> None:
        self._saver, self._media = saver, media
        self._thread: threading.Thread | None = None
        self._stop = False
        self.disk: Path | None = None
        self.done = self.total = 0
        self.text = ""  # how it ended

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, path: Path, most: int, original: bool = False) -> None:
        """Copy what is missing in a disk."""
        if self.running:
            return
        self._saver.limit_disk(most, original)
        self.disk, self.done, self.total, self.text = path, 0, 0, ""
        self._stop = False
        self._thread = threading.Thread(target=self._fill, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop. What is copied can already be used."""
        self._stop = True

    def _going(self, one: int) -> None:
        self.done += one
        if self._stop:
            raise KeyboardInterrupt

    def _fill(self) -> None:
        try:
            plan = disk.look(self.disk, self._saver)
            self.total = len(plan.wanted)
            self.done = self.total - len(plan.missing)
            failed = disk.fill(plan, self._saver, self._media, self._going)
            there = self.total - failed - plan.left_out
            self.text = f"Listo: {count(there, 'foto', 'fotos')}. Ya puedes"
            self.text += " expulsar el disco y conectarlo a la tele."
            if plan.left_out:
                self.text += f" No han cabido {number(plan.left_out)}: el disco está casi lleno."
        except KeyboardInterrupt:
            self.text = "Parado. Lo copiado ya sirve, y si vuelves a empezar sigue por donde iba."
        except disk.DiskError as error:
            self.text = str(error)
        except Exception:
            log.exception("The disk could not be filled")
            self.text = "No se ha podido terminar. Vuelve a empezar: sigue por donde iba."


def disk_section(lib: Library) -> None:
    """Show what there is to have the television without the computer."""
    saver = lib.saver
    if not saver:
        return
    lib.filler = lib.filler or Filler(saver, lib.media)
    filler = lib.filler
    disks: list[tuple[Path, str]] = []
    most, opened, seen = 2000, False, None
    original, who = False, set(saver.disk_people)  # nothing changes until it is saved
    weight: tuple[int, int, int] | None = None  # how many photos, and their two sizes

    def told() -> dict | None:
        return saver.state()["disk"]

    @ui.refreshable
    def section() -> None:
        html("Disco para la tele" + info(
            "Lleva copias pequeñas de tus fotos, con los nombres. Vale un disco o un USB que ya"
            " tenga cosas: no se tocan, y las fotos que ya estén en él no se copian otra vez."
            " Si lo dejas en la tele, recibe las fotos nuevas solo, y no"
            " hay que volver a desenchufarlo. No sirve como copia de seguridad."
        ), "h2").classes("gap")  # fmt: skip
        html("Con un disco o un USB preparado, la tele sigue poniendo fotos con el ordenador"
             " apagado.", "p").classes("mute").style("margin:4px 0 14px")  # fmt: skip
        if filler.running:
            going(f"{filler.disk}", filler.done, filler.total, filler.stop)
            return
        there = told()
        if saver.disk_wish == "on":
            in_television(there)
            if opened:
                change()
            return
        if filler.text:
            html(escape(filler.text), "p").props("role=status").style("margin-bottom:14px")
        if not opened:
            button("Preparar un disco", unfold, "" if filler.text else "main")
            return
        choose(there)

    def going(where: str, done: int, total: int, stop, label: str = "Parar") -> None:
        text = f"{number(done)} de {number(total)} fotos" if total else "Preparando las fotos…"
        with ui.element("div").classes("place"):
            html(f"<b>{escape(where)}</b><small role=status>{text}</small>")
            button(label, stop)
        html(f'<i style="width:{100 * done / total if total else 0:.1f}%"></i>').classes("meter")

    def in_television(now: dict | None) -> None:
        busy = now and now["busy"] and now["total"] > now["copied"]
        if busy:
            going("El disco de la tele", now["copied"], now["total"], leave, "Dejar de usarlo")
            html("Deja el ordenador encendido y las fotos en la tele. Si se corta, sigue por donde"
                 " iba.", "p").classes("mute")  # fmt: skip
            return
        text = "Pon las fotos en la tele para ver cómo va"
        if now and not now["there"]:
            text = "No hay ningún disco conectado a la tele"
        elif now and now["problem"]:
            text = "Está lleno. Las que hay sirven" if now["problem"] == "full" else (
                "La tele no puede escribir en él. Prueba con otro")  # fmt: skip
        elif now and now["total"] > now["copied"]:
            text = f"{number(now['copied'])} de {number(now['total'])} fotos. Sigue en un minuto"
        elif now and now["total"]:
            text = f"Listo: {count(now['copied'], 'foto', 'fotos')}. Las nuevas llegan solas"
        elif now:
            text = "Preparando las fotos…"
        with ui.element("div").classes("place"):
            html(f"<b>El disco de la tele</b><small role=status>{text}</small>")
            if not opened:
                button("Cambiar", edit)
            button("Dejar de usarlo", leave, "plain")

    async def edit() -> None:
        nonlocal opened, most, original, who
        opened, most, original = True, saver.disk_most, saver.disk_original
        who = set(saver.disk_people)
        await measure()

    def change() -> None:
        """Choose again how many photos and who, with the disk where it is."""
        amount()
        guests()
        button("Guardar", use, "main")

    def amount() -> None:
        with ui.element("div").classes("row").style("margin:14px 0"):
            html("Cuántas fotos" + info(
                "Lleva las que salen ahora en la tele sin invitados: esas personas y esos años. Si"
                " luego cambias el salvapantallas, el disco sigue igual hasta que lo guardes aquí"
                " otra vez. Cualquier ordenador de la casa le añade las suyas."
            ), "span")  # fmt: skip
            switch(SOME, most, set_most)
        with ui.element("div").classes("row").style("margin:14px 0"):
            html("Calidad" + info(
                "A tamaño de tele se ven igual en la pantalla y ocupan mucho menos. La original"
                " sirve si algún día quieres sacar las fotos del disco."
            ), "span")  # fmt: skip
            switch({"Tamaño de tele": False, "Original": True}, original, set_original)
        if weight:
            many, small, whole = weight
            text = f"{count(many, 'foto', 'fotos')}. A tamaño de tele, unos {_size(small)}."
            html(f"{text} Originales, unos {_size(whole)}.", "p").classes("mute")
        else:
            html("Calculando cuánto ocupan…", "p").classes("mute")

    def room(free: int) -> str:
        """Say how much room there is, and if everything fits."""
        text = f"{_size(free)} libres"
        needed = weight and weight[2 if original else 1]
        if needed and needed + disk.FREE > free:
            fit = max(0, int(weight[0] * (free - disk.FREE) / needed))
            text += f". Solo caben unas {number(fit)} fotos" if fit else ". Está lleno"
        return text

    async def measure() -> None:
        """Calculate in the background what the chosen photos take up."""
        nonlocal weight
        weight = None
        section.refresh()
        asked = most, sorted(who)
        found = await run.io_bound(disk.weigh, saver, *asked)
        if asked == (most, sorted(who)):  # it may have been changed meanwhile
            weight = found
            section.refresh()

    def choose(there: dict | None) -> None:
        html("Sirve uno que ya tenga cosas: no se tocan. Quien lo tenga puede ver esas fotos.",
             "p").classes("mute")  # fmt: skip
        amount()
        guests()
        if there and there["there"]:
            with ui.element("div").classes("place"):
                free = f"{room(there['free'])}. Las fotos llegan por la red"
                html(f"<b>El que está en la tele</b><small>{free}</small>")
                button("Prepararlo", use, "main")
        for path, name in disks:
            with ui.element("div").classes("place"):
                free = f"{room(shutil.disk_usage(path).free)}. Está en este ordenador"
                html(f"<b>{escape(name)} ({path.drive})</b><small>{free}</small>")
                button("Prepararlo", lambda path=path: begin(path), "main")
        if not disks and not (there and there["there"]):
            html("Conecta un disco o un USB a este ordenador, o a la tele con las fotos puestas.",
                 "p")  # fmt: skip
        button("Cancelar", unfold, "plain").style("margin-top:10px")

    def guests() -> None:
        """Let the user choose who can be a guest without the computer, by groups."""
        _, families = saver.list_people()
        groups = [family for family in families if not family["home"]]
        if not groups:
            return
        chosen = who
        html("Quién podrá ser invitado sin el ordenador", "p").style("margin:18px 0 8px")
        with ui.element("div").classes("row"):
            for group in groups:
                on = set(group["people"]) <= chosen
                button(f"{group['name']} ({len(group['people'])})",
                       lambda g=group, on=on: turn(g["people"], not on),
                       "main" if on else "").props(f"aria-pressed={str(on).lower()}")  # fmt: skip
        text = "Los de casa salen siempre. "
        text += (
            "El disco guarda el nombre y la cara de estas personas."
            if chosen else "Sin elegir a nadie, el disco no guarda nombres ni caras."
        )  # fmt: skip
        html(text, "p").classes("mute").style("margin:8px 0 14px")

    async def turn(people: list[int], on: bool) -> None:
        nonlocal who
        who = who | set(people) if on else who - set(people)
        await measure()

    async def unfold() -> None:
        nonlocal opened, disks
        opened = not opened
        filler.text = ""
        disks = await run.io_bound(list_disks) if opened else []
        await measure() if opened else section.refresh()

    async def set_most(value: int) -> None:
        nonlocal most
        most = value
        await measure()

    def set_original(value: bool) -> None:
        nonlocal original
        original = value
        section.refresh()

    def begin(path: Path) -> None:
        nonlocal opened
        opened = False
        saver.choose_disk_people(sorted(who))
        filler.start(path, most, original)
        section.refresh()

    def use() -> None:
        nonlocal opened
        opened = False
        saver.choose_disk_people(sorted(who))
        saver.use_disk(True, most, original)
        section.refresh()

    def leave() -> None:
        nonlocal opened

        def undo() -> None:
            saver.use_disk(True, *before)
            section.refresh()

        before = saver.disk_most, saver.disk_original
        saver.use_disk(False)
        opened = False
        section.refresh()
        tell("La tele borra solo las copias que hizo Facefinder.", "Deshacer", undo)

    async def tick() -> None:
        nonlocal seen, disks
        if opened:  # one may be connected now
            found = await run.io_bound(list_disks)
            if found != disks:
                disks = found
                section.refresh()
        now = filler.running, filler.done // 5, filler.text, saver.disk_wish, told()
        if now != seen:
            seen = now
            section.refresh()

    section()
    ui.timer(2, tick)
