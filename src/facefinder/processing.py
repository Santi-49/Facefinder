"""Runs the slow work in the background, so that the interface never waits."""

import errno
import logging
import math
import sqlite3
import threading
import time
import urllib.error
from collections import deque
from collections.abc import Callable
from pathlib import Path

from . import db, polite
from .absorb import absorb
from .duplicates import stack_photos
from .engine import Engine
from .folders import find_absent
from .group import group_unnamed
from .identify import identify
from .index import count_known, index_photos, pending_work, progress, scan_folders
from .look import Looker
from .media import Media
from .model import explain
from .people import apply_corrections
from .portraits import Judge, rate_faces
from .recall import recall
from .share import Progress
from .suggest import suggest
from .sync import is_on, name_faces

log = logging.getLogger(__name__)

METHOD = 5  # raised when the way to recognise the faces gets better, to do it again
AFTER = 20  # seconds from when the first page is seen until the faces are recognised
MOST_REST = 2.0  # seconds, of each time that it leaves the computer to who uses it
MOST_WAIT = 15  # seconds left to the screensaver between two batches
REVIEW_EVERY = 5000  # photos between two rounds of recognition
TRIES, BUSY = 5, 10  # times that it goes on if the database is busy, and seconds between them
LEARN_EVERY = 900  # seconds between two rounds because of corrections, as each takes minutes
READING = ("scanning", "sharing", "recalling", "starting", "indexing")  # it uses the disks
LOOK_EVERY = 600  # seconds between two searches of new photos, while there are only videos left


def say_problem(error: Exception) -> str:
    """Say what the user can do about an error. The whole of it is in the log."""
    text = explain(error).lower()
    if getattr(error, "errno", None) == errno.ENOSPC or "disk is full" in text:
        return "No queda sitio en el disco. Libera un poco y vuelve a empezar."
    if "malformed" in text or "not a database" in text:
        return "Los datos están dañados. Cierra Facefinder y vuelve a abrirlo."
    if isinstance(error, urllib.error.URLError):
        return "Falta descargar el reconocimiento, y para eso hace falta internet."
    if isinstance(error, MemoryError):
        return "No queda memoria. Cierra otros programas y vuelve a empezar."
    return (
        "Algo ha fallado. Vuelve a empezar: sigue por donde iba. Si se repite, guarda el informe en"
        " Ajustes, Avanzado."
    )


class Processor:
    """Looks for new photos, indexes them and recognises the faces."""

    def __init__(self, database: Path, models: Path, media: Media) -> None:
        self._database, self._models, self._media = database, models, media
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state = "idle"  # idle, scanning, sharing, recalling, starting, indexing, recognising
        self.error = ""
        self.recognised = 0.0  # how much is done, from 0 to 1, while it recognises
        self.counts = {db.PENDING: 0, db.DONE: 0, db.UNREADABLE: 0}
        self.work = (0, 0, 0)  # photos and videos pending, and the size of those videos
        self.speed = 0.0  # photos per second
        self.video_speed = 0.0  # bytes of video per second
        self.uses_gpu: bool | None = None  # unknown until something is processed
        self.gpu_problem = ""
        self.later = 0  # photos next to damaged parts of the disk
        self.bring = None  # brings what another computer has already processed: see share.py
        self.is_alone = lambda: False  # whether none of those computers answered
        self.recalled = Progress("", whole=True)  # while it uses what they had told: see recall.py
        self.give_way = lambda: False  # whether someone else needs the disk more
        self.is_used = lambda: False  # whether somebody is using the computer
        self.opening = False  # until the first page is seen: see let_begin
        self._late = False  # whether the faces wait for that
        self._rested = time.monotonic()
        self.paused = False  # by the user, until it is started again
        self.is_alone_here = False  # whether it began because nobody uses the computer
        self._corrected = False
        self._recognised = -math.inf  # when, for the last time
        self.queued = False  # whether to process as soon as what it is doing ends
        self._to_share = False  # whether to ask the other computers when it ends
        self._returned = False  # whether a disk came back while it was working
        self.recognitions = 0  # so that the pages know that there is something new
        self.finished_runs = 0  # lets pages know that there is something new to show
        con = db.connect(database)
        self._refresh(con)
        saved = dict(con.execute("SELECT key, value FROM settings"))
        self.speed, self.video_speed = saved.get("speed", 0.0), saved.get("video_speed", 0.0)
        con.close()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def stopping(self) -> bool:
        return self.running and self._stop.is_set()

    @property
    def seconds_left(self) -> float | None:
        """Estimate from the speeds measured, or None until there is one for what is pending."""
        photos, _, video_bytes = self.work
        if photos and not self.speed or video_bytes and not photos and not self.video_speed:
            return None
        left = photos / self.speed if photos else 0.0
        return left + (video_bytes / self.video_speed if self.video_speed else 0.0)

    @property
    def videos_unknown(self) -> bool:
        """Whether the estimate leaves out the videos, because none was ever processed."""
        return bool(self.work[1]) and not self.video_speed

    @property
    def synchronised(self) -> tuple[int, int]:
        """How many files have all that can be known of them, and how many there are."""
        done, pending = self.counts[db.DONE], self.counts[db.PENDING]
        return done - self.known, done + pending

    def check_folder(self) -> None:
        """Look for new photos without opening them."""
        self._launch(self._scan)

    def look_again(self) -> None:
        """Look for the photos of a disk that is back, now or when the work ends."""
        self._returned = self.running
        self._launch(self._scan)

    def start(self) -> None:
        """Process everything pending."""
        self.paused = self.is_alone_here = False
        self._launch(self._index)

    def start_alone(self) -> None:
        """The same, as nobody is using the computer: see idle.py."""
        self.is_alone_here = True
        self._launch(self._index)

    def leave(self) -> None:
        """Stop what was begun like that. It is not the user who pauses it."""
        self._stop.set()
        self.is_alone_here = False
        self._go_on(False)  # nor does it begin when the program is opened, with somebody there

    def use_new_folder(self) -> None:
        """Look for its photos and process them, without having to ask for it."""
        self.queued = True
        self._launch(self._scan)

    def share(self) -> None:
        """Bring only what another computer has already processed."""
        self._launch(self._share)

    def restart(self) -> None:
        """Leave what it is doing and begin again, as something has changed."""
        self._stop.set()

        def again() -> None:
            self.wait()
            self.start()

        threading.Thread(target=again, daemon=True).start()

    def recognise(self) -> None:
        """Recognise again after the user's corrections, now or in the middle of the work."""
        if self.opening:
            self._late = True
            return
        self._corrected = self.running
        self._launch(self._recognise)

    def let_begin(self, wait: float = AFTER) -> None:
        """Do what has waited for the first page, as both at once would take much longer to open."""

        def begin() -> None:
            self.opening = False
            if self._late:
                self._late = False
                self.recognise()

        if self.opening:
            timer = threading.Timer(wait, begin)
            timer.daemon = True
            timer.start()

    def _rest(self) -> None:
        """Stop for as long as it has worked, if somebody uses the computer: half is theirs."""
        if self.is_used():
            self._stop.wait(min(time.monotonic() - self._rested, MOST_REST))
        self._rested = time.monotonic()

    def retry_unreadable(self) -> None:
        """Try again with the photos that could not be read."""
        con = db.connect(self._database)
        with con:
            con.execute("UPDATE files SET state = ? WHERE state = ?", (db.PENDING, db.UNREADABLE))
        self._refresh(con)
        con.close()
        self.start()

    def stop(self) -> None:
        """Stop at once. Everything done is saved, except the few photos in progress."""
        self.paused = True
        self._stop.set()
        self._go_on(False)

    def let_go(self) -> None:
        """Leave what it is doing, as a drive is going to be unplugged. It goes on by itself after.

        The user has not paused it: with the drive back, or with what there is in others, it works.
        """
        worked = self.running and self.state in READING
        if worked:
            self._stop.set()
            while self.running and self.state in READING:
                time.sleep(0.05)
            self._go_on(True)
            self._stop.clear()  # what it does now, if anything, does not read any photo

    def _go_on(self, value: bool) -> None:
        """Remember whether to go on by itself when the program is opened again."""
        con = db.connect(self._database)
        self._remember(con, processing=int(value))
        con.close()

    def wait(self) -> None:
        """Wait until the background work ends."""
        if self._thread:
            self._thread.join()

    def _refresh(self, con: sqlite3.Connection) -> None:
        self.counts = progress(con)
        self.work = pending_work(con)
        self.known = count_known(con)

    def _launch(self, work) -> None:
        if self.running:
            self.queued |= work == self._index and self.state in ("scanning", "recognising")
            # Else it would never begin if there is always something to recognise
            self._to_share |= work == self._share and self.state == "recognising"
            return
        self.is_alone_here &= work == self._index
        self._stop.clear()
        self.error = ""
        self._thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self._thread.start()

    def _run(self, work) -> None:
        con = db.connect(self._database)
        polite.step_back(True)
        try:
            for tries in range(TRIES, 0, -1):
                try:
                    work(con)
                    break
                except sqlite3.OperationalError as error:
                    if tries == 1 or not db.is_busy(error) or self._stop.wait(BUSY):
                        raise
                    log.warning("The database was busy: it goes on where it was")
        except Exception as error:
            log.exception("Background work failed: %s", explain(error))
            self.error = say_problem(error)
        finally:
            self._refresh(con)
            con.close()
            self.state = "idle"
            polite.step_back(False)
        if self.queued and not self._stop.is_set():
            self.queued = False
            self._run(self._index)
        elif self._to_share and not self._stop.is_set():
            self._to_share = False
            self._run(self._share)
        elif self._returned and not self._stop.is_set():
            self._returned = False
            self._run(self._scan)
        elif self._corrected and not self._stop.is_set():  # corrected while it was recognising
            self._run(self._recognise)

    def _scan(self, con: sqlite3.Connection) -> None:
        self.state = "scanning"
        scan_folders(con)
        # The computer was switched off before the last faces were recognised
        corrected = apply_corrections(con, self._database.with_name("corrections.json"))
        left = {
            key
            for (key,) in con.execute(
                "SELECT key FROM settings WHERE key IN ('processing', 'unrecognised') AND value"
            )
        }
        self._refresh(con)
        # It was closed without pausing, or a disk was unplugged
        if self.queued or "processing" in left and self._can_read(con):
            self.queued = False
            self._corrected = "unrecognised" in left
            self._index(con)
        elif corrected or "unrecognised" in left or self._is_outdated(con):
            if self.opening:
                self._late = True
            else:
                self._recognise(con)

    def _can_read(self, con: sqlite3.Connection) -> bool:
        """Tell whether some of what is pending is in a disk that is plugged in."""
        rows = con.execute(
            "SELECT DISTINCT d.path FROM files f JOIN folders d ON d.id = f.folder_id"
            " AND d.active WHERE f.state = ?",
            (db.PENDING,),
        ).fetchall()
        return len(find_absent([Path(path) for (path,) in rows])) < len(rows)

    def _is_outdated(self, con: sqlite3.Connection) -> bool:
        """Tell whether the faces were recognised by an older version of the program."""
        row = con.execute("SELECT value FROM settings WHERE key = 'method'").fetchone()
        known = con.execute("SELECT 1 FROM faces WHERE embedding IS NOT NULL LIMIT 1").fetchone()
        return bool(known) and (not row or row[0] != METHOD)

    def _recognise(self, con: sqlite3.Connection) -> None:
        self.state = "recognising"
        self._corrected = False
        self._remember(con, unrecognised=1)  # if it is closed before the end, it is done later
        self.recognised, self._rested = 0.0, time.monotonic()

        def part(start: float, end: float) -> Callable[[float], None]:
            """Return what a step calls, for the whole to go on from one to the next."""

            def going(share: float) -> None:
                self.recognised = start + (end - start) * share
                self._rest()

            return going

        stack_photos(con)
        absorb(con, part(0.02, 0.1))
        identify(con, going=part(0.1, 0.8))
        if self.is_alone() and is_on(
            con
        ):  # others of the house may have said who somebody is, before it was here
            name_faces(con)
        group_unnamed(con, part(0.8, 0.95))
        part(0.95, 1)(0)
        suggest(con)
        try:
            rate_faces(con, self._media, lambda: Judge(self._models), self._stop, part(0.95, 1))
        except OSError as error:  # without internet it is tried again the next time
            log.warning("The portraits could not be rated: %s", error)
        db.choose_covers(con)
        self._remember(con, unrecognised=0, method=METHOD)
        self._recognised = time.monotonic()
        self.recognitions += 1

    def _remember(self, con: sqlite3.Connection, **values: float) -> None:
        with con:
            con.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", values.items())

    def _share(self, con: sqlite3.Connection) -> None:
        if self._bring(con):
            self._recognise(con)
            self.finished_runs += 1

    def _bring(self, con: sqlite3.Connection) -> int:
        """Bring what others of the house processed or, if nobody answers, use what they told."""
        if not self.bring:
            return 0
        waits = "SELECT 1 FROM files WHERE state IN (?, ?) LIMIT 1"
        if not con.execute(waits, (db.PENDING, db.KNOWN)).fetchone():
            return 0
        self.state = "sharing"
        brought = self.bring(con, self._stop, self._refresh)
        if not self.is_alone() or self._stop.is_set() or not self._can_read(con):
            return brought
        self.state, self.recalled = "recalling", Progress("", whole=True)

        def going(done: int, total: int) -> None:
            self.recalled.step(done, total)
            self._refresh(con)

        found = recall(con, self._media, self._stop, going)
        if found:
            stack_photos(con)
            db.choose_covers(con)
            self.recognitions += 1
        self._refresh(con)
        return brought + found

    def _index(self, con: sqlite3.Connection) -> None:
        if self._bring(con) and not progress(con)[db.PENDING]:
            self._recognise(con)
            self.finished_runs += 1
            return
        if self._stop.is_set():
            return
        self.state = "starting"
        engine, looker = Engine(self._models), Looker(self._models)
        self.state = "indexing"
        self._remember(con, unrecognised=1, processing=int(not self.is_alone_here))
        while self._go_through(con, engine, looker):
            log.info("There are new photos, and they go before the videos")
        self._remember(con, speed=self.speed, video_speed=self.video_speed)
        # With its disk unplugged, what is left waits for it. If the user paused, for the user
        waits = progress(con)[db.PENDING] and (self._returned or not self._can_read(con))
        self._remember(con, processing=int(bool(waits and not self._stop.is_set())))
        self._recognise(con)
        self.finished_runs += 1

    def _go_through(self, con: sqlite3.Connection, engine: Engine, looker: Looker) -> bool:
        """Process everything pending. Return whether it left it because of new photos."""
        models = engine.model, looker.model
        looked = self._rested = time.monotonic()
        steps = deque([(time.monotonic(), 0, 0)], maxlen=200)
        handled = photos = 0  # the photos are those since the last recognition
        for step in index_photos(con, engine, looker, self._media, stop=self._stop):
            self.uses_gpu = all(model.uses_gpu for model in models)
            self.gpu_problem = next((model.problem for model in models if model.problem), "")
            if step.video_bytes and not steps[-1][2]:  # the videos begin
                steps = deque([steps[-1]], maxlen=200)
            handled += step.files
            self.later = step.later
            steps.append((time.monotonic(), handled, steps[-1][2] + step.video_bytes))
            # The clock of Windows can give the same time twice
            elapsed = max(steps[-1][0] - steps[0][0], 0.001)
            if step.video_bytes:
                self.video_speed = (steps[-1][2] - steps[0][2]) / elapsed
            else:
                self.speed = (handled - steps[0][1]) / elapsed
            self._refresh(con)
            if step.video_bytes and time.monotonic() - looked > LOOK_EVERY:
                looked = time.monotonic()
                before = self.work[0]
                scan_folders(con)
                self._refresh(con)
                if self.work[0] > before:
                    return True
            limit = time.monotonic() + MOST_WAIT
            while self.give_way() and time.monotonic() < limit and not self._stop.wait(0.2):
                pass
            self._rest()
            if self._stop.is_set():
                break
            photos = photos if step.video_bytes else photos + step.files
            # The videos take hours, so everything is recognised before them
            learn = self._corrected and time.monotonic() - self._recognised > LEARN_EVERY
            if photos >= REVIEW_EVERY or step.video_bytes and (photos or learn):
                photos = 0
                self._recognise(con)
                self.state = "indexing"
                steps = deque([(time.monotonic(), *steps[-1][1:])], maxlen=200)
                self._remember(con, unrecognised=1)
        return False
