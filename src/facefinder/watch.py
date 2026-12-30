"""Looks at what the program is doing, to tell whoever is not looking at it: see notices.py."""

import json
import logging
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from nicegui import run

from . import awake, backup, choice, dates, db, disk, drives, feasts, idle, remind
from .backup_page import Copier, copier_of
from .disk_page import Filler
from .eject import take_out
from .notices import DAY, HOUR, Button, Notice, Notices
from .people import is_named
from .processing import Processor
from .saver import Photo, Saver
from .shell import Library, count

log = logging.getLogger(__name__)

LONG = 180  # seconds of work after which its end is worth telling
SOON = 900  # seconds before the guests come, or go
SHORT = 1800  # a visit that does not last more than this is not told that it ends
MANY = 200  # new photos, to offer to process them
NAMED = "named_at"  # in the settings, when the user corrected a face for the last time
FORGOTTEN = 14 * DAY  # without naming anybody
STRANGERS, SHARE = 5, 0.25  # groups with many photos, and part of the faces, that have no name
OFTEN = 20  # photos of somebody who is worth a name
IDEAS_EVERY = 600  # seconds between two looks at what could be better
STAY = "Está bien así"
WORTH = 3  # good photos of a day, to remember it
SENT = 50  # photos of it that go to the television
QUIET = "birthdays_quiet"  # in the settings: whose birthday is not told


class Watch:
    """Notices what has changed since the last time that it looked."""

    def __init__(
        self, lib: Library, saver: Saver, notices: Notices, go: Callable[[str], object]
    ) -> None:
        self._lib, self._saver, self._notices, self._go = lib, saver, notices, go
        self._awake = awake.Awake()
        self._began: tuple[float, int, bool] | None = None  # the processing that the user waits for
        self._copies: dict[int, tuple[float, int]] = {}  # when each one began, and how many ended
        self._asked = ""  # the last computer that wanted to come in
        self._reminded: remind.Reminder | None = None
        self._coming = self._ends = 0.0  # the visits that were already told
        self._looked = False
        self._unplugged = 0.0  # the visit in which it was told
        self._thought = time.monotonic()

    async def look(self) -> None:
        """Tell what there is to tell. It is called every few seconds, always from one thread."""
        for part in (self._guests, self._door, self._processing, self._copying, self._disk):
            try:
                done = part()
                if done is not None:
                    await done
            except Exception:  # one that fails must not silence the others
                log.warning("Something could not be watched", exc_info=True)
        self._looked = True
        self._notices.wake()
        if self._lib.corrected:
            self._note_named()
        if time.monotonic() - self._thought > IDEAS_EVERY:
            self._thought = time.monotonic()
            self._think()
            await self._remember()

    def _open(self, text: str, address: str = "/") -> Button:
        return Button(text, lambda: self._go(address))

    # The guests

    def _gives(self) -> bool:
        """Tell whether the photos of the television are, or would be, those of this computer."""
        sharing = self._lib.sharing
        return self._saver.settings.on and not (sharing and sharing.elsewhere())

    def _guests(self) -> None:
        show, now = self._saver.settings, time.time()
        gives = self._gives()
        here = bool(show.guests) and show.since <= now < show.until
        coming = bool(show.guests) and 0 < show.since - now
        soon = coming and show.since - now < awake.BEFORE
        always = self._saver.is_watched and awake.is_wanted(self._lib.con)
        copying = self._lib.should_stay_awake() and idle.is_plugged()
        self._awake.set(copying or gives and (here or soon or always))
        if not gives:
            return
        if coming and show.since - now <= SOON and self._coming != show.since:
            self._coming = show.since
            minutes = count(max(1, round((show.since - now) / 60)), "minuto", "minutos")
            laptop = "enchufado y con la tapa abierta" if idle.has_battery() else "encendido"
            text = f"Deja el ordenador {laptop}, para que la tele tenga fotos."
            buttons = Button("Entendido"), self._open("Cambiar la hora", "/salvapantallas")
            notice = Notice("coming", f"Los invitados llegan en {minutes}", text, buttons, 60)
            self._notices.tell(notice, urgent=True)
        elif coming and show.since - now > SOON:
            self._coming = 0
        ending = here and show.until - now <= SOON and self._ends != show.until
        if ending and self._saver.is_watched and show.until - show.since > SHORT:
            self._ends = show.until
            until = show.until

            def stay() -> None:
                self._saver.stay_until(until + HOUR)

            minutes = count(max(1, round((until - now) / 60)), "minuto", "minutos")
            text = "Después, la tele vuelve a las fotos de siempre."
            buttons = Button("Una hora más", stay), Button(STAY)
            notice = Notice("ending", f"La visita acaba en {minutes}", text, buttons, 20)
            self._notices.tell(notice, urgent=True)
        if here and self._saver.is_watched and self._unplugged != show.since:
            if idle.has_battery() and not idle.is_plugged():
                self._unplugged = show.since
                title, text = "Enchufa el ordenador", "Sin batería, la tele se queda sin fotos."
                notice = Notice("power", title, text, (Button("Entendido"),), 60)
                self._notices.tell(notice, urgent=True)

    # Another computer

    def _door(self) -> None:
        waiting = self._lib.doors and self._lib.doors.waiting()
        ticket, other = waiting or ("", None)
        if ticket == self._asked:
            return
        self._asked = ticket
        if not other:
            return
        what = "unirse a tu casa" if other.computer else "ver las fotos de la tele"
        text = "Abre Facefinder para decidirlo."
        refuse = Button("Ahora no", lambda: self._lib.doors.answer(ticket, False))
        title = f"{other.name} quiere {what}"
        self._notices.tell(Notice("door", title, text, (self._open("Revisar"), refuse), 10), True)

    # What takes long

    def _processing(self) -> None:
        work = self._lib.work
        if work.running:
            if work.is_alone_here:
                self._began = None  # nobody is waiting for it
            elif work.state in ("starting", "indexing") and not self._began:
                self._began = time.monotonic(), work.counts[db.DONE], bool(work.work[1])
            return
        if not self._began:
            return
        (began, before, videos), self._began = self._began, None
        self._tell_processed(work, work.counts[db.DONE] - before, time.monotonic() - began, videos)

    def _tell_processed(self, work: Processor, done: int, took: float, videos: bool) -> None:
        go = self._open("Seguir", "/procesar")
        if work.error:
            title = "Se ha parado el procesado de tus fotos"
            self._notices.tell(Notice("processed", title, work.error, (go,)))
        elif work.paused:
            return
        elif work.counts[db.PENDING] and self._lib.absent:
            title = "Se ha parado el procesado de tus fotos"
            text = "No se encuentra una carpeta. Conecta el disco y sigue solo."
            self._notices.tell(Notice("processed", title, text, (go,)))
        elif done and took > LONG and not work.counts[db.PENDING]:
            some = ("foto procesada", "fotos procesadas")
            if videos:
                some = ("foto o vídeo procesado", "fotos y vídeos procesados")
            title = f"Ya está: {count(done, *some)}"
            see = self._open("Ver las fotos")
            self._notices.tell(Notice("processed", title, "", (see,)))

    async def _copying(self) -> None:
        for one in (self._lib.copier, self._lib.filler):
            if not one:
                continue
            began, ended = self._copies.get(id(one), (0.0, one.ended))
            if one.running and not began:
                began = time.monotonic()
            if one.ended != ended:
                took = time.monotonic() - began if began else 0
                await self._tell_copied(one, took)
                began = time.monotonic() if one.running else 0.0
            self._copies[id(one)] = began, one.ended

    async def _tell_copied(self, one: Copier | Filler, took: float) -> None:
        if one.stopped:
            return
        if isinstance(one, Filler):
            place, title, page = one.disk, "El disco de la tele está listo", "/disco?para=tele"
            stopped = "El disco de la tele se ha quedado a medias"
        else:
            place, page = one.place, "/copia"
            if place and place.name == backup.FOLDER:
                place = place.parent
            title, stopped = {
                "Revisando": ("La copia está revisada", "No se ha podido revisar la copia"),
                "Arreglando": ("La copia está arreglada", "No se ha podido arreglar la copia"),
            }.get(one.doing, ("La copia ha terminado", "La copia se ha parado"))
            if one.where:
                title = "Tus fotos ya están en este ordenador"
        if one.failed:
            again = self._open("Seguir", page)
            self._notices.tell(Notice("copied", stopped, one.text, (again,)))
            return
        if took < LONG / 3 or self._lib.is_copying():  # the disk of the television comes after
            return
        buttons = (self._open("Ver", page),)
        text = one.text
        if place and await run.io_bound(drives.is_external, place):

            async def out() -> None:
                said = await take_out(self._lib, place)
                self._notices.tell(
                    Notice("out", said.split(". ")[0], "", (Button("Entendido"),), 5)
                )

            if not getattr(one, "found", None):
                buttons = (Button("Expulsar el disco", out), *buttons)
        self._notices.tell(Notice("copied", title, text, buttons))

    # The disk of the backup

    def _disk(self) -> None:
        told = self._lib.reminder
        if told == self._reminded:
            return
        self._reminded = told
        if not told:
            return

        def later() -> None:
            remind.put_off(self._lib.con, told)
            self._lib.reminder = None

        if told.is_connected:
            save = told.kind == remind.BACKUP
            do = Button("Guardar", lambda: self._save(told.address)) if save else None
            buttons = do or self._open("Ponerlo al día", told.address), Button("Ahora no", later)
            self._notices.tell(Notice("save", told.title, told.text, buttons), every=DAY)
        else:
            buttons = self._open("Ver cómo", told.address), Button("Más tarde", later)
            self._notices.suggest(Notice("bring", told.title, told.text, buttons), 7 * DAY)

    async def _save(self, address: str) -> None:
        """Bring the backup up to date. If there is anything to decide, only open its page."""
        place = db.read_setting(self._lib.con, remind.BACKUP, {}).get("place")
        copier = copier_of(self._lib)
        if not place or copier.running or self._lib.is_copying():
            self._go(address)
            return

        def see() -> backup.Plan | None:
            con = db.connect(self._lib.database)
            try:
                if (Path(place) / disk.OURS).is_dir():  # what goes to the television too
                    return None
                near = self._lib.sharing.list_near() if self._lib.sharing else set()
                photos = choice.find_for_copy(con, choice.read_copy(con))
                return backup.look(con, Path(place), photos=photos, near=near)
            except (backup.BackupError, OSError, sqlite3.Error) as error:
                log.warning("The backup has to be looked at: %s", error)
                return None
            finally:
                con.close()

        plan = await run.io_bound(see)
        if not plan or not plan.fits:
            self._go(address)
            return
        copier.after, copier.bring = None, self._lib.media.away
        copier.copy(plan, True)

    # What could be better

    def _think(self) -> None:
        lib = self._lib
        pending = lib.work.counts[db.PENDING]
        if pending >= MANY and lib.asks_to_process():

            def later() -> None:
                lib.put_off = pending

            title = f"Hay {count(pending, 'foto nueva', 'fotos nuevas')} sin procesar"
            text = "Hasta entonces no se pueden buscar por quién sale."
            buttons = Button("Procesar", lib.work.start), Button("Más tarde", later)
            self._notices.suggest(Notice("process", title, text, buttons), 7 * DAY)
        elif self._notices.may_suggest("name", 30 * DAY) and self._forgets_names():
            title = "Pon nombre a más gente"
            text = "Facefinder reconocerá mejor a todos."
            buttons = self._open("Poner nombres", "/personas"), Button("Más tarde")
            self._notices.suggest(Notice("name", title, text, buttons), 30 * DAY)

    # Memories

    async def _remember(self) -> None:
        """Tell what happened on a day like this, or that tomorrow is somebody's birthday."""
        if self._notices.may_suggest("birthday", DAY):
            self._birthday(date.today() + timedelta(1))
        if self._notices.may_suggest("today", DAY):
            some = await run.io_bound(self._find_memory, date.today())
            if some:
                self._tell_memory(some)

    def _find_memory(self, today: date) -> list[Photo]:
        """Return the photos of the year with more good ones on a day like this.

        They are those that could be on the television, so none that the user keeps out of it.
        """
        years = defaultdict(list)
        for photo in self._saver.usual_photos(now=True, search={}):
            same = len(photo.taken) == 10 and photo.taken[5:] == today.isoformat()[5:]
            if same and photo.who and photo.year and photo.year < today.year:
                years[photo.taken[:4]].append(photo)
        best = max(years.values(), key=len, default=[])
        return best if len(best) >= WORTH else []

    def _tell_memory(self, some: list[Photo]) -> None:
        day = date.fromisoformat(some[0].taken)
        key, ago = feasts.name_day(day), date.today().year - day.year
        title = f"Hoy hace {count(ago, 'año', 'años')}"
        what = feasts.write(key, day.year) if key in feasts.FEASTS else dates.write(some[0].taken)
        what = what.removeprefix("el ")
        place = f". {some[0].title}" if some[0].title else ""
        best = max(some, key=lambda photo: (len(photo.who), photo.quality))
        picture = self._lib.media.path("thumb", best.id)

        async def watch() -> None:
            problem, _ = await run.io_bound(self._lib.live.queue, [p.id for p in some[:SENT]])
            if problem:
                self._go("/salvapantallas")

        buttons = [self._open("Ver las fotos", f"/?a={day.year}-{day.year}&fecha={key}")]
        if self._lib.live and self._lib.has_television():
            buttons.append(Button("Poner en la tele", watch))
        seen = str(picture) if picture.exists() else ""
        text = f"{what[0].upper()}{what[1:]}{place}."
        notice = Notice("today", title, text, tuple(buttons), 12 * 60, seen)
        self._notices.suggest(notice, DAY / 2)

    def _birthday(self, tomorrow: date) -> None:
        quiet = db.read_setting(self._lib.con, QUIET, [])
        day = tomorrow.isoformat()
        some = [
            person
            for person in self._lib.people()
            if len(person.born or "") == 10 and person.born[4:] == day[4:] and person.photos
            and is_named(person.name) and not person.hidden and person.id not in quiet
        ]  # fmt: skip
        if not some:
            return
        person = max(some, key=lambda one: one.photos)

        def never() -> None:
            with self._lib.con as con:
                told = json.dumps([*quiet, person.id])
                con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (QUIET, told))

        buttons = [self._open("Ver sus fotos", f"/persona/{person.id}")]
        if self._saver.settings.on and not self._saver.settings.birthdays:
            show = Button("Poner en la tele mañana", lambda: self._saver.show_birthdays(day))
            buttons.append(show)
        buttons.append(Button("No recordar este", never))
        title = f"Mañana es el cumpleaños de {person.name}"
        self._notices.suggest(Notice("birthday", title, "", tuple(buttons), 12 * 60), DAY / 2)

    def _note_named(self) -> None:
        with self._lib.con as con:
            con.execute(
                "INSERT OR REPLACE INTO settings VALUES (?, ?)", (NAMED, json.dumps(time.time()))
            )

    def _forgets_names(self) -> bool:
        """Tell whether many who are often in the photos are nobody, and nobody does anything."""
        last = db.read_setting(self._lib.con, NAMED, 0.0)
        if not last:  # it is not known: it counts from now
            self._note_named()
            return False
        if time.time() - last < FORGOTTEN or self._lib.work.running:
            return False
        seen = [person for person in self._lib.people() if not person.hidden]
        unnamed = [person.photos for person in seen if not is_named(person.name)]
        everybody = sum(person.photos for person in seen)
        many = sum(photos >= OFTEN for photos in unnamed)
        return many >= STRANGERS and sum(unnamed) > SHARE * everybody
