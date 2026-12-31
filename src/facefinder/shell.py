"""What all the pages share: the header, buttons, messages and choosing a person."""

import json
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
from html import escape
from pathlib import Path

from nicegui import app, run, ui

from . import config, db, faraway, people, remind, televisions
from .engine import Engine
from .externals import External
from .families import Family, list_families, split
from .fetch import Fetcher
from .folders import Folder, list_folders
from .labels import Labels
from .live import Live
from .media import Media
from .nearby import Doors, Nearby
from .places import fold
from .processing import Processor
from .reach import DISK, Reach
from .remind import Reminder
from .saver import Saver
from .search import TextSearch
from .share import Sharing
from .trips import Trips
from .update import Updater, restart
from .video import write_time

STATIC = Path(__file__).parent / "static"
FOLDER_DIALOG = 20  # the value of webview.FileDialog.FOLDER, which only Windows has installed
PEOPLE_EVERY = 20  # seconds between two looks at what was changed from elsewhere
FAMILIES_EVERY = 300  # seconds between two looks at who appears with whom
WAIT = 60  # seconds with photos to process before offering it
PATIENCE = 300  # the same, while another computer may already have them
RECOGNISE_AFTER = 20  # seconds without corrections before learning from them
WRITTEN = "() => emit(document.querySelector('.ask input').value)"  # in a dialog


@dataclass
class Library:
    """The collection as the interface sees it."""

    con: sqlite3.Connection
    media: Media
    work: Processor
    models: Path
    database: Path
    corrected: float | None = field(default=None)
    before: dict[int, int] = field(default_factory=dict)  # photos of each, before learning
    absent: list[Path] = field(default_factory=list)  # folders that cannot be reached now
    externals: list[External] = field(default_factory=list)  # the disks that come and go
    disks: object = None  # those of the house: see disks.py
    reach: Reach = field(default_factory=Reach)  # where the photos that are not here are
    connect_television: Callable | None = None  # by its address: see app.py
    updater: Updater | None = field(default=None)  # only in the installed program
    doors: Doors | None = field(default=None)  # who asks to see the photos of this computer
    nearby: Nearby | None = field(default=None)  # the other computers with Facefinder
    sharing: Sharing | None = field(default=None)  # with the computers paired with this one
    answer_others: Callable[[], None] = lambda: None  # noqa: RUF009
    fetcher: Fetcher | None = field(default=None)  # downloads the models
    saver: Saver | None = field(default=None)
    # Closes the program, whether it has a window or not
    leave: Callable[[], None] = field(default=lambda: app.shutdown())
    has_window: Callable[[], bool] = field(default=lambda: True)
    open_window: Callable[..., bool] = field(default=lambda *_: False)  # if there was none
    reminder: Reminder | None = None  # that a disk has to be brought up to date
    new_television: dict | None = None  # that is in this wifi and could show the photos
    far: list[faraway.Far] = field(default_factory=list)  # what is not connected now
    near: list[str] = field(default_factory=list)  # and the computers that are
    damaged: bool = False  # whether the database cannot be read whole
    put_off: int = 0  # how many photos were left for later, not to ask again for them
    idle_since: float | None = None  # since when there are photos that nobody processes
    own_bar: bool = False  # whether the page has to do what the bar of the window did
    filler: object = None  # copies the photos to a disk for the television: see disk_page
    copier: object = None  # makes the backup: see backup_page
    paused: str = ""  # why a backup that was left halfway does not go on yet: see resume.py
    exporting: int = 0  # how many times photos are being copied to a folder
    to_copy: tuple[str, list[int]] | None = None  # the only photos that the user wants in it
    live: Live | None = None  # sends photos there
    has_television: Callable[[], bool] = lambda: True  # noqa: RUF009
    trips: Trips = field(default_factory=Trips)
    labels: Labels = field(default_factory=Labels)
    opened: dict[str, str] = field(default_factory=dict)  # the group left open in each page
    _people: list[db.Person] = field(default_factory=list)
    _seen: tuple[int, int] | None = None
    _others: int = 0  # how many times the rest of the program had changed the database
    _read_at: float = 0
    _split: list[tuple[Family | None, list[int]]] = field(default_factory=list)
    _split_of: tuple[list[int], list[Family]] = ([], [])
    _split_at: float = 0
    joined: tuple[str, people.Change] | None = None  # to say it in the page that opens now

    def people(self) -> list[db.Person]:
        """Return everyone, counting their photos again only if something has changed."""
        now = self.work.recognitions, self.con.total_changes
        late = time.monotonic() - self._read_at > PEOPLE_EVERY
        if now != self._seen or late:
            # The other computers and the television write something all the time
            others = self.con.execute("PRAGMA data_version").fetchone()[0]
            if (*now, others) != (*(self._seen or ()), self._others):
                self._people = db.list_people(self.con)
            self._seen, self._others, self._read_at = now, others, time.monotonic()
        return self._people

    def families(self) -> list[tuple[Family | None, list[db.Person]]]:
        """Return everyone with a name, in their families. Who is with whom changes slowly."""
        named = {p.id: p for p in self.people() if people.is_named(p.name) and not p.hidden}
        key = list(named), list_families(self.con)
        if (
            key[1:] != self._split_of[1:]
            or set(key[0]) != set(self._split_of[0])
            or (time.monotonic() - self._split_at > FAMILIES_EVERY)
        ):
            self._split, self._split_of = split(self.con, named), key
            self._split_at = time.monotonic()
        return [(family, [named[i] for i in some]) for family, some in self._split]

    @cached_property
    def text(self) -> TextSearch:
        """The search with words."""
        return TextSearch(self.models)

    def sending(self) -> str:
        """Say what goes now from this computer to another one or to the television, if any."""
        others = self.sharing.sending() if self.sharing else []
        if others:
            pairs = self.sharing.pairs()
            return f"Enviando a {pairs[others[0]]['name']}" if others[0] in pairs else ""
        return self.saver.filling if self.saver else ""

    @cached_property
    def engine(self) -> Engine:
        """The models, for the photos the user brings."""
        return Engine(self.models)

    def is_lost(self) -> bool:
        """Whether some folder is not where it was, and not because its disk is unplugged."""
        away = sum(len(disk.folders) for disk in self.externals if not disk.here)
        return len(self.absent) > away

    def is_on(self, place: str) -> bool:
        """Tell whether a place with photos is connected now: see reach.py."""
        if place.startswith(DISK):
            if self.disks and self.disks.is_on(place):
                return True
            return any(disk.here for disk in self.externals if disk.place == place)
        return bool(self.sharing) and self.sharing.is_on(place)

    def name_of(self, place: str) -> str:
        """Return how a place is called."""
        if place.startswith(DISK):
            names = [disk.name for disk in self.externals if disk.place == place]
            return names[0] if names else "un disco"
        pair = self.sharing.pairs().get(place) if self.sharing else None
        return pair["name"] if pair else "otro ordenador"

    def is_copying(self) -> bool:
        """Tell whether a disk is being filled now."""
        return any(one and one.running for one in (self.filler, self.copier))

    def doing(self) -> str:
        """Say what must not be cut now, to put after 'cuando acabe', or nothing."""
        if self.copier and self.copier.running:
            what = {"Revisando": "de revisar la copia", "Arreglando": "de arreglar la copia"}
            return what.get(self.copier.doing, "la copia")
        if self.filler and self.filler.running:
            return "el disco de la tele"
        if self.exporting:
            return "de copiar tus fotos"
        if self.media.converting:
            return "de preparar un vídeo"
        if self.work.running:
            return "de procesar tus fotos"
        if self.sending():
            return "de enviar fotos"
        return ""

    def may_be_cut(self) -> bool:
        """Tell whether what it is doing goes on by itself where it was, with the new version."""
        return self.doing() == "de procesar tus fotos"

    def should_stay_awake(self) -> bool:
        """Tell whether the computer must not go to sleep by itself, as it is copying."""
        return self.is_copying() or bool(self.exporting)

    def is_starting(self) -> bool:
        """Tell whether there are still photos to look at, so that what is missing may come."""
        return bool(self.work.counts[db.PENDING]) and not self.absent

    def asks_to_process(self) -> bool:
        """Tell whether there are photos that nobody has begun to process for a while."""
        pending = self.work.counts[db.PENDING]
        if not pending or self.work.running or self.absent:
            self.idle_since = None
            return False
        self.idle_since = self.idle_since or time.monotonic()
        waited = time.monotonic() - self.idle_since > WAIT
        updating = self.updater and self.updater.ready and not self.updater.hidden
        asked = self.doors and self.doors.waiting()  # they are in the same corner
        if self.sharing and not self.sharing.has_looked(pending):  # another one may have them
            waited = waited and time.monotonic() - self.idle_since > PATIENCE
        return waited and pending > self.put_off and not updating and not asked

    def was_corrected(self) -> None:
        """Take note of a correction, to recognise the faces again later on."""
        db.choose_covers(self.con)
        self.corrected = time.monotonic()

    def learn(self) -> None:
        """Recognise again once the user has stopped correcting for a while."""
        if self.corrected and time.monotonic() - self.corrected > RECOGNISE_AFTER:
            self.corrected = None
            self.before = {p.id: p.photos for p in self.people() if people.is_named(p.name)}
            self.work.recognise()

    def news(self) -> str:
        """Tell who has been found in more photos after the last corrections, once."""
        before, self.before = self.before, {}
        more = [
            (p.photos - before[p.id], p.name)
            for p in self.people()
            if p.photos > before.get(p.id, p.photos)
        ]
        said = [f"{name}, {count(n, 'foto', 'fotos')} más" for n, name in sorted(more)[::-1][:2]]
        return f"He encontrado a {' y a '.join(said)}." if said else ""


def number(value: int) -> str:
    """Write a number the Spanish way."""
    return f"{value:,}".replace(",", ".")


def count(value: int, one: str, many: str) -> str:
    """Write a quantity with its noun."""
    return f"{number(value)} {one if value == 1 else many}"


def percent(done: int, total: int) -> str:
    """Write a percentage that never says 100 before the end."""
    return f"{min(int(done / total * 100), 99) if done < total else 100} %"


def duration(seconds: float) -> str:
    """Write a rough duration."""
    minutes = round(seconds / 60)
    if minutes < 1:
        return "menos de un minuto"
    if minutes < 60:
        return count(minutes, "minuto", "minutos")
    hours, minutes = divmod(round(minutes / 10) * 10, 60)
    return f"{hours} h" + (f" {minutes} min" if minutes else "")


def face_url(face: int | None) -> str:
    return f"/media/face/{face or 0}"


KINDS = {"process": "Procesar", "sync": "Sincronizar", "copy": "Copiar"}  # each has its colour


@dataclass(frozen=True)
class Task:
    """Something that goes on by itself, for the corner where it is always seen."""

    kind: str  # one of those above
    text: str
    share: float | None = None  # from 0 to 1, or nothing if it is not known
    detail: str = ""  # the same in some lines: what, how far, and how long is left


def _explain(what: str, share: float, progress: str = "", left: float | None = None) -> str:
    """Say what it does, how far it is, and more or less how long is left: a line for each."""
    lines = [what, f"{min(99, int(100 * share))} %" + (f": {progress}" if progress else "")]
    if left:
        lines.append(f"Falta{'n' if left > 90 else ''} {duration(left)}, más o menos")
    return "\n".join(lines)


def list_tasks(lib: Library) -> list[Task]:
    """Return all that goes on now."""
    tasks = []
    if task := _describe_work(lib.work, lib.sharing):
        tasks.append(task)
    if sent := lib.sending():
        tasks.append(Task("sync", sent))
    tasks += [_describe_copy(one) for one in (lib.copier, lib.filler) if one and one.running]
    if lib.exporting:
        tasks.append(Task("copy", "Copiando fotos", None, "Copiando fotos a una carpeta"))
    return tasks


def _describe_copy(one) -> Task:
    """Say how a disk goes, that of the backup or that of the television."""
    from .pace import write_size  # it needs this module

    is_backup = hasattr(one, "doing")
    names = {"Revisando": "Revisando la copia", "Arreglando": "Arreglando la copia"}
    name = names.get(one.doing, "Copia") if is_backup else "Disco de la tele"
    what = names.get(one.doing, "Guardando la copia de seguridad") if is_backup else (
        "Preparando el disco de la tele"
    )  # fmt: skip
    if step := getattr(one, "step", ""):
        ends = one.done and one.done >= one.total
        text = f"{name}, {'acabando' if ends else 'preparando'}"
        share = one.step_share or None
        return Task("copy", text, share, _explain(step, share) if share else step)
    if not one.done or not one.total:
        return Task("copy", f"{name}, preparando", None, f"{what}\nPreparándolo")
    share = min(1, one.done / one.total)
    progress = f"{number(one.done)} de {number(one.total)} fotos"
    if is_backup:
        progress = f"{write_size(one.done)} de {write_size(one.total)}"
    left = one.pace.left(one.done, one.total)
    text = f"{name}, {percent(one.done, one.total)}"
    return Task("copy", text, share, _explain(what, share, progress, left))


def _describe_work(work: Processor, sharing: object = None) -> Task | None:
    """Say what the program does with the photos, if it does anything."""
    if not work.running:
        return None
    done, total = work.counts[db.DONE], work.counts[db.DONE] + work.counts[db.PENDING]
    if work.state == "sharing":
        ready, files = work.synchronised  # not what goes of this round, as there are several
        going = sharing and sharing.going
        what = f"Sincronizando con {going.name}" if going else "Sincronizando"
        share = ready / files if files else None
        progress = f"{number(ready)} de {number(files)} fotos"
        text = f"Sincronizando, faltan {number(files - ready)}"
        return Task("sync", text, share, _explain(what, share, progress) if files else what)
    if work.state == "recalling":
        share = work.recalled.share
        what = "Identificando con lo que ya sabían los otros ordenadores"
        return Task("sync", f"Identificando, {100 * share:.0f} %", share, _explain(what, share))
    if work.state in ("starting", "indexing"):
        share = done / total if total else 0
        left = work.seconds_left if work.state == "indexing" else None
        progress = f"{number(done)} de {number(total)} fotos y vídeos"
        detail = _explain("Procesando tus fotos", share, progress, left)
        return Task("process", f"Procesando, {percent(done, total)}", share, detail)
    if work.state == "recognising":
        share = work.recognised
        detail = _explain("Viendo quién sale en cada foto", share)
        return Task("process", f"Reconociendo caras, {100 * share:.0f} %", share, detail)
    if not total:
        return Task("process", "Buscando fotos")
    return None  # it only looks for new ones, which takes a moment


def write_status(tasks: list[Task], idle: Task) -> str:
    """Return the markup of the corner: a ring for each kind, with words if there is only one."""
    kinds = {kind: [task for task in tasks if task.kind == kind] for kind in KINDS}
    kinds = {kind: some for kind, some in kinds.items() if some} or {idle.kind: [idle]}
    rings = []
    for kind, some in kinds.items():
        tip = escape("\n\n".join(task.detail or task.text for task in some), quote=True)
        share, text = some[0].share, some[0].text
        ring = '<span class="ring busy"></span>'
        if share is not None:
            ring = f'<span class="ring" style="--done:{100 * share:.1f}"></span>'
        rings.append(
            f'<a href="/procesar#{kind}" class="status {kind}" data-tip="{tip}"'
            f' aria-label="{tip}">{ring}'
            + (f"<span>{escape(text)}</span>" if len(kinds) == 1 else "") + "</a>"
        )  # fmt: skip
    return "".join(rings)


def label(name: str | None) -> str:
    """Return the name to show for a person or a group."""
    return name if name and people.is_named(name) else "Sin nombre"


def info(text: str) -> str:
    """Return the markup of a mark that explains something when it is pointed at or touched."""
    text = escape(text, quote=True)
    return (
        f'<button type="button" class="info" data-tip="{text}" aria-label="Qué es esto: {text}">'
        '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8"/>'
        '<path d="M10 9.2v4.6M10 6.2v.1"/></svg></button>'
    )


def icon(name: str) -> str:
    """Return the markup of an icon of icons.svg."""
    source = f"/static/icons.svg?{(STATIC / 'icons.svg').stat().st_mtime_ns}#{name}"
    return f'<svg class="icon" aria-hidden="true"><use href="{source}"></use></svg>'


def quoted(text: str) -> str:
    """Write a text between quotes, for props(): a path of Windows has bars that would break it."""
    return json.dumps(" ".join(text.split()), ensure_ascii=False)


def button(text: str, on_click: Callable, kind: str = "", image: str = "") -> ui.element:
    """Create a button. When its icon is one that everybody knows, 'only' leaves out the text."""
    with ui.element("button").classes(f"btn {kind}").on("click", on_click) as element:
        words = "" if "only" in kind.split() else escape(text)
        html((icon(image) if image else "") + words, "span").classes("label")
    if "only" in kind.split():
        element.props(f"title={quoted(text)} aria-label={quoted(text)}")
    return element


@contextmanager
def menu(text: str) -> Iterator[None]:
    """Create a round button that keeps what is not used so often. Fill it with plain buttons."""
    with (
        button(text, lambda: None, "only", "more"),
        ui.menu().props("auto-close anchor='bottom right' self='top right'").classes("more-menu"),
    ):
        yield


def switch(options: dict[str, object], current: object, on_choose: Callable) -> None:
    """Let the user choose one of a few options."""
    with ui.element("div").classes("switch"):
        for text, value in options.items():
            option = ui.element("button").props(f"aria-pressed={str(value == current).lower()}")
            option.on("click", lambda _, value=value: on_choose(value))
            with option:
                html(escape(text), "span")


def end_row(dialog: ui.dialog, text: str, on_click: Callable, read: str = "") -> None:
    """End a dialog that asks for something: with what was written, read by a script, or not."""
    with ui.element("div").classes("row").style("margin-top:18px"):
        if read:
            done = button(text, lambda: None, "main")
            done.on("click", lambda e: on_click(e.args), js_handler=read)
        else:
            button(text, on_click, "main")
        button("Cancelar", dialog.close, "plain")


def text_field(on_change: Callable, props: str, value: str = "") -> ui.element:
    """Create a text field that reports its text once the user leaves it or presses Enter."""

    def change(event):
        field.props["value"] = event.args  # or it would go back to what it had
        field.update()
        return on_change(event.args)  # it may have to be awaited

    field = ui.element("input").classes("field").props(props)
    if value:
        field.props["value"] = value
    return field.on("change", change, js_handler="(event) => emit(event.target.value)")


def html(content: str, tag: str = "div") -> ui.html:
    """Show markup built here. Any name or path in it must be escaped."""
    return ui.html(content, sanitize=False, tag=tag)


WALL = 120  # photos drawn at once: it fills whole rows with 2, 3, 4, 5, 6, 8 or 10 in each


def _list_parts(items: Iterable[tuple[object, list[str]]]) -> str:
    """Return a part for each name, with its cells below."""
    return "".join(
        f'<section id="y{name}" style="--count:{len(cells)}"><h2>{name or "Sin fecha"}</h2>'
        f'<div class="grid" data-cells="{escape(" ".join(cells))}"></div></section>'
        for name, cells in items
    )


def _build_wall(items: Iterable[tuple[object, list[str]]]) -> str:
    """Return one wall without holes. The name of each part goes at the foot of its first photo."""
    cells: list[str] = []
    for name, some in items:
        mark = f"~{name}".replace(" ", "\u00a0") if name else ""
        cells += [f"{some[0]}{mark}", *some[1:]] if some else []
    return "".join(
        f'<div class="grid" style="--count:{len(some)}" data-cells="{escape(" ".join(some))}">'
        "</div>"
        for some in (cells[i : i + WALL] for i in range(0, len(cells), WALL))
    )


def tiles(
    items: Iterable[tuple[object, list[str]]],
    kind: str,
    handler: Callable,
    always: bool,
    keys: dict[str, Callable[[list[int]], object]] | None = None,
) -> None:
    """Show photos in a wall, or faces in one part per year. app.js draws those near the view.

    The keys do something with the photos chosen or, if there are none, the one pointed at.
    """
    content = _build_wall(items) if kind.startswith("photos") else _list_parts(items)
    select = "always" if always else "check"
    shown = html(content).classes(f"tiles {kind}").props(f"data-select={select}")
    shown.on("click", handler, js_handler="(event) => tileClick(event, emit)")
    for key, action in (keys or {}).items():
        shown.on(f"key-{key}", lambda e, action=action: action(e.args),
                 js_handler="(event) => emit(event.detail)")  # fmt: skip


def photo_tile(lib: Library, photo: db.Photo, copies: int = 1, off: bool = False) -> str:
    """Return what app.js needs to make a tile: all the photos are too many to send them whole.

    '12x3' are three photos almost equal, and '14v2:05' is a video. '-12' is not for the television,
    and 'c2_12' is not here but in the set 2 of places: see reach.py.
    """
    pile = f"x{copies}" if copies > 1 and not photo.is_away else ""
    where = lib.reach.number_of(photo)
    mark = ("-" if off else "") + (f"c{where}_" if where is not None else "")
    return f"{mark}{photo.id}{pile}" + (f"v{write_time(photo.duration)}" if photo.duration else "")


def tile(item: int, source: str, title: str, extra: str = "", copies: int = 1) -> str:
    """Return the markup of one tile."""
    if copies > 1:
        extra += f'<span class="copies" title="{copies} casi iguales">{copies}</span>'
    kind = "tile pile" if copies > 1 else "tile"
    return (
        f'<button class="{kind}" data-id="{item}" title="{escape(title)}">'
        f'<img src="{source}" loading="lazy" alt="{escape(title)}">'
        f'{extra}<span class="check" data-check></span></button>'
    )


def tell(text: str, action: str = "", on_action: Callable | None = None) -> ui.element:
    """Show a short message, with something to do about it if useful."""
    hush()
    client = ui.context.client
    with client.content, ui.element("div").classes("bar note").props("role=status") as note:
        html(escape(text), "span")
        if on_action:

            def act() -> None:
                note.delete()
                with client:
                    on_action()

            button(action, act)
        button("Cerrar", note.delete, "plain")
        ui.timer(12, lambda: None if note.is_deleted else note.delete(), once=True)
    client.facefinder_note = note
    return note


def hush() -> None:
    """Take away the message that there is, once it is not true any more."""
    note = getattr(ui.context.client, "facefinder_note", None)
    if note and not note.is_deleted:
        note.delete()


def tell_change(lib: Library, text: str, change: people.Change) -> None:
    """Confirm a correction and offer to undo it."""
    lib.was_corrected()

    def undo() -> None:
        people.undo(lib.con, change)
        lib.was_corrected()
        ui.navigate.reload()

    tell(text, "Deshacer", undo)


# What the bar of Windows had, with the same names
WINDOW = "".join(
    f'<button data-window="{action}" title="{name}" aria-label="{name}">'
    f'<svg viewBox="0 0 12 12" aria-hidden="true"><path d="{line}"/></svg></button>'
    for action, name, line in (
        ("minimize", "Minimizar", "M1.5 6h9"),
        ("maximize", "Agrandar", "M1.8 1.8h8.4v8.4H1.8z"),
        ("close", "Cerrar", "M2 2l8 8M10 2l-8 8"),
    )
)
GEAR = (  # eight teeth around a wheel, as the lines with dots are the filters
    '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"'
    ' stroke-width="1.8" stroke-linecap="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="6.4"/><circle cx="12" cy="12" r="2.4"/>'
    '<path stroke-width="3" d="M12 3.4v1.4M12 19.2v1.4M3.4 12h1.4M19.2'
    ' 12h1.4M5.9 5.9l1 1M17.1 17.1l1 1M5.9 18.1l1-1M17.1 6.9l1-1"/></svg>'
)
BACK = (
    '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"'
    ' stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M15 5l-7 7 7 7"/></svg>Volver'
)


TABS = (
    ("Fotos", "/"),
    ("Personas", "/personas"),
    ("Viajes", "/viajes"),
    ("Mapa", "/mapa"),
    ("Salvapantallas", "/salvapantallas"),
    ("Dispositivos", "/dispositivos"),
)


LIVE_IN = ("Fotos", "Personas", "Viajes", "Mapa")  # where photos are opened


def live_button(lib: Library, on_begin: Callable | None = None, kind: str = "") -> None:
    """Offer to show on the television what is opened here, and say it while it is so."""
    live = lib.live
    if not live:
        return

    async def turn() -> None:
        if live.on:
            await run.io_bound(live.stop)
            tell("Ya no estás en directo. La tele sigue con lo suyo.")
        elif not lib.has_television():
            tell("Falta preparar la tele, solo la primera vez.", "Prepararla",
                 lambda: ui.navigate.to("/salvapantallas"))  # fmt: skip
        else:
            live.on = True
            if on_begin:
                await on_begin()
            else:
                tell("Estás en directo: la foto que abras sale en la tele.")
        shown.refresh()

    @ui.refreshable
    def shown() -> None:
        nonlocal seen
        seen = live.on
        text = "Salir del directo" if live.on else "En directo"
        what = "La foto que abras sale en la tele al momento"
        button(text, turn, "live on" if live.on else "live", "tv").props(
            f'title="{text if live.on else what}" aria-pressed={str(live.on).lower()}'
        )

    seen = live.on
    with ui.element("div").classes(f"live-place {kind}"):
        shown()
    ui.timer(1, lambda: shown.refresh() if seen != live.on else None)


def damaged_card(lib: Library) -> None:
    """Offer the last good copy of the names and the faces."""

    def recover() -> None:
        (config.DATA_DIR / config.RECOVER).touch()
        restart(lib.leave)

    with ui.element("aside").classes("update").props("role=alert"):
        html("<b>Se han dañado los datos de Facefinder</b>")
        html("Tus fotos están bien. Hay una copia de los nombres y las caras de otro día.", "p")
        with ui.element("div").classes("row"):
            button("Recuperar la copia", recover, "main")


def page(lib: Library, here: str) -> ui.element:
    """Create the foot, with the way to the other pages, and return the container for this one."""
    style, script = (  # with the date, so that the window never keeps an old version
        f"/static/{name}?{(STATIC / name).stat().st_mtime_ns}" for name in ("style.css", "app.js")
    )
    ui.add_head_html(f'<link rel="stylesheet" href="{style}"><script src="{script}"></script>')
    ui.colors(primary="#17191b")
    if lib.own_bar:
        with ui.element("div").classes("title-bar"):
            html("<b>Facefinder</b>").classes("name")
            html(WINDOW).classes("window")
    with ui.element("header").classes("top"):
        html(f'<button class="back" title="Volver" aria-label="Volver">{BACK}</button>')
        new = not list_folders(lib.con)
        if new:  # everything would be empty: only the way to begin
            if not lib.own_bar:
                html("<b>Facefinder</b>")
        else:
            html("".join(
                f'<a href="{target}"{" class=here aria-current=page" if name == here else ""}>'
                f"{name}</a>"
                for name, target in TABS
            ), "nav")  # fmt: skip
        far = html("").classes("far-away")
        status = html("").classes("status")
        if not new and here in LIVE_IN:
            live_button(lib)
        mark = " here" if here == "Ajustes" else ""
        html(f'<a href="/ajustes" class="gear{mark}" title="Ajustes" aria-label="Ajustes">'
             f"{GEAR}</a>")  # fmt: skip
    if lib.sharing and lib.sharing.pairs():  # some pictures come from there: see app.js
        ui.run_javascript("document.documentElement.dataset.house = 1")
    ui.run_javascript(  # in a narrow window not all of them fit
        "const here = document.querySelector('nav .here');"
        "if (here) here.parentElement.scrollLeft ="
        " here.offsetLeft - here.parentElement.offsetLeft - 60"
    )
    runs = lib.work.finished_runs
    recognised = lib.work.recognitions
    update_seen: tuple = ()
    asking, offered, reminded = "", lib.asks_to_process(), lib.reminder
    television, shown = lib.new_television, ""
    closed: list[int] | None = None  # the places of photos that are not connected
    far_seen: tuple[list[faraway.Far], list[str]] = [], []

    def refresh() -> None:
        nonlocal runs, recognised, update_seen, asking, offered, reminded, far_seen, television
        nonlocal shown, closed
        if closed != (closed := lib.reach.list_closed(lib.is_on)):
            ui.run_javascript(f"window.closePlaces?.({closed})")
        if far_seen != (lib.far, lib.near):
            far_seen = lib.far, lib.near
            said, why = faraway.say(*far_seen)
            image = icon("disk" if all(one.is_disk for one in lib.far) else "computer-off")
            tip = escape(f"{said}\n{why}", quote=True)
            far.set_content(
                f'<button type="button" class="info" data-tip="{tip}"'
                f' aria-label="{escape(f"{said}. {why}", quote=True)}">{image}</button>'
                if said
                else ""
            )
        work = lib.work
        if work.recognitions != recognised and not (work.running and work.state == "recognising"):
            recognised = work.recognitions
            if text := lib.before and lib.news():
                tell(text)
        done, pending = work.counts[db.DONE], work.counts[db.PENDING]
        total = done + pending
        idle = Task("process", "Todo al día", 1)
        if lib.paused:
            idle = Task("copy", "Copia a medias", 0, f"Copia a medias. {lib.paused}")
        elif pending:
            idle = Task("process", f"{number(pending)} sin procesar", done / total)
        elif not total and new:
            return
        elif not total:
            idle = Task("process", "Sin fotos", 0)
        now = write_status(list_tasks(lib), idle)
        if lib.is_lost():
            now = (
                '<a href="/dispositivos" class="status problem" title="No se encuentran tus fotos">'
                '<span class="ring"></span><span>No se encuentran tus fotos</span></a>'
            )
        if now != shown:  # the ring that turns would begin again
            shown = now
            status.set_content(now)
        if work.finished_runs != runs:
            runs = work.finished_runs
            if here != "Actividad":
                tell("Hay caras nuevas reconocidas.", "Actualizar", ui.navigate.reload)
        if offered != lib.asks_to_process():
            offered = lib.asks_to_process()
            pending_card.refresh()
            reminder_card.refresh()
            television_card.refresh()
        if television != lib.new_television:
            television = lib.new_television
            television_card.refresh()
        if reminded != lib.reminder:
            reminded = lib.reminder
            reminder_card.refresh()
            television_card.refresh()
        waiting = lib.doors and lib.doors.waiting()
        if asking != (waiting[0] if waiting else ""):
            asking = waiting[0] if waiting else ""
            door_card.refresh()
        if lib.updater:
            waits = lib.updater.ready and lib.updater.at_end and lib.doing()
            now = lib.updater.coming, lib.updater.ready, lib.updater.hidden, waits
            if now != update_seen:
                update_seen = now
                update_card.refresh()

    @ui.refreshable
    def door_card() -> None:
        """Ask whether another computer can show the photos of this one."""
        waiting = lib.doors and lib.doors.waiting()
        if not waiting:
            return
        ticket, other = waiting

        def answer(allowed: bool) -> None:
            lib.doors.answer(ticket, allowed)
            door_card.refresh()

        async def choose() -> None:
            if await ask_shared(lib):
                answer(True)

        with ui.element("aside").classes("update").props("role=status"):
            if other.computer:
                html(f"<b>{escape(other.name)} quiere compartirlo todo con este</b>")
                html(f"Comprueba que allí sale el número {escape(other.code)}. Elige qué"
                     " carpetas puede ver.", "p")  # fmt: skip
                with ui.element("div").classes("row"):
                    button("Elegir carpetas", choose, "main")
                    button("No", lambda: answer(False), "plain")
                return
            html(f"<b>{escape(other.name)} quiere ver las fotos de la tele</b>")
            html("Verá en su pantalla lo mismo que la tele, ahora y otros días.", "p")
            with ui.element("div").classes("row"):
                button("Dejar", lambda: answer(True), "main")
                button("No", lambda: answer(False), "plain")

    @ui.refreshable
    def update_card() -> None:
        """Show how a new version arrives, in a corner, and offer it at the end."""
        updater = lib.updater
        if not updater or updater.hidden or not (updater.coming or updater.ready):
            return

        def hide() -> None:
            updater.hidden = True
            update_card.refresh()

        def ask() -> None:
            updater.ask(lib.leave)
            update_card.refresh()

        def at_end(wanted: bool) -> None:
            updater.at_end = wanted
            update_card.refresh()

        with ui.element("aside").classes("update").props("role=status"):
            if updater.ready and updater.at_end and (doing := lib.doing()):
                html(f"<b>Facefinder {updater.ready[0]} se instalará sola</b>")
                html(f"Cuando acabe {doing}. No tienes que hacer nada.", "p")
                with ui.element("div").classes("row"):
                    if lib.may_be_cut():
                        button("Instalar ya", lambda: updater.install(lib.leave))
                    button("Cancelar", lambda: at_end(False), "plain")
                return
            if updater.ready:
                html(f"<b>Facefinder {updater.ready[0]} está lista</b>")
                html("Se cierra y se vuelve a abrir sola.", "p")
                with ui.element("div").classes("row"):
                    button("Actualizar", ask, "main")
                    button("Ahora no", hide, "plain")
                return
            name, done = updater.coming
            text = f"<b>Descargando Facefinder {name}</b><span>{done * 100:.0f} %</span>"
            html(text).classes("row")
            html(f'<i style="width:{done:.1%}"></i>').classes("meter")
            with ui.element("div").classes("row"):
                if updater.at_end:
                    html("Se instalará al terminar.", "span").classes("mute")
                    button("Cancelar", lambda: at_end(False), "plain")
                else:
                    button("Actualizar al terminar", lambda: at_end(True), "main")
                    button("Ocultar", hide, "plain")

    @ui.refreshable
    def reminder_card() -> None:
        """Say that it is time to bring a disk up to date."""
        told = lib.reminder
        if not told or lib.asks_to_process() or here == "Copia de seguridad":
            return

        def later() -> None:
            remind.put_off(lib.con, told)
            lib.reminder = None
            reminder_card.refresh()
            television_card.refresh()

        with ui.element("aside").classes("update").props("role=status"):
            html(f"<b>{escape(told.title)}</b>")
            html(escape(told.text), "p")
            with ui.element("div").classes("row"):
                go = "Ponerlo al día" if told.is_connected else "Ver cómo"
                button(go, lambda: ui.navigate.to(told.address), "main")
                button("Ahora no", later, "plain")

    @ui.refreshable
    def television_card() -> None:
        """Offer the television of another home, when none of those known is here."""
        found = lib.new_television
        # Only one of these notices at once, as all of them are in the same corner
        if not found or lib.asks_to_process() or lib.reminder or here == "Salvapantallas":
            return

        def refuse() -> None:
            televisions.turn_down(lib.con, found["id"])
            lib.new_television = None
            television_card.refresh()

        with ui.element("aside").classes("update").props("role=status"):
            html("<b>Hay otra tele en este wifi</b>")
            html(escape(found["name"]), "p")
            with ui.element("div").classes("row"):
                to = f"/salvapantallas?tele={found['ip']}"
                button("Poner las fotos", lambda: ui.navigate.to(to), "main")
                button("No", refuse, "plain")

    @ui.refreshable
    def pending_card() -> None:
        """Offer to process what is new, as nobody goes and looks for that button."""
        if not lib.asks_to_process() or here == "Actividad":
            return
        photos, videos, _ = lib.work.work

        def start() -> None:
            lib.work.start()
            pending_card.refresh()

        def later() -> None:
            lib.put_off = lib.work.counts[db.PENDING]
            pending_card.refresh()
            television_card.refresh()

        some = [count(photos, "foto", "fotos")] if photos else []
        some += [count(videos, "vídeo", "vídeos")] if videos else []
        with ui.element("aside").classes("update").props("role=status"):
            html(f"<b>Hay {' y '.join(some)} sin procesar</b>")
            html("Para saber quién sale en ellas.", "p")
            if off := lib.sharing and lib.sharing.list_off():
                html(f"Si {escape(' y '.join(off))} ya las tiene, enciéndelo y vendrán solas.",
                     "p")  # fmt: skip
            with ui.element("div").classes("row"):
                button("Procesar", start, "main")
                button("Ahora no", later, "plain")

    if lib.damaged:
        damaged_card(lib)
    door_card()
    update_card()
    pending_card()
    reminder_card()
    television_card()
    refresh()
    ui.timer(2, refresh)
    return ui.element("main").classes("page")


def drop(element: ui.element) -> None:
    """Take something out of the page, if the user has not left it meanwhile."""
    if not element.is_deleted:
        element.delete()


async def ask_person(
    lib: Library, title: str, exclude: int | None = None, remove: str = ""
) -> str | None:
    """Let the user choose a person or write a new name. Return the name.

    With a text for remove, the user can also choose nobody, which returns "".
    """
    known = [p for p in lib.people() if people.is_named(p.name) and p.id != exclude]
    matches: list[db.Person] = known

    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html(escape(title), "h2")
        field = ui.element("input").classes("field").props(
            'autofocus maxlength=60 placeholder="Escribe un nombre" aria-label="Nombre"'
        )  # fmt: skip

        @ui.refreshable
        def options(text: str = "") -> None:
            nonlocal matches
            matches = [p for p in known if fold(text) in fold(p.name)]
            exact = any(fold(p.name) == fold(text) for p in matches)
            with ui.element("div").classes("options"):
                for i, person in enumerate(matches):
                    with ui.element("button").classes(
                        f"option {'first' if text and not i else ''}"
                    ) as o:
                        o.on("click", lambda _, name=person.name: dialog.submit(name))
                        html(
                            f'<img src="{face_url(person.cover)}" alt="">{escape(person.name)}'
                            f"<small>{count(person.photos, 'foto', 'fotos')}</small>"
                        ).style("display:contents")
                if text and not exact and people.is_named(text):
                    with ui.element("button").classes("option") as o:
                        o.on("click", lambda: dialog.submit(text))
                        html(f"Crear a {escape(text)}")

        options()
        written = ""

        def write(event) -> None:
            nonlocal written
            written = event.args.strip()
            options.refresh(written)

        def enter() -> None:
            if written:
                if matches or people.is_named(written):
                    dialog.submit(matches[0].name if matches else written)

        with ui.element("div").classes("row").style("margin-top:14px"):
            if remove:
                button(remove, lambda: dialog.submit(""))
            button("Cancelar", dialog.close, "plain")
        field.on("input", write, js_handler="(event) => emit(event.target.value)")
        field.on("keydown.enter", enter)
    name = await dialog
    drop(dialog)
    return name


async def ask_sure(title: str, text: str, yes: str) -> bool:
    """Ask before doing something that takes long to put back as it was."""
    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html(escape(title), "h2")
        html(escape(text), "p").classes("mute")
        end_row(dialog, yes, lambda: dialog.submit(True))
    sure = await dialog
    drop(dialog)
    return bool(sure)


async def ask_text(title: str, now: str = "") -> str:
    """Let the user write a name. Return nothing if it was closed."""
    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html(escape(title), "h2")
        field = text_field(lambda text: None, 'aria-label="Nombre" autofocus maxlength=40', now)
        field.on("keydown.enter", lambda e: dialog.submit(e.args), js_handler=WRITTEN)
        end_row(dialog, "Guardar", dialog.submit, WRITTEN)
    name = await dialog
    drop(dialog)
    return (name or "").strip()


async def ask_who(lib: Library, folder: Folder) -> bool:
    """Let the user choose which computers of the house know of a folder."""
    pairs, now = lib.sharing.pairs(), lib.sharing.shared_with(folder.id)
    kind = "all" if now is None else "some" if now else "none"
    chosen = set(now or [])
    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html(f"¿Con quién compartes «{escape(folder.path.name or str(folder.path))}»?", "h2")
        html(
            "Verán estas fotos y quién sale en ellas. Los archivos siguen solo aquí.", "p"
        ).classes("mute")

        @ui.refreshable
        def choice() -> None:
            switch({"Toda la casa": "all", "Algunos": "some", "Nadie": "none"}, kind, turn)
            if kind != "some":
                html("También los ordenadores que se unan más adelante." if kind == "all" else
                     "Los demás no sabrán ni que existe.", "p").classes("mute")  # fmt: skip
                return
            for computer, pair in pairs.items():
                on, name = computer in chosen, escape(pair["name"])
                with ui.element("div").classes("branch" if on else "branch out"):
                    old = on and not lib.sharing.keeps(computer)
                    detail = "La recibirá cuando esté abierto y con esta versión" if old else ""
                    html(f"<b>{name}</b><small>{detail}</small>")
                    box = ui.element("button").classes("tick")
                    box.on("click", lambda _, one=computer: mark(one))
                    box.props(f'role=checkbox aria-checked={str(on).lower()}'
                              f" aria-label={quoted(f'Compartir con {name}')}")  # fmt: skip
            html("No se lo dirán a los demás, ni sale en el disco de la tele.", "p").classes("mute")

        def turn(value: str) -> None:
            nonlocal kind
            kind = value
            choice.refresh()

        def mark(computer: str) -> None:
            chosen.symmetric_difference_update({computer})
            choice.refresh()

        choice()
        with ui.element("div").classes("row").style("margin-top:18px"):
            button("Guardar", lambda: dialog.submit(True), "main")
            button("Cancelar", lambda: dialog.submit(False), "plain")
    done = bool(await dialog)
    drop(dialog)
    if done:
        who = None if kind == "all" else sorted(chosen) if kind == "some" else []
        await run.io_bound(lib.sharing.share_with, folder.id, who)
    return done


async def ask_shared(lib: Library, begins: bool = False) -> bool:
    """Let the user choose which folders are shared with the other computers of the house.

    Who begins a house also gives it a name.
    """
    private = lib.sharing.private()
    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html("¿Qué carpetas compartes?", "h2")
        html("De las que no marques no sale nada, ni las personas que solo salen en ellas. Lo"
             " puedes cambiar luego en Dispositivos.", "p").classes("mute")  # fmt: skip

        @ui.refreshable
        def rows() -> None:
            for folder in list_folders(lib.con):
                shared = folder.id not in private
                with ui.element("div").classes("branch" if shared else "branch out"):
                    name = escape(folder.path.name or str(folder.path))
                    html(f"<b>{name}</b><small>{escape(str(folder.path))}</small>")
                    box = ui.element("button").classes("tick")
                    box.on("click", lambda _, i=folder.id: turn(i))
                    box.props(f'role=checkbox aria-checked={str(shared).lower()}'
                              f" aria-label={quoted(f'Compartir {name}')}")  # fmt: skip

        def turn(folder: int) -> None:
            private.symmetric_difference_update({folder})
            rows.refresh()

        rows()
        named = None
        if begins and not lib.sharing.pairs():
            named = "Casa"

            def name(text: str) -> None:
                nonlocal named
                named = text

            html("Nombre de la casa", "p").style("margin:20px 0 6px")
            text_field(name, 'aria-label="Nombre de la casa" maxlength=40', named)
        with ui.element("div").classes("row").style("margin-top:18px"):
            button("Compartir", lambda: dialog.submit(True), "main")
            button("Cancelar", lambda: dialog.submit(False), "plain")
    done = bool(await dialog)
    drop(dialog)
    if done:
        before = lib.sharing.private()
        for folder in list_folders(lib.con):
            if (folder.id in private) != (folder.id in before):  # else it may be only for some
                lib.sharing.share_with(folder.id, [] if folder.id in private else None)
        if named:
            lib.sharing.name_house(named)
    return done


async def ask_folder() -> Path | None:
    """Let the user choose a folder, with the Windows dialog when there is one."""
    if app.native.main_window:
        chosen = await app.native.main_window.create_file_dialog(FOLDER_DIALOG)
        return Path(chosen[0]) if chosen else None
    with ui.dialog() as dialog, ui.element("div").classes("ask"):
        html("¿Qué carpeta?", "h2")
        text_field(lambda text: None, 'placeholder="D:\\\\Fotos" aria-label="Carpeta" autofocus')
        end_row(dialog, "Añadir", dialog.submit, WRITTEN)
    text = await dialog
    drop(dialog)
    return Path(text.strip().strip('"')) if text and text.strip() else None
