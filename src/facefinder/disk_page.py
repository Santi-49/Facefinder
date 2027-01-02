"""Prepare the disk of the television from the library, wherever it is connected."""

import ctypes
import logging
import os
import sys
import threading
from html import escape
from pathlib import Path

from nicegui import run, ui

from . import db, disk, drives, remind
from .media import Media
from .pace import Pace, meter
from .saver import Saver
from .shell import (
    Library,
    ask_sure,
    button,
    count,
    html,
    info,
    number,
    tell,
)

log = logging.getLogger(__name__)

LATELY = 600  # seconds that say how long is left, as a video may take as long as many photos

REMOVABLE, FIXED = 2, 3  # what GetDriveTypeW calls them
CLOUD = ("Google Drive", "OneDrive", "Dropbox", "iCloud")  # they are not really disks
SOME = {"500": 500, "2.000": 2000, "Todas": 0}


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
        known = kernel.GetVolumeInformationW(path, name, 261, None, None, None, None, 0)
        if known and name.value not in CLOUD and not drives.is_left(Path(path)):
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
        self.pace = Pace(recent=LATELY)
        self.step, self.step_share = "", 0.0  # what it does, if it is not to copy photos
        self.text = ""  # how it ended
        self.failed = self.stopped = False  # and whether it was because of a problem, or the user
        self.ended = 0  # how many times

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def stopping(self) -> bool:
        """Whether it is leaving what it was doing."""
        return self.running and self._stop

    def start(self, path: Path, most: int, original: bool = False) -> None:
        """Copy what is missing in a disk."""
        if self.running:
            return
        self._saver.limit_disk(most, original)
        self.disk, self.done, self.total, self.text = path, 0, 0, ""
        self.pace = Pace(recent=LATELY)
        self._stop = self.failed = self.stopped = False
        self.step = ""
        self._thread = threading.Thread(target=self._fill, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop. What is copied can already be used."""
        self._stop = True

    def _tell(self, step: str, share: float) -> None:
        self.step, self.step_share = step, share

    def _going(self, one: int) -> None:
        self.done += one
        self.pace.note(self.done)
        if self._stop:
            raise KeyboardInterrupt

    def _note(self, place: str) -> None:
        con = db.connect(self._saver.database)
        remind.note(con, remind.TELEVISION, place)
        con.close()

    def _fill(self) -> None:
        try:
            plan = disk.look(self.disk, self._saver)
            self._going(0)
            self.total = len(plan.wanted)
            self.done = self.total - len(plan.missing)
            failed = disk.fill(plan, self._saver, self._media, self._going, self._tell)
            there = self.total - failed - plan.left_out
            self._note(str(plan.folder))
            self.text = f"Listo: {count(there, 'foto', 'fotos')}. Ya puedes"
            self.text += " expulsar el disco y conectarlo a la tele."
            if plan.copied and plan.own:
                self.text += f" {number(len(plan.own))} salen de tu copia de seguridad, sin"
                self.text += " repetirlas."
            if plan.left_out:
                self.text += f" No han cabido {number(plan.left_out)}: el disco está casi lleno."
        except KeyboardInterrupt:
            self.stopped = True
            self.text = "Parado. Lo copiado ya sirve, y si vuelves a empezar sigue por donde iba."
        except disk.DiskError as error:
            self.failed, self.text = True, str(error)
        except Exception:
            self.failed = True
            log.exception("The disk could not be filled")
            self.text = "No se ha podido terminar. Vuelve a empezar: sigue por donde iba."
        finally:
            self.ended += 1


def has_exfat(path: Path) -> bool:
    """Tell whether a television can read a drive: with NTFS, many of them cannot."""
    if sys.platform != "win32":
        return True
    kind = ctypes.create_unicode_buffer(261)
    root = path.anchor or str(path)
    known = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, kind, 261)
    return not known or kind.value.upper() != "NTFS"


def disk_section(lib: Library) -> None:
    """Show the disk of the television."""
    saver = lib.saver
    if not saver:
        return
    lib.filler = lib.filler or Filler(saver, lib.media)
    filler = lib.filler
    seen = None
    # It is asked in another thread: the photos of the television may be being chosen meanwhile
    wish, now = "", None

    def ask() -> tuple[str, dict | None]:
        return saver.disk_wish, saver.state()["disk"]

    @ui.refreshable
    def section() -> None:
        if wish != "on" and not filler.running and not filler.text:
            return
        with ui.element("div").classes("card stack"):
            shown()

    def shown() -> None:
        html("Disco para la tele" + info(
            "Lleva copias pequeñas de tus fotos, con los nombres. Vale un disco o un USB que ya"
            " tenga cosas: no se tocan, y las fotos que ya estén en él no se copian otra vez."
            " Si lo dejas en la tele, recibe las fotos nuevas solo, y no"
            " hay que volver a desenchufarlo. Solo, no sirve como copia de seguridad, pero puede"
            " estar en el mismo disco: la tele usa las fotos de la copia, sin repetirlas."
        ), "h2").props("id=disco-tele")  # fmt: skip
        html("Para que la tele ponga fotos con el ordenador apagado.", "p").classes("mute")
        if filler.running:
            meter(f"{filler.disk}", filler, in_bytes=False)
            return
        if wish == "on":
            in_television(now)
            return
        if filler.text:
            html(escape(filler.text), "p").props("role=status")
        button("Vale", forget)

    def forget() -> None:
        filler.text = ""
        section.refresh()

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
            html("Deja encendido el ordenador y la tele hasta que acabe.", "p").classes("mute")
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
            button("Cambiar", lambda: ui.navigate.to("/disco?para=tele&en=tele"))
            button("Dejar de usarlo", leave, "plain")

    async def leave() -> None:
        nonlocal wish
        text = (
            "La tele borra las copias que hizo Facefinder en él, y sin el ordenador no podrá"
            " poner fotos. Tus otros archivos no se tocan."
        )
        if not await ask_sure("¿Dejar de usar el disco de la tele?", text, "Dejar de usarlo", True):
            return

        def undo() -> None:
            nonlocal wish
            wish = "on"
            saver.use_disk(True, *before)
            section.refresh()

        before = saver.disk_most, saver.disk_original
        saver.use_disk(False)
        wish = "off"
        section.refresh()
        tell("La tele borra solo las copias que hizo Facefinder.", "Deshacer", undo)

    async def tick() -> None:
        nonlocal seen, wish, now
        wish, now = await run.io_bound(ask)
        news = filler.running, filler.running and filler.done, filler.text, wish, now
        if news != seen:
            seen = news
            section.refresh()

    section()
    ui.timer(0.1, tick, once=True)
    ui.timer(2, tick)
