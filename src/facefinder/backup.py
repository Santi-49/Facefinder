"""Copy the photos of the user, and what is known of them, to another disk, and bring them back.

Everything is in one folder of its own, with the same folders inside as the original, so that it can
be used without this program. Nothing in it is ever deleted or replaced, and nothing out of it is
touched.
"""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path, PurePosixPath
from uuid import uuid4

from . import config, db, move, sync
from .folders import clean_name, is_theirs
from .index import SKIPPED, list_files
from .nearby import computer_name

log = logging.getLogger(__name__)

FOLDER = "Copia de Facefinder"
SKIPPED.add(FOLDER)  # it is not looked at, although it is in a disk with photos
PHOTOS = "Fotos"
NAMES = "Nombres y caras"
LIST = "lista.json"
README = "LEEME.txt"
BACK = "Fotos recuperadas"
FREE = 200_000_000  # bytes left without using
PIECE = 1 << 20
SAMPLE = 1 << 16  # bytes compared at the beginning, the middle and the end
NOTED = 50  # photos copied each time that the list is written
# What is only of this computer: how the others know it, and its own numbers
OURS = ("pairs", "introduced", "parted", "nearby", "computer", "library", "backup", "tv_new")

Going = Callable[[int], None]  # it is told the bytes copied, and raises an error to stop


class BackupError(Exception):
    """Something that the user has to know."""


@dataclass
class Item:
    """A photo that is missing in the copy."""

    source: Path
    target: str  # relative to the folder of the photos
    size: int


@dataclass
class Plan:
    """What there is in a copy, and what is missing."""

    folder: Path
    missing: list[Item] = field(default_factory=list)
    there: int = 0
    outside: dict[str, str] = field(default_factory=dict)  # already in the disk, out of the copy
    only_here: int = 0  # of those, the ones that this program uses: there is no other copy
    away: int = 0  # their disk is not connected
    needed: int = 0  # bytes
    free: int = 0
    roots: dict[str, str] = field(default_factory=dict)  # what each folder is called in the copy

    @property
    def fits(self) -> bool:
        return self.needed + FREE <= self.free


@dataclass
class _File:
    root: str
    path: str
    size: int
    mtime: int
    hash: str  # empty if it is not known, or has changed


def _long(path: Path) -> Path:
    """Let Windows use a path of more than 260 letters."""
    if sys.platform == "win32" and len(str(path)) > 240 and path.drive.endswith(":"):
        return Path("\\\\?\\" + str(path))
    return path


def _same(one: Path, other: Path) -> bool:
    """Tell whether two files are equal, by their size and three pieces of them."""
    try:
        size = one.stat().st_size
        if size != other.stat().st_size:
            return False
        with one.open("rb") as first, other.open("rb") as second:
            for place in (0, max(0, size // 2), max(0, size - SAMPLE)):
                first.seek(place)
                second.seek(place)
                if first.read(SAMPLE) != second.read(SAMPLE):
                    return False
    except OSError:
        return False
    return True


def _read_list(folder: Path) -> dict:
    """Return what is known of a copy. Without it, the files are compared again."""
    empty = {"roots": {}, "files": {}, "outside": {}}
    try:
        found = json.loads((folder / LIST).read_text("utf-8"))
        return empty | {key: value for key, value in found.items() if isinstance(value, dict)}
    except (OSError, ValueError, AttributeError):
        return empty


def _write_list(folder: Path, listed: dict) -> None:
    partial = folder / f"{LIST}.part"
    partial.write_text(json.dumps(listed, ensure_ascii=False), "utf-8")
    partial.replace(folder / LIST)


def _find_files(
    con: sqlite3.Connection, folders: Iterable[int] | None, photos: Iterable[int] | None
) -> list[list[_File]]:
    """Return the files in use, those equal together. With some photos, also those almost equal."""
    rows = con.execute(
        """SELECT d.path, f.path, COALESCE(f.size, 0), COALESCE(f.mtime, 0), f.photo_id,
                  CASE WHEN f.state = :done THEN p.hash END
           FROM files f JOIN folders d ON d.id = f.folder_id AND d.active
           JOIN photos p ON p.id = f.photo_id
           WHERE f.state != :missing
             AND (:folders IS NULL OR d.id IN (SELECT value FROM json_each(:folders)))
             AND (:photos IS NULL OR p.id IN (SELECT value FROM json_each(:photos))
                  OR p.stack IN (SELECT stack FROM photos
                                 WHERE id IN (SELECT value FROM json_each(:photos))))
           ORDER BY f.id""",
        {
            "done": db.DONE,
            "missing": db.MISSING,
            "folders": None if folders is None else json.dumps(list(folders)),
            "photos": None if photos is None else json.dumps(list(photos)),
        },
    )
    groups: dict[object, list[_File]] = defaultdict(list)
    for order, (root, path, size, mtime, photo, digest) in enumerate(rows):
        key = photo if digest else (order,)
        groups[key].append(_File(root, path, size, mtime, digest.hex() if digest else ""))
    return list(groups.values())


def _name_root(root: str, roots: dict[str, str]) -> str:
    """Return what a folder is called in the copy, always the same."""
    if root not in roots:
        # Windows paths must be understood in any system, hence the split by hand
        last = root.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        name, used = clean_name(last), {other.casefold() for other in roots.values()}
        tries = (name if n == 1 else f"{name} ({n})" for n in count(1))
        roots[root] = next(one for one in tries if one.casefold() not in used)
    return roots[root]


def check_place(con: sqlite3.Connection, place: Path) -> Path:
    """Return the folder of the copy in a place, or complain if it cannot be there."""
    if place.name == FOLDER:
        place = place.parent
    if not place.is_dir():
        raise BackupError("No encuentro ese disco. Comprueba que está conectado.")
    # In a disk with photos it has a folder of its own, but never among the albums
    if is_theirs(con, place) and not place.is_mount():
        raise BackupError(
            "Esa carpeta es de tus fotos, y ahí no se escribe nada. Elige el disco entero u otra"
            " carpeta."
        )
    folder = place / FOLDER
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise BackupError(f"Ahí ya hay algo llamado «{FOLDER}» que no es una copia.")
    return folder


def look(
    con: sqlite3.Connection,
    place: Path,
    folders: Iterable[int] | None = None,
    photos: Iterable[int] | None = None,
    whole: bool = False,
) -> Plan:
    """See what is missing in a place, without writing anything.

    What is already anywhere in it is not copied again, unless a whole copy is wanted.
    """
    folder = check_place(con, place)
    place = folder.parent
    listed = _read_list(folder)
    plan = Plan(folder, roots=dict(listed["roots"]))
    copied = list_files(folder / PHOTOS)[0] if (folder / PHOTOS).is_dir() else {}
    there = {path.casefold(): (path, size) for path, (size, _) in copied.items()}
    known = {
        entry[2]: path
        for path, entry in listed["files"].items()
        if entry[2] and there.get(path.casefold(), ("", -1))[1] == entry[0]
    }
    around: dict[int, list[Path]] = defaultdict(list)
    if not whole:
        for path, (size, _) in list_files(place)[0].items():
            around[size].append(place / path)
    connected: dict[str, bool] = {}
    groups = _find_files(con, folders, photos)
    if whole:
        groups = [[file] for group in groups for file in group]

    def is_copied(file: _File, target: str) -> bool:
        """Tell whether what has that name in the copy is this file."""
        path, size = there[target.casefold()]
        if size != file.size:
            return False
        if (entry := listed["files"].get(path)) and entry[:2] == [file.size, file.mtime]:
            return True
        return _same(Path(file.root, file.path), folder / PHOTOS / path)

    for group in groups:
        if not whole and group[0].hash in known:
            plan.there += 1
            continue
        for file in group:
            if file.root not in connected:
                connected[file.root] = Path(file.root).is_dir()
        file = next((file for file in group if connected[file.root]), None)
        if file is None:
            plan.away += 1
            continue
        source = Path(file.root, file.path)
        first = PurePosixPath(_name_root(file.root, plan.roots), file.path)
        for number in count(1):
            target = first if number == 1 else first.with_stem(f"{first.stem} ({number})")
            target = target.as_posix()
            if target.casefold() not in there or is_copied(file, target):
                break
        if target.casefold() in there:
            plan.there += 1
            continue
        near = around.get(file.size, [])
        ours = [Path(other.root, other.path) for other in group]
        if found := next((path for path in near if path in ours), None):
            plan.only_here += all(path in near for path in ours if path.exists())
        else:
            found = next((path for path in near if _same(source, path)), None)
        if found:
            plan.outside[target] = found.relative_to(place).as_posix()
            continue
        there[target.casefold()] = target, -1  # nobody else can have that name
        plan.missing.append(Item(source, target, file.size))
        plan.needed += file.size
    plan.free = shutil.disk_usage(place).free
    return plan


def fill(plan: Plan, con: sqlite3.Connection, going: Going = lambda size: None) -> int:
    """Copy what is missing. It can be cut at any moment. Return how many could not be read."""
    folder, place = plan.folder, plan.folder.parent
    listed = _read_list(folder)
    listed["roots"] |= plan.roots
    listed["outside"] |= plan.outside
    failed = 0
    try:
        (folder / PHOTOS).mkdir(parents=True, exist_ok=True)
        _explain(folder)
        _write_list(folder, listed)
        _copy_names(con, folder)
        for number, item in enumerate(plan.missing, 1):
            if shutil.disk_usage(place).free < item.size + FREE:
                left = len(plan.missing) - number + 1
                raise BackupError(
                    f"El disco se ha llenado. Faltan {left} fotos o vídeos por copiar."
                )
            try:
                stat, digest = _copy(item.source, folder / PHOTOS / item.target, going)
                listed["files"][item.target] = [stat.st_size, int(stat.st_mtime), digest]
                listed["outside"].pop(item.target, None)
            except OSError as error:
                if not folder.is_dir():
                    raise
                log.warning("Not copied to the backup: %s, %s", item.source, error)
                failed += 1
            if number % NOTED == 0:
                _write_list(folder, listed)
    except OSError as error:
        log.warning("The backup was cut: %s", error)
        if folder.is_dir():
            raise BackupError("No se puede escribir en ese disco. Prueba con otro.") from error
        raise BackupError(
            "El disco se ha desconectado. Conéctalo y vuelve a empezar: sigue por donde iba."
        ) from error
    finally:
        if folder.is_dir():
            _write_list(folder, listed)
    return failed


def _copy(source: Path, target: Path, going: Going) -> tuple[os.stat_result, str]:
    """Copy a file without ever leaving half of it, nor replacing another."""
    target = _long(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{target.name}.part")
    digest = hashlib.sha256()
    try:
        stat = source.stat()
        with source.open("rb") as old, partial.open("wb") as new:
            while piece := old.read(PIECE):
                new.write(piece)
                digest.update(piece)
                going(len(piece))
            new.flush()
            os.fsync(new.fileno())  # the disk may be unplugged at once
        os.utime(partial, (stat.st_atime, stat.st_mtime))
        if target.exists():
            raise FileExistsError(target)
        partial.rename(target)
    finally:
        partial.unlink(missing_ok=True)
    return stat, digest.hexdigest()


def _explain(folder: Path) -> None:
    """Leave written what this is, for whoever finds it without the program."""
    (folder / README).write_text(
        "Copia de seguridad hecha con Facefinder.\n\n"
        f"- «{PHOTOS}»: las fotos y los vídeos originales, en sus mismas carpetas.\n"
        f"- «{NAMES}»: quién sale en cada una. No tiene contraseña.\n\n"
        "Para recuperarlo todo, instala Facefinder y elige «Recuperar una copia».\n"
        "Las fotos también se pueden abrir y copiar sin él.\n",
        "utf-8",
    )


def _copy_names(con: sqlite3.Connection, folder: Path) -> None:
    """Copy the names, the faces and all that the user decided, without the keys of this one."""
    target = folder / NAMES / f"{clean_name(computer_name(con))}.db"
    target.parent.mkdir(exist_ok=True)
    partial = target.with_suffix(".part")
    partial.unlink(missing_ok=True)
    copy = sqlite3.connect(partial)
    try:
        con.backup(copy)
        copy.execute("PRAGMA journal_mode = DELETE")
        sync.turn_off(copy)
        with copy:
            copy.executemany("DELETE FROM settings WHERE key = ?", [(key,) for key in OURS])
        copy.execute("VACUUM")  # so that nothing is left of what was removed
    finally:
        copy.close()
    partial.replace(target)


def find_copy(place: Path) -> Path | None:
    """Return the folder of the copy that there is in a place, if any."""
    folder = place if place.name == FOLDER else place / FOLDER
    return folder if (folder / PHOTOS).is_dir() else None


@dataclass
class Return:
    """What is going to be brought back from a copy."""

    folder: Path
    target: Path
    files: list[tuple[Path, str]]  # each file, and where it goes
    needed: int = 0
    lost: int = 0  # they were out of the copy, and are no longer there


def _all_of(folder: Path) -> Iterator[tuple[Path, str]]:
    for path in sorted(list_files(folder / PHOTOS)[0]):
        yield folder / PHOTOS / path, path
    for target, path in _read_list(folder)["outside"].items():
        yield folder.parent / path, target


def look_back(con: sqlite3.Connection, folder: Path, place: Path) -> Return:
    """See what would be brought back to a place, without writing anything."""
    if not place.is_dir():
        raise BackupError("Esa carpeta no existe.")
    target = place / BACK
    if is_theirs(con, target) or target.resolve().is_relative_to(folder.resolve()):
        raise BackupError("Ahí ya hay fotos tuyas. Elige otra carpeta, por ejemplo Imágenes.")
    plan = Return(folder, target, [])
    for source, name in _all_of(folder):
        if not source.is_file():
            plan.lost += 1
        elif not _same(source, target / name):
            plan.files.append((source, name))
            plan.needed += source.stat().st_size
    if plan.needed + FREE > shutil.disk_usage(place).free:
        raise BackupError("Ahí no caben todas las fotos. Elige otro disco con más sitio.")
    return plan


def bring_back(plan: Return, con: sqlite3.Connection, going: Going = lambda size: None) -> bool:
    """Copy everything back. Return whether the names wait for the program to open again."""
    plan.target.mkdir(exist_ok=True)
    for source, name in plan.files:
        first = plan.target / name
        for number in count(1):
            place = first if number == 1 else first.with_stem(f"{first.stem} ({number})")
            if not place.exists() or _same(source, place):
                break
        if not place.exists():
            _copy(source, place, going)
    names = sorted((plan.folder / NAMES).glob("*.db"), key=lambda path: path.stat().st_mtime)
    if not names or not move.is_new(con):
        return False
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    partial = config.DATA_DIR / "faces-recovered.db"
    shutil.copyfile(names[-1], partial)
    roots = _read_list(plan.folder)["roots"]
    brought = db.connect(partial)
    try:
        with brought:
            for root, name in roots.items():
                if (plan.target / name).is_dir():
                    where = str((plan.target / name).resolve())
                    brought.execute("UPDATE folders SET path = ? WHERE path = ?", (where, root))
            # Its small copies are not here, and there may be those of another one
            brought.execute(
                "INSERT OR REPLACE INTO settings VALUES ('library', ?)", (uuid4().hex[:8],)
            )
        brought.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        brought.execute("PRAGMA journal_mode = DELETE")
    finally:
        brought.close()
    partial.replace(config.DATA_DIR / move.BROUGHT)
    return True
