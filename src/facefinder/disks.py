"""The disks of the house: each one is known in all its computers, wherever it is plugged in.

It goes on in the background. What a disk has is written in its hidden folder (hidden.py) and in a
register that the computers share (register.py). When a disk of the house comes to a computer for
the first time there is nothing to set: its folders are used, with all that was known of them.
"""

import contextlib
import json
import logging
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from . import backup, db, externals, hidden, register, sync, televisions, vault
from .backup_page import say_when
from .disk import OURS, sign
from .drives import is_file, is_folder
from .externals import External
from .folders import add_folder, remove_folder
from .share import LEFT, Sharing, pack

log = logging.getLogger(__name__)

WRITE_EVERY = 300  # seconds between two times that the news are written in a disk
STAYS = 86400  # seconds that a disk is still in a television, which may be off
TELEVISION = "tv:"  # and then its name, as the place where a disk is


class Disks:
    """Looks after the disks of the house. The work is done in a thread, with look."""

    def __init__(self, database: Path, sharing: Sharing) -> None:
        self._database, self._sharing = database, sharing
        self.register, self._stock = sharing.register, sharing.stock
        self.strangers: dict[str, str] = {}  # those of another house: their root and their name
        self._read: set[str] = set()  # those whose news were already read
        self._mine: dict[str, set[str]] = {}  # the folders of each one that are used here
        self._noted: dict[str, object] = {}  # what changes when there is something else in each one
        self._told: dict[str, tuple[tuple, float]] = {}  # what was written in each one, and when
        self._lock = threading.Lock()
        self.goes_on: Callable[[], bool] = lambda: True  # whether there is nothing else to do

    # What is seen of them

    def merge(self, con: sqlite3.Connection, disks: list[External]) -> list[External]:
        """Add those that are not here, and say of each one where it was seen."""
        decided = register.names(con)
        for one in self.register.every():
            chosen = decided.get(one.id, {})
            disk = next((disk for disk in disks if disk.id == one.serial), None)
            if disk is None:
                if chosen.get("gone", 0) > one.seen:
                    continue
                disk = External(one.serial, one.label or "Disco", "", False, one.seen)
                disk.copy = "copy" in one.uses
                disks.append(disk)
            disk.uid, disk.where, disk.photos = one.id, one.place, one.photos
            disk.at, disk.is_tv = max(disk.at, one.seen), "tv" in one.uses
            disk.name = chosen.get("name") or disk.name
        return sorted(disks, key=lambda disk: (not disk.here, disk.name.casefold()))

    def is_on(self, disk: str) -> bool:
        """Tell whether the photos of a disk can be opened now, here or through a computer."""
        return disk in self._sharing.plugged or bool(self._sharing.computer_with(disk))

    def beside(self, photo: int) -> Path | None:
        """Return the file of a photo in one of the disks that are here, whoever put it there."""
        roots = self._sharing.plugged
        if not roots:
            return None
        con = db.join(self._database)
        try:
            row = con.execute("SELECT hash FROM photos WHERE id = ?", (photo,)).fetchone()
        finally:
            con.close()
        for disk, path in self.register.find(row[0]) if row and row[0] else ():
            if (root := roots.get(disk)) and is_file(root / path):
                return root / path
        return None

    # The work

    def look(self, here: dict[str, tuple[str, str]], disks: list[External]) -> bool:
        """Bring up to date those that are here. Return whether there are new folders to look at."""
        if not self._lock.acquire(blocking=False):
            return False
        con = db.connect(self._database)
        try:
            roots, strangers, adopted = {}, {}, False
            local = {disk.id: disk for disk in disks if disk.here}
            for serial, (root, label) in here.items():
                try:
                    found = self._tend(con, Path(root), serial, label, local.get(serial))
                except hidden.StrangerError:
                    strangers[root] = label
                    continue
                except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
                    log.warning("A disk could not be brought up to date: %s", error)
                    continue
                if found:
                    roots[found[0]] = Path(root)
                    adopted |= found[1]
            for gone in self._read - roots.keys():
                self._read.discard(gone)
                self._noted.pop(gone, None)
                self._told.pop(gone, None)
            self._sharing.plugged, self.strangers = roots, strangers
            self._sharing.in_disks = self._find_folders(self.merge(con, disks))
            self._sharing.show_disks(con)
            return adopted
        finally:
            con.close()
            self._lock.release()

    def _tend(
        self, con: sqlite3.Connection, root: Path, serial: str, label: str, disk: External | None
    ) -> tuple[str, bool] | None:
        info = hidden.read_info(root)
        if not info and not (disk or is_folder(root / OURS)):
            return None  # nothing of ours
        if info and info.get("house") not in vault.read(con):
            raise hidden.StrangerError
        one, before = self._recognise(info, serial)
        me, adopted = db.library(con) or "first", False
        if one not in self._read:
            if info:
                if before:
                    log.info("A disk was copied whole from another one: now they are two")
                self._learn(con, root, before or one, one)
                adopted = self._adopt(con, root, one)
            self._read.add(one)
        elif not self.goes_on():  # it is changing now, so it waits for the end
            self.register.saw(one, me)
            return one, False
        self._note(con, root, one, serial, label, disk)
        self.register.saw(one, me)
        try:
            hidden.begin(con, root, one, serial)
            sign(root, one)
            self._write(con, root, one, me)
            if self.goes_on() and backup.close_names(con, root):
                log.info("The names of a copy are closed now")
        except OSError as error:  # it may not let write, and then it is only known by its number
            if one not in self._told:
                log.info("Nothing can be written in a disk: %s", error)
                self._told[one] = (0, None, ""), time.monotonic()
        return one, adopted

    def _recognise(self, info: dict | None, serial: str) -> tuple[str, str]:
        """Return the id of a disk and, if it is a whole copy of another one, the one of that."""
        by_serial = next((one.id for one in self.register.every() if one.serial == serial), "")
        if not info:
            return by_serial or hidden.new_id(), ""
        if info.get("serial") == serial:
            return info["id"], ""
        return by_serial or hidden.new_id(), info["id"]

    def _learn(self, con: sqlite3.Connection, root: Path, written: str, one: str) -> None:
        """Take all that is written in a disk that has just come."""
        told = hidden.read(con, root / hidden.FOLDER / hidden.PHOTOS)
        if isinstance(told, dict) and told.get("id") == written:
            self.register.hear(told | {"id": one})
        hidden.learn(con, root, self._stock, lambda: True)
        for message in hidden.list_news(con, root, db.library(con) or "first"):
            self._hear(con, message)

    def _hear(self, con: sqlite3.Connection, message: dict) -> None:
        """Take what another computer left in a disk."""
        computer, at = str(message["from"]), min(float(message["at"]), time.time())
        pair = self._sharing.pairs().get(computer)
        if not pair:
            return
        vault.add(con, message.get("keys", {}))
        for told in message.get("disks", ()):
            self.register.hear(told)
        if message.get("names") and sync.is_on(con):
            try:
                sync.read_message(con, message["names"], computer=computer)
            except sync.SyncError as error:
                log.info("Some names of a disk were not taken: %s", error)
        if at > self.register.heard_at(computer):
            self._sharing.keep_stock(con, computer, pair["name"], message["held"])
            self.register.note_heard(computer, at)
        log.info("A disk brought what another computer knew")

    def _adopt(self, con: sqlite3.Connection, root: Path, disk: str) -> bool:
        """Use the folders of a disk of the house that comes here for the first time."""
        found = next((one for one in self.register.every() if one.id == disk), None)
        used = {path for (path,) in con.execute("SELECT path FROM folders")}
        left = db.read_setting(con, LEFT, {}).get(disk, [])
        new = False
        for folder in found.folders if found else ():
            path = root / folder
            if folder in left or str(path) in used or not is_folder(path):
                continue
            try:
                add_folder(con, path)
                new = True
            except ValueError as error:
                log.info("A folder of a disk is not used: %s", error)
        return new

    def _note(
        self, con: sqlite3.Connection, root: Path, one: str, serial: str, label: str,
        disk: External | None,
    ) -> None:  # fmt: skip
        """Write down what there is in a disk now."""
        paths = {i: Path(path) for i, path in con.execute("SELECT id, path FROM folders")}
        inside = {
            i: path.relative_to(root).as_posix()
            for i, path in paths.items() if path.is_relative_to(root)
        }  # fmt: skip
        used = [folder for folder in (disk.folders if disk else ()) if folder in inside]
        alone = set(db.read_setting(con, sync.PRIVATE, []))
        marks = ",".join(map(str, used))
        copy = backup.find_copy(root)
        mark = (
            label, used, sorted(inside.items()), sorted(alone), is_folder(root / OURS),
            con.execute("SELECT COUNT(*), TOTAL(id), TOTAL(state), COUNT(photo_id) FROM files"
                        f" WHERE folder_id IN ({marks})").fetchone(),
            copy and (copy / backup.LIST).exists() and (copy / backup.LIST).stat().st_mtime,
            next((d.version for d in self.register.every() if d.id == one), 0),
        )  # fmt: skip
        if self._noted.get(one) == mark:
            return
        before = next((d for d in self.register.every() if d.id == one), None)
        mine = {inside[folder] for folder in used}
        self._leave(con, one, mine, set(inside.values()) - mine)
        private = sync.find_private(con)[0] if sync.is_on(con) else set()
        there, files = set(), []  # 'there' are those that this computer has not looked at yet
        for folder in used:
            if folder in alone:
                continue
            rows = con.execute(
                "SELECT p.hash, f.path, f.size FROM files f LEFT JOIN photos p ON p.id = f.photo_id"
                f" WHERE f.folder_id = ? AND f.state NOT IN ({db.MISSING}, {db.HOUSE})", (folder,),
            )  # fmt: skip
            for digest, name, size in rows:
                path = PurePosixPath(inside[folder], name).as_posix()
                if not digest:
                    there.add(path)
                elif digest.hex() not in private:
                    files.append((digest, path, size))
        # What this computer does not use is as it was, if it is still there
        others = {
            folder for folder in (before.folders if before else ())
            if folder not in mine and is_folder(root / folder)
            and not self._has_just_left(one, folder)
        }  # fmt: skip
        ours = {inside[folder] for folder in used if folder not in alone}
        known = {path for _, path, _ in files}
        files += [
            file for file in (self.register.files_of(one) if before else ())
            if file[1] not in known and (file[1] in there or (
                any(register.is_under(file[1], folder) for folder in others)
                and not any(register.is_under(file[1], folder) for folder in mine)
                and not file[1].startswith(f"{backup.FOLDER}/")))
        ]  # fmt: skip
        files += [file for file in backup.list_copied(root) if file[0].hex() not in private]
        uses = ["photos"] * bool(ours | others) + ["copy"] * (copy is not None)
        uses += ["tv"] * is_folder(root / OURS)
        self._mine[one] = mine
        self.register.note(
            one, serial, label, uses, sorted(ours | others), files, db.library(con) or "first"
        )
        version = self.register.marks()[one][0]
        self._noted[one] = (*mark[:-1], version)
        called = db.read_setting(con, externals.NAMED, {}).get(serial)
        if called and one not in register.names(con):  # before, each computer had its own name
            register.decide(con, one, called)

    def _has_just_left(self, disk: str, folder: str) -> bool:
        """Tell whether the user stopped using a folder in this computer, which had it."""
        return folder in self._mine.get(disk, ())

    def _leave(self, con: sqlite3.Connection, disk: str, used: set[str], known: set[str]) -> None:
        """Remember what the user does not want to see here, whatever letter the disk has."""
        left = db.read_setting(con, LEFT, {})
        now = sorted((set(left.get(disk, [])) | known) - used)
        if now != left.get(disk, []):
            with con:
                con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                            (LEFT, json.dumps(left | {disk: now})))  # fmt: skip

    def _write(self, con: sqlite3.Connection, root: Path, one: str, me: str) -> None:
        """Write in a disk what has changed since the last time."""
        (version, news, key), at = self._told.get(one, ((0, None, ""), 0.0))
        now, house = self.register.marks()[one][0], vault.current(con)[0]
        if (now, house) != (version, key):
            hidden.write(con, root / hidden.FOLDER / hidden.PHOTOS, self.register.tell(one))
            self._told[one] = (now, news, house), at
        if at and time.monotonic() - at < WRITE_EVERY:
            return
        mark = self._sharing.mark_disks(con), house
        if news == mark:
            self._told[one] = (now, news, house), time.monotonic()
            return
        first = [digest.hex() for digest, _, _ in self.register.files_of(one)]
        added = hidden.teach(con, root, self._stock, first, pack, self.goes_on)
        hidden.write(con, root / hidden.FOLDER / hidden.NEWS / f"{me}.bin", {
            "from": me, "at": time.time(), "held": self._sharing.tell_stock(con),
            "names": sync.write_message(con) if sync.is_on(con) else None,
            "disks": [self.register.tell(other.id) for other in self.register.every()],
            "keys": vault.read(con),
        })  # fmt: skip
        self._told[one] = (now, mark, house), time.monotonic()
        log.info("A disk is up to date: it learnt %d photos", added)

    @staticmethod
    def _find_folders(disks: list[External]) -> dict[int, str]:
        """Return in which disk each folder of this computer is, also of those that are not here."""
        return {folder: disk.uid for disk in disks if disk.uid for folder in disk.folders}

    # What the user or the television say of them

    def saw_in_television(self, ip: str, disk: str) -> None:
        """Remember that a television has a disk of the house."""
        con = db.connect(self._database)
        try:
            some = [one["name"] for one in televisions.list_known(con) if one["ip"] == ip]
        finally:
            con.close()
        self.register.saw(disk, TELEVISION + (some[0] if some else ""))

    def say_where(self, disk: External) -> str:
        """Say where a disk is, or where it was."""
        if disk.here:
            return "Conectado aquí"
        if computer := self._sharing.computer_with(disk.uid):
            return f"Conectado en {self._sharing.pairs()[computer]['name']}"
        place, now = disk.where, time.time() - disk.at
        if place.startswith(TELEVISION):
            name = place.removeprefix(TELEVISION)
            television = f"la tele {name}" if name else "la tele"
            if now < STAYS:
                return f"En {television}"
            return f"Visto {say_when(disk.at)} en {television}"
        if not disk.at:
            return "No está conectado"
        name = self._sharing.pairs().get(place, {}).get("name", "")
        where = f" en {name}" if name else " aquí" if place in ("", self._me()) else ""
        return f"Visto {say_when(disk.at)}{where}"

    def _me(self) -> str:
        con = db.join(self._database)
        try:
            return db.library(con) or "first"
        finally:
            con.close()

    def forget(self, con: sqlite3.Connection, disk: External) -> None:
        """Take a disk out of the house, until somebody plugs it in again."""
        if disk.uid:
            register.decide(con, disk.uid, gone=time.time())
        for folder in disk.folders:
            remove_folder(con, folder)
        externals.forget(con, disk.id)
        self._sharing.show_disks(con)

    def take_over(self, root: Path) -> None:
        """Make a disk of another house one of this one. Its photos are not touched."""
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(root / hidden.FOLDER)
        self.strangers.pop(str(root), None)
