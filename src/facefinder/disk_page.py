"""Prepare the disk of the television from the library, wherever it is connected."""

import ctypes
import json
import logging
import os
import shutil
import sys
import threading
from html import escape
from pathlib import Path

from nicegui import run, ui

from . import backup, db, disk, drives, remind
from .folders import list_folders, list_subfolders
from .media import Media
from .saver import Saver, is_search
from .shell import (
    Library,
    ask_sure,
    button,
    count,
    face_url,
    html,
    info,
    number,
    switch,
    tell,
    text_field,
)

log = logging.getLogger(__name__)

REMOVABLE, FIXED = 2, 3  # what GetDriveTypeW calls them
CLOUD = ("Google Drive", "OneDrive", "Dropbox", "iCloud")  # they are not really disks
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

    def _note(self, place: str) -> None:
        con = db.connect(self._saver.database)
        remind.note(con, remind.TELEVISION, place)
        con.close()

    def _fill(self) -> None:
        try:
            plan = disk.look(self.disk, self._saver)
            self.total = len(plan.wanted)
            self.done = self.total - len(plan.missing)
            failed = disk.fill(plan, self._saver, self._media, self._going)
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

    me = db.library(lib.con) or "first"
    unfolded = ""  # the group whose faces are seen
    inside = 0  # the folder whose folders are seen
    sources: dict[str, dict] = {}
    nothing = {"who": [], "any": True, "years": None, "place": ""}
    search = dict(nothing)

    def read_sources() -> dict[str, dict]:
        """Return the folders that go now. Those that nobody has left out, all of them."""
        kept = saver.disk_folders
        every = {me: [folder.id for folder in list_folders(lib.con)]}
        others = lib.sharing.folders() if lib.sharing else {}
        every |= {computer: [one for one, _ in some] for computer, (_, some) in others.items()}
        return kept | {one: {"in": ids, "out": []} for one, ids in every.items() if one not in kept}

    def chosen_folders() -> dict[str, dict]:
        """Return the folders to save. With all of them, none is said: so do those of later."""
        others = lib.sharing.folders() if lib.sharing else {}
        every = {computer: {one for one, _ in some} for computer, (_, some) in others.items()}
        every[me] = {folder.id for folder in list_folders(lib.con)}
        return {
            one: some for one, some in sources.items()
            if some["out"] or set(some["in"]) != every.get(one)
        }  # fmt: skip

    def read_search() -> None:
        kept = saver.disk_search
        search.update({key: kept.get(key, value) for key, value in nothing.items()})

    def told() -> dict | None:
        return saver.state()["disk"]

    @ui.refreshable
    def section() -> None:
        html("Disco para la tele" + info(
            "Lleva copias pequeñas de tus fotos, con los nombres. Vale un disco o un USB que ya"
            " tenga cosas: no se tocan, y las fotos que ya estén en él no se copian otra vez."
            " Si lo dejas en la tele, recibe las fotos nuevas solo, y no"
            " hay que volver a desenchufarlo. Solo, no sirve como copia de seguridad, pero puede"
            " estar en el mismo disco: la tele usa las fotos de la copia, sin repetirlas."
        ), "h2").classes("gap").props("id=disco-tele")  # fmt: skip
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
            button("Preparar un disco", unfold)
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
        nonlocal opened, most, original, who, sources
        opened, most, original = True, saver.disk_most, saver.disk_original
        who, sources = set(saver.disk_people), read_sources()
        read_search()
        await measure()

    def change() -> None:
        """Choose again how many photos and who, with the disk where it is."""
        amount()
        which()
        origins()
        guests()
        button("Guardar", use, "main")

    def amount() -> None:
        with ui.element("div").classes("row").style("margin:14px 0"):
            html("Cuántas fotos" + info(
                "Si no caben todas, van de todos los años. Aunque luego cambies el salvapantallas,"
                " el disco sigue igual hasta que lo guardes aquí otra vez."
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

        def now() -> tuple:
            return most, sorted(who), json.dumps(sources), json.dumps(search)

        asked = now()
        found = await run.io_bound(disk.weigh, saver, *asked[:2], *map(json.loads, asked[2:]))
        if asked == now():  # it may have been changed meanwhile
            weight = found
            section.refresh()

    def choose(there: dict | None) -> None:
        html("Sirve uno que ya tenga cosas: no se tocan. Quien lo tenga puede ver esas fotos.",
             "p").classes("mute")  # fmt: skip
        if not disks and not (there and there["there"]):
            html("Conecta ahora un disco o un USB a este ordenador, o a la tele con las fotos"
                 " puestas. Saldrá al final de esta página.", "p").style(
                "margin-top:14px")  # fmt: skip
        amount()
        which()
        origins()
        guests()
        if there and there["there"]:
            with ui.element("div").classes("place"):
                free = f"{room(there['free'])}. Las fotos llegan por la red"
                html(f"<b>El que está en la tele</b><small>{free}</small>")
                button("Prepararlo", use, "main")
        for path, name in disks:
            with ui.element("div").classes("place"):
                try:
                    free = shutil.disk_usage(path).free
                except OSError:  # it has just been unplugged, or it is damaged
                    continue
                if backup.find_copy(path):
                    free = f"{_size(free)} libres. La tele usará las fotos de tu copia de seguridad"
                else:
                    free = f"{room(free)}. Está en este ordenador"
                html(f"<b>{escape(name)} ({path.drive})</b><small>{free}</small>")
                button("Prepararlo", lambda path=path: begin(path), "main")
        button("Cancelar", unfold, "plain").style("margin-top:10px")

    def pick(what: str, chosen: set[int], change, home: bool) -> bool:
        """Let the user choose people one by one, or by groups. Return whether there is anyone."""
        everyone, families = saver.list_people()
        named = {person["id"]: person for person in everyone}
        groups = [
            (family["name"], [i for i in family["people"] if i in named])
            for family in families if home or not family["home"]
        ]  # fmt: skip
        grouped = {person for family in families for person in family["people"]}
        groups.append(("Los demás", [person for person in named if person not in grouped]))
        groups = [(name, some) for name, some in groups if some]
        with ui.element("div").classes("row"):
            for name, some in groups:
                on = len(chosen & set(some))
                kind = "main" if on == len(some) else "some" if on else ""
                fold = button(name, lambda name=name: show_group(what + name), f"fold {kind}")
                part = f"{on} de " if 0 < on < len(some) else ""
                fold.props(f'data-amount="{part}{len(some)}"')
                fold.props(f"aria-expanded={str(what + name == unfolded).lower()}")
        for name, some in groups:
            if what + name == unfolded:
                whole = set(some) <= chosen
                button("Quitar a todos" if whole else "Elegir a todos",
                       lambda some=some, on=not whole: change(some, on)
                       ).style("margin:14px 0")  # fmt: skip
                with ui.element("div").classes("strip").style("margin-bottom:14px"):
                    for person in some:
                        on = person in chosen
                        face = ui.element("button").classes("who on" if on else "who")
                        face.props(f"aria-pressed={str(on).lower()}")
                        with face.on("click", lambda _, i=person, on=on: change([i], not on)):
                            html(f'<img src="{face_url(named[person]["face"])}" alt="">'
                                 f"<b>{escape(named[person]['name'])}</b>"
                                 ).style("display:contents")  # fmt: skip
        return bool(groups)

    def which() -> None:
        """Let the user look for the photos of the disk as in Fotos: who, when and where."""
        html("Qué fotos" + info(
            "Sin elegir nada, van las que salen en la tele sin invitados. Si eliges personas, años"
            " o un lugar, van solo las que lo cumplan. Después solo se añaden las nuevas que"
            " también lo cumplan."
        ), "h2").classes("gap").style("margin-bottom:14px")  # fmt: skip
        people = set(search["who"])
        pick("search ", people, look_for, True)
        if len(people) > 1:
            with ui.element("div").classes("row").style("margin:14px 0"):
                html("Tienen que salir", "span")
                switch({"Cualquiera de ellos": True, "Todos juntos": False}, search["any"],
                       lambda value: update(any=value))  # fmt: skip
        years = [y for y, in lib.con.execute(
            "SELECT DISTINCT year FROM photos WHERE year > 0 ORDER BY year")]  # fmt: skip
        first, last = search["years"] or (0, 0)
        with ui.element("div").classes("row").style("margin:14px 0"):
            for text, chosen, change in (
                ("Desde", first, lambda y: set_years(y, last)),
                ("Hasta", last, lambda y: set_years(first, y)),
            ):
                options = f'<option value="0">{text} cualquier año</option>' + "".join(
                    f'<option value="{y}"{" selected" if y == chosen else ""}>{text} {y}</option>'
                    for y in years
                )
                html(options, "select").classes("field").style("width:auto").props(
                    f'aria-label="{text}"'
                ).on(
                    "change", lambda e, change=change: change(int(e.args)),
                    js_handler="(e) => emit(e.target.value)",
                )  # fmt: skip
            text_field(lambda text: update(place=" ".join(text.split())[:60]),
                       'placeholder="Un lugar: Cadaqués, Italia…" aria-label="Lugar"',
                       search["place"]).style("width:260px")  # fmt: skip

    async def update(**changes) -> None:
        search.update(changes)
        await measure()

    async def look_for(people: list[int], on: bool) -> None:
        now = set(search["who"])
        await update(who=sorted(now | set(people) if on else now - set(people)))

    async def set_years(first: int, last: int) -> None:
        if last and first > last:
            first, last = last, first
        await update(years=[first, last or 9999] if first or last else None)

    def guests() -> None:
        """Let the user choose who can be a guest without the computer."""
        html("Quién podrá ser invitado sin el ordenador", "h2").classes("gap").style(
            "margin-bottom:14px"
        )
        chosen = who
        if not pick("guests ", chosen, turn, False):
            return
        text = "Sin invitados salen todas las del disco. " if is_search(search) else (
            "Los de casa salen siempre. ")  # fmt: skip
        text += (
            "El disco guarda el nombre y la cara de estas personas."
            if chosen else "Sin elegir a nadie, el disco no guarda nombres ni caras."
        )  # fmt: skip
        html(text, "p").classes("mute").style("margin:8px 0 14px")

    def show_group(name: str) -> None:
        nonlocal unfolded
        unfolded = "" if name == unfolded else name
        section.refresh()

    def tick_box(text: str, on: bool, change) -> None:
        box = ui.element("button").classes("tick").on("click", change)
        box.props(f'role=checkbox aria-checked={str(on).lower()} aria-label="{escape(text)}"')

    def origins() -> None:
        """Let the user choose the folders, also those that the other computers share."""
        html("De qué carpetas" + info(
            "Las de otros ordenadores de casa las lleva cada uno al disco, por la red, cuando está"
            " encendido y el disco está en la tele. Las nuevas de estas carpetas llegan solas."
        ), "h2").classes("gap").style("margin-bottom:14px")  # fmt: skip
        for folder in list_folders(lib.con):
            on = folder.id in sources[me]["in"]
            with ui.element("div").classes("place"):
                html(
                    f"<b>{escape(str(folder.path))}</b>"
                    f"<small>{count(folder.photos, 'foto o vídeo', 'fotos y vídeos')}</small>"
                )
                if on:
                    here = folder.id == inside
                    button("Cerrar" if here else "Elegir qué se usa",
                           lambda i=folder.id: show_inside(i))  # fmt: skip
                tick_box(str(folder.path), on, lambda _, i=folder.id: change_folder(me, i))
            if on and folder.id == inside:
                with ui.element("div").classes("branches"):
                    for one in list_subfolders(lib.con, folder.id):
                        key, name = f"{folder.id}/{one.path}", one.path
                        used = key not in sources[me]["out"]
                        with ui.element("div").classes("branch" if used else "branch out"):
                            detail = count(one.photos, "foto o vídeo", "fotos y vídeos")
                            html(f"<b>{escape(name)}</b><small>{detail}</small>")
                            tick_box(name, used, lambda _, key=key: change_inside(key))
        for computer, (name, some) in (lib.sharing.folders() if lib.sharing else {}).items():
            for one, called in some:
                with ui.element("div").classes("place"):
                    html(f"<b>{escape(called)}</b><small>En {escape(name)}</small>")
                    tick_box(called, one in sources.get(computer, {"in": [one]})["in"],
                             lambda _, c=computer, i=one: change_folder(c, i))  # fmt: skip

    def show_inside(folder: int) -> None:
        nonlocal inside
        inside = 0 if folder == inside else folder
        section.refresh()

    async def change_folder(computer: str, folder: int) -> None:
        if computer not in sources:  # it has just been turned on
            every = [one for one, _ in lib.sharing.folders()[computer][1]]
            sources[computer] = {"in": every, "out": []}
        some = set(sources[computer]["in"]) ^ {folder}
        sources[computer] = sources[computer] | {"in": sorted(some)}
        await measure()

    async def change_inside(key: str) -> None:
        sources[me] = sources[me] | {"out": sorted(set(sources[me]["out"]) ^ {key})}
        await measure()

    async def turn(people: list[int], on: bool) -> None:
        nonlocal who
        who = who | set(people) if on else who - set(people)
        await measure()

    async def unfold() -> None:
        nonlocal opened, disks, sources
        opened, sources = not opened, read_sources()
        read_search()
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
        saver.choose_disk_folders(chosen_folders())
        saver.choose_disk_search(search)
        filler.start(path, most, original)
        section.refresh()

    def use() -> None:
        nonlocal opened
        opened = False
        saver.choose_disk_people(sorted(who))
        saver.choose_disk_folders(chosen_folders())
        saver.choose_disk_search(search)
        saver.use_disk(True, most, original)
        section.refresh()

    async def leave() -> None:
        nonlocal opened
        text = (
            "La tele borra las copias que hizo Facefinder en él, y sin el ordenador no podrá"
            " poner fotos. Tus otros archivos no se tocan."
        )
        if not await ask_sure("¿Dejar de usar el disco de la tele?", text, "Dejar de usarlo"):
            return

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
    if lib.for_television:  # it comes from the page of the backup
        lib.for_television = False
        ui.timer(0.1, unfold, once=True)
        ui.run_javascript("setTimeout(() => document.getElementById('disco-tele')"
                          "?.scrollIntoView({ behavior: 'smooth' }), 600)")  # fmt: skip
    ui.timer(2, tick)
