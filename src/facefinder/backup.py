"""Copy the photos of the user, and what is known of them, to another disk, and bring them back.

Everything is in one folder of its own, with the same folders inside as the original, so that it can
be used without this program. Nothing in it is ever deleted: what is repaired is put aside. And
nothing out of it is touched.
"""

import contextlib
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Container, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from itertools import count
from pathlib import Path, PurePosixPath
from uuid import uuid4

from . import cloud, config, db, move, sync, vault
from .drives import hide, is_file, is_folder, is_there, settle
from .folders import clean_name, is_theirs
from .index import EXTENSIONS, SKIPPED, list_files
from .nearby import computer_name
from .rhythm import FIRST, LEVELS, Rhythm

log = logging.getLogger(__name__)

FOLDER = "Copia de Facefinder"
SKIPPED.add(FOLDER)  # it is not looked at, although it is in a disk with photos
PHOTOS = "Fotos"
NAMES = "Nombres y caras"
LIST = "lista.json"
README = "LEEME.txt"
RELEASE = "https://github.com/Santi-49/Facefinder/releases/latest"
BACK = "Fotos recuperadas"
ASIDE = "Apartadas"  # what was damaged or changed in the copy, once the good one is put back
STEP = "Guardando los nombres y las caras"
FREE = 200_000_000  # bytes left without using
PIECE = 1 << 20
SAMPLE = 1 << 16  # bytes compared at the beginning, the middle and the end
NOTE_MOVES = 500  # photos renamed each time that the list is written
NOTED = 15  # seconds between two times that the list is written, which is all of it
LOOK_EVERY = 1  # seconds that it waits at most for a photo before seeing how it goes
# What is only of this computer: how the others know it, and its own numbers
OURS = (
    "pairs",
    "introduced",
    "parted",
    "nearby",
    "computer",
    "library",
    "backup",
    "backup_left",
    "tv_new",
    "house_keys",
    "copies_closed",
    "house_disks",
    "disks_left",
)

HALVES = ".part", ".new"  # how a photo ends while it is not whole
LOOKED = 200  # photos looked at each time that it is told how it goes

Tell = Callable[..., None]  # it is told what is done, if it is not to copy photos, and how far
Going = Callable[[int], None]  # it is told the bytes copied, and raises an error to stop


class BackupError(Exception):
    """Something that the user has to know."""


@dataclass
class Item:
    """A photo that is missing in the copy."""

    source: Path
    target: str  # relative to the folder of the photos
    size: int
    photo: int = 0  # if it has to be brought from another computer of the house: which one


@dataclass
class Plan:
    """What there is in a copy, and what is missing."""

    folder: Path
    missing: list[Item] = field(default_factory=list)
    there: int = 0
    outside: dict[str, str] = field(default_factory=dict)  # already in the disk, out of the copy
    dates: dict[str, int] = field(default_factory=dict)  # of those, when they were compared
    only_here: int = 0  # of those, the ones that this program uses: there is no other copy
    away: int = 0  # their disk is not connected
    needed: int = 0  # bytes
    free: int = 0
    roots: dict[str, str] = field(default_factory=dict)  # what each folder is called in the copy
    had: int = 0  # bytes that are already there
    copied: int = 0  # photos of the missing ones that are there now, while it copies
    moves: dict[str, str] = field(default_factory=dict)  # those that have another name now
    now: list[str] = field(default_factory=list)  # and those that it is copying
    noted: dict[str, list] = field(default_factory=dict)  # copied, but it was cut before the list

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
    photo: int = 0
    is_away: bool = False  # it has to be brought from another computer of the house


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
    names = ("roots", "files", "outside", "dates", "ignored", "rhythm")
    empty: dict[str, dict] = {name: {} for name in names}
    try:
        found = json.loads((folder / LIST).read_text("utf-8"))
        return empty | {key: value for key, value in found.items() if isinstance(value, dict)}
    except (OSError, ValueError, AttributeError):
        return empty


def _write_list(folder: Path, listed: dict) -> None:
    partial = folder / f"{LIST}.part"
    with partial.open("w", encoding="utf-8") as new:
        new.write(json.dumps(listed, ensure_ascii=False))
        new.flush()
        os.fsync(new.fileno())  # else, without power, it may be left empty
    partial.replace(folder / LIST)
    hide(folder / LIST)


def _find_files(
    con: sqlite3.Connection, folders: Iterable[int] | None, photos: Iterable[int] | None
) -> list[list[_File]]:
    """Return the files in use, those equal together. With some photos, also those almost equal."""
    rows = con.execute(
        f"""SELECT d.path, f.path, COALESCE(f.size, 0), COALESCE(f.mtime, 0), f.photo_id,
                  CASE WHEN f.state IN (:done, :house) OR f.id IN (
                      SELECT file_id FROM concealed WHERE NOT changed) THEN p.hash END
           FROM files f JOIN folders d ON d.id = f.folder_id AND (
               d.active OR f.state = :house AND (:folders NOTNULL OR :photos NOTNULL))
           JOIN photos p ON p.id = f.photo_id
           WHERE {db.KEPT}
             AND (:folders IS NULL OR d.id IN (SELECT value FROM json_each(:folders)))
             AND (:photos IS NULL OR p.id IN (SELECT value FROM json_each(:photos))
                  OR p.stack IN (SELECT stack FROM photos
                                 WHERE id IN (SELECT value FROM json_each(:photos))))
           ORDER BY f.state = :house, f.id""",
        {
            "done": db.DONE,
            "house": db.HOUSE,
            "folders": None if folders is None else json.dumps(list(folders)),
            "photos": None if photos is None else json.dumps(list(photos)),
        },
    )
    groups: dict[object, list[_File]] = defaultdict(list)
    for order, (root, path, size, mtime, photo, digest) in enumerate(rows):
        key = photo if digest else (order,)
        groups[key].append(_File(root, path, size, mtime, digest.hex() if digest else "", photo))
    return list(groups.values())


def _name_root(root: str, roots: dict[str, str], called: str = "") -> str:
    """Return what a folder is called in the copy, always the same."""
    if root not in roots:
        # Windows paths must be understood in any system, hence the split by hand
        last = called or root.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        name, used = clean_name(last), {other.casefold() for other in roots.values()}
        tries = (name if n == 1 else f"{name} ({n})" for n in count(1))
        roots[root] = next(one for one in tries if one.casefold() not in used)
    return roots[root]


def _is_same(file: _File, other: Path) -> bool:
    """Tell whether a file of the disk is one of the photos, although it may not be here."""
    if not file.is_away:
        return _same(Path(file.root, file.path), other)
    try:
        return _digest(other, lambda size: None) == file.hash
    except OSError:
        return False


def _drive(path: Path) -> str:
    return path.drive.upper()  # nothing out of Windows


def _only_one(con: sqlite3.Connection, place: Path) -> Path:
    """Return where the copy of that disk is, if it has one: two would only be a mess."""
    drive = _drive(place)
    if not drive or find_copy(place):
        return place
    known = db.read_setting(con, "backup", {}).get("place", "")
    for other in (Path(place.anchor), Path(known) if known else None):
        if other and _drive(other) == drive and find_copy(other):
            return other
    return place


def check_place(con: sqlite3.Connection, place: Path) -> Path:
    """Return the folder of the copy in a place, or complain if it cannot be there."""
    if place.name == FOLDER:
        place = place.parent
    if not is_folder(place):
        raise BackupError("No encuentro ese disco. Comprueba que está conectado.")
    # In a disk with photos it has a folder of its own, but never among the albums
    if is_theirs(con, place) and not place.is_mount():
        raise BackupError(
            "Esa carpeta es de tus fotos, y ahí no se escribe nada. Elige el disco entero u otra"
            " carpeta."
        )
    folder = _only_one(con, place) / FOLDER
    if folder.is_symlink() or (folder.exists() and not is_folder(folder)):
        raise BackupError(f"Ahí ya hay algo llamado «{FOLDER}» que no es una copia.")
    return folder


def look(
    con: sqlite3.Connection,
    place: Path,
    folders: Iterable[int] | None = None,
    photos: Iterable[int] | None = None,
    whole: bool = False,
    near: Container[str] = (),
    going: Callable[[int, int], None] = lambda done, total: None,
) -> Plan:
    """See what is missing in a place, without writing anything.

    The folders can also be of other computers of the house: see cloud.py. Near are the photos
    that can be brought from them now, by their contents.
    What is already anywhere in it is not copied again, unless a whole copy is wanted. It is told
    how many photos have been looked at, and how many there are, and it can raise an error to stop.
    """
    folder = check_place(con, place)
    place = folder.parent
    listed = _read_list(folder)
    plan = Plan(folder, roots=dict(listed["roots"]))
    copied = list_files(folder / PHOTOS, whole=True)[0] if is_folder(folder / PHOTOS) else {}
    there = {path.casefold(): (path, size) for path, (size, _) in copied.items()}
    for path, state in listed["ignored"].items():  # the user does not want them back
        if state == MISSING and path in listed["files"]:
            there.setdefault(path.casefold(), (path, listed["files"][path][0]))
    known = {
        entry[2]: path
        for path, entry in listed["files"].items()
        if entry[2] and there.get(path.casefold(), ("", -1))[1] == entry[0]
    }
    around: dict[int, list[Path]] = defaultdict(list)
    named: dict[tuple[int, str], list[tuple[Path, int]]] = defaultdict(list)
    sizes: dict[str, int] = {}
    if not whole:
        for path, (size, mtime) in list_files(place)[0].items():
            one = place / path
            around[size].append(one)
            named[size, one.name.casefold()].append((one, mtime))
            sizes[path] = size
    connected: dict[str, bool] = {}
    names = db.read_setting(con, cloud.NAMES, {})
    groups = _find_files(con, folders, photos)
    if whole:
        groups = [[file] for group in groups for file in group]

    def is_copied(file: _File, target: str) -> bool:
        """Tell whether what has that name in the copy is this file."""
        path, size = there[target.casefold()]
        entry = listed["files"].get(path)
        if size != file.size:  # if it is this one but damaged, it is repaired and not repeated
            at = copied.get(path, (0, 0))[1]
            return bool(entry and file.hash and entry[2] == file.hash) and not _is_other_day(
                at, entry[1]
            )
        if file.is_away:  # it is too much to bring it only to compare
            return True
        if entry and entry[:2] == [file.size, file.mtime]:
            return True
        return _same(Path(file.root, file.path), folder / PHOTOS / path)

    def seems(file: _File, target: str) -> Path | None:
        """Return what seems to be this photo in the disk, without opening anything.

        With thousands of photos, opening all of them to compare took minutes.
        """
        before = listed["outside"].get(target, "")
        if before and sizes.get(before) == file.size:  # it was compared the last time
            if listed["dates"].get(target, file.mtime) == file.mtime:
                return place / before
            return place / before if _is_same(file, place / before) else None
        name = PurePosixPath(file.path).name.casefold()
        some = named.get((file.size, name), [])  # exFAT only knows the even seconds
        return next((path for path, mtime in some if abs(mtime - file.mtime) <= 2), None)

    local = {root: name for root, name in plan.roots.items() if is_folder(Path(root))}

    def has_moved(group: list[_File], path: str) -> str:
        """Return what a photo of the copy is called now in this computer, if it is not that.

        Only if it was in one of the folders of this computer, and is not there any more.
        """
        active = [file for file in group if local.get(file.root) and not file.is_away]
        called = [PurePosixPath(local[file.root], file.path).as_posix() for file in active]
        if path in called or path.split("/")[0] not in {local[file.root] for file in active}:
            return ""
        new = next((name for name in called if name.casefold() == path.casefold()), None)
        return new or next((name for name in called if name.casefold() not in there), "")

    for number, group in enumerate(groups):
        if number % LOOKED == 0:
            going(number, len(groups))
        if not whole and group[0].hash in known:
            plan.there += 1
            plan.had += group[0].size
            path = known[group[0].hash]
            if path in copied and (new := has_moved(group, path)):
                plan.moves[path] = new
                del there[path.casefold()]
                there[new.casefold()] = new, group[0].size
            continue
        for file in group:
            if file.root not in connected:
                connected[file.root] = is_folder(Path(file.root))
        file = next((file for file in group if connected[file.root]), None)
        if file is None and group[0].hash in near:  # also if its own disk is broken
            file = replace(group[0], is_away=True)
        if file is None:
            plan.away += 1
            continue
        source = Path(file.root, file.path)
        called = names.get(file.root, {}).get("name", "")
        first = PurePosixPath(_name_root(file.root, plan.roots, called), file.path)
        for tries in count(1):
            target = first if tries == 1 else first.with_stem(f"{first.stem} ({tries})")
            target = target.as_posix()
            if target.casefold() not in there or is_copied(file, target):
                break
        if target.casefold() in there:
            plan.there += 1
            plan.had += file.size
            path, size = there[target.casefold()]
            if path not in listed["files"] and size == file.size and not file.is_away:
                plan.noted[path] = [file.size, file.mtime, file.hash]
            continue
        alike = around.get(file.size, [])
        ours = [Path(other.root, other.path) for other in group]
        if found := next((path for path in alike if path in ours), None):
            plan.only_here += all(path in alike for path in ours if is_there(path))
        else:
            found = seems(file, target) or next(
                (path for path in alike if _is_same(file, path)), None
            )
        if found:
            plan.outside[target] = found.relative_to(place).as_posix()
            plan.dates[target] = file.mtime
            plan.had += file.size
            continue
        there[target.casefold()] = target, -1  # nobody else can have that name
        plan.missing.append(Item(source, target, file.size, file.photo if file.is_away else 0))
        plan.needed += file.size
    plan.free = shutil.disk_usage(place).free
    return plan


def fill(
    plan: Plan, con: sqlite3.Connection, going: Going = lambda size: None,
    bring: Callable[[str, int, Path], object] = lambda kind, photo, to: None,
    tell: Tell = lambda step, share=0: None,
    moved: Callable[[dict[str, str]], None] = lambda moves: None,
) -> int:  # fmt: skip
    """Copy what is missing. It can be cut at any moment. Return how many could not be read."""
    folder = plan.folder
    listed = _read_list(folder)
    listed["roots"] |= plan.roots
    listed["outside"] |= plan.outside
    listed["dates"] |= plan.dates
    # It was cut while it renamed: they are already there with the new name
    renamed = {entry[2] for entry in plan.noted.values() if entry[2]}
    listed["files"] = plan.noted | {
        path: entry
        for path, entry in listed["files"].items()
        if entry[2] not in renamed or path in plan.noted or is_there(_long(folder / PHOTOS / path))
    }
    failed = 0
    try:
        (folder / PHOTOS).mkdir(parents=True, exist_ok=True)
        _clear(folder / PHOTOS)
        _explain(folder)
        _write_list(folder, listed)
        if first := not _names_file(con, folder).exists():  # if it is cut, better with some names
            _copy_names(con, folder, going, tell)
            tell("")
        if plan.moves:
            moved(_move_all(plan, listed, going, tell))
            _write_list(folder, listed)
            tell("")
        failed = _copy_all(plan, listed, going, bring)
        if not first or plan.missing:
            _copy_names(con, folder, going, tell)
    except OSError as error:
        log.warning("The backup was cut: %s", error)
        if is_folder(folder):
            raise BackupError(
                "No se puede escribir en ese disco. Se vuelve a intentar solo, o prueba con otro."
            ) from error
        raise BackupError(
            "El disco se ha desconectado. Cuando lo conectes, la copia sigue sola."
        ) from error
    finally:
        if is_folder(folder):
            _write_list(folder, listed)
    return failed


def _clear(photos: Path) -> None:
    """Delete the halves that are left when the computer is switched off while it copies."""
    for place, _, names in os.walk(photos):
        for name in names:
            first, end = os.path.splitext(name)
            if end in HALVES and os.path.splitext(first)[1].lower() in EXTENSIONS:
                with contextlib.suppress(OSError):
                    _long(Path(place, name)).unlink()


def _move_all(plan: Plan, listed: dict, going: Going, tell: Tell) -> dict[str, str]:
    """Give to the photos of the copy the name that they have now in the computer.

    Return those that were moved, from the folder of the disk.
    """
    photos, done = plan.folder / PHOTOS, {}
    for number, (old, new) in enumerate(plan.moves.items()):
        if number % NOTE_MOVES == 0:
            _write_list(plan.folder, listed)
            tell("Renombrando las que has movido en el ordenador", number / len(plan.moves))
        going(0)
        source, target = _long(photos / old), _long(photos / new)
        try:
            if target.exists() and old.casefold() != new.casefold():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
        except OSError as error:
            if not is_folder(plan.folder):
                raise
            log.warning("Not renamed in the backup: %s, %s", old, error)
            continue
        if entry := listed["files"].pop(old, None):
            listed["files"][new] = entry
        done[f"{FOLDER}/{PHOTOS}/{old}"] = f"{FOLDER}/{PHOTOS}/{new}"
        with contextlib.suppress(OSError):  # the folders that are left empty
            for parent in list(PurePosixPath(old).parents)[:-1]:
                (photos / parent).rmdir()
    return done


def _copy_all(
    plan: Plan, listed: dict, going: Going, bring: Callable[[str, int, Path], object]
) -> int:
    """Copy what is missing, several at once if the disk goes better so. Return how many failed."""
    folder, place = plan.folder, plan.folder.parent
    rhythm = Rhythm(listed["rhythm"].get("at_once", FIRST))
    counting, bringing, stop = threading.Lock(), threading.Lock(), threading.Event()
    left = deque(plan.missing)
    copying: dict[Future, Item] = {}
    failed, noted = 0, time.monotonic()

    def went(size: int) -> None:
        if stop.is_set():
            raise KeyboardInterrupt
        with counting:
            rhythm.note(size)
            going(size)

    def copy(item: Item) -> tuple[os.stat_result, str]:
        target = folder / PHOTOS / item.target
        if not item.photo:
            return _copy(item.source, target, went)
        with bringing:  # the network has enough with one
            return _bring(item, target, went, bring)

    with ThreadPoolExecutor(LEVELS[-1]) as pool:
        try:
            while left or copying:
                while left and len(copying) < rhythm.level:
                    waiting = sum(item.size for item in copying.values())
                    if shutil.disk_usage(place).free < waiting + left[0].size + FREE:
                        if copying:  # what goes now may fail, and leave its room
                            break
                        raise BackupError(
                            f"El disco se ha llenado. Faltan {len(left)} fotos o vídeos por copiar."
                        )
                    item = left.popleft()
                    copying[pool.submit(copy, item)] = item
                plan.now = [item.source.name for item in copying.values()]
                for one in wait(copying, LOOK_EVERY, FIRST_COMPLETED).done:
                    item = copying.pop(one)
                    try:
                        stat, digest = one.result()
                    except OSError as error:
                        if not is_folder(folder):
                            raise
                        log.warning("Not copied to the backup: %s, %s", item.source, error)
                        failed += 1
                        continue
                    listed["files"][item.target] = [stat.st_size, int(stat.st_mtime), digest]
                    listed["outside"].pop(item.target, None)
                    plan.copied += 1
                    with counting:
                        rhythm.note(files=1)
                with counting:
                    rhythm.look()
                listed["rhythm"]["at_once"] = rhythm.best
                if time.monotonic() - noted > NOTED:
                    _write_list(folder, listed)
                    noted = time.monotonic()
        except BaseException:
            stop.set()  # the others leave what they are doing
            raise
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


def _bring(
    item: Item, target: Path, going: Going, bring: Callable[[str, int, Path], object]
) -> tuple[os.stat_result, str]:
    """Copy a photo of another computer, in the same way."""
    target = _long(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{target.name}.part")
    try:
        if bring("file", item.photo, partial) is None:
            raise FileNotFoundError(item.source)
        digest = _digest(partial, going)
        with partial.open("rb+") as new:
            os.fsync(new.fileno())
        if target.exists():
            raise FileExistsError(target)
        partial.rename(target)
    finally:
        partial.unlink(missing_ok=True)
    return target.stat(), digest


def _explain(folder: Path) -> None:
    """Leave written what this is, for whoever finds it without the program."""
    (folder / README).write_text(
        "COPIA DE SEGURIDAD DE FACEFINDER\n\n"
        "Aquí están tus fotos y vídeos, y quién sale en cada uno.\n\n"
        "PARA USARLA\n\n"
        "Abre Facefinder en el ordenador con este disco conectado, y entra en «Dispositivos».\n"
        "Desde ahí se pone al día, se revisa y se recupera.\n\n"
        f"Si no tienes Facefinder, descarga la última versión aquí:\n{RELEASE}\n\n"
        "En un ordenador nuevo, elige «Recuperar una copia de seguridad» al abrirlo.\n"
        "Las fotos también se pueden abrir y copiar sin Facefinder.\n\n"
        "QUÉ CONVIENE EVITAR\n\n"
        f"- Borrar fotos de «{PHOTOS}». Si la original sigue en tu ordenador, Facefinder la vuelve"
        " a copiar.\n  Si ya no está allí, se pierde para siempre.\n"
        "- Cambiar el nombre de las carpetas o de las fotos, moverlas o editarlas aquí. Hazlo en"
        " el\n  ordenador.\n"
        f"- Borrar «{LIST}» o «{NAMES}», que están ocultos. Sin ellos se pierde quién sale en cada"
        " foto.\n"
        "- Borrar la carpeta oculta «.facefinder» del disco. Con ella, los ordenadores de casa lo"
        " reconocen.\n"
        "- Desconectar el disco mientras copia. Si pasa, conéctalo y la copia sigue sola.\n"
        "- Tener las fotos solo aquí. Una copia es útil si también están en otro sitio.\n\n"
        "QUÉ HAY DENTRO\n\n"
        f"- «{PHOTOS}»: los originales, en sus mismas carpetas.\n"
        f"- «{NAMES}»: quién sale en cada una."
        " Va cifrado: solo lo abren tus ordenadores.\n"
        f"- «{ASIDE}»: las que estaban dañadas o cambiadas, si se ha arreglado alguna.\n",
        "utf-8",
    )


class LockedError(BackupError):
    """The names of the copy are closed, and the code is needed."""


def _names_file(con: sqlite3.Connection, folder: Path) -> Path:
    return folder / NAMES / f"{clean_name(computer_name(con))}.db"


def _copy_names(
    con: sqlite3.Connection, folder: Path, going: Going = lambda size: None,
    tell: Tell = lambda step, share=0: None,
) -> None:  # fmt: skip
    """Copy the names, the faces and all that the user decided, without the keys of this one."""
    target = _names_file(con, folder)
    target.parent.mkdir(exist_ok=True)
    partial = target.with_suffix(".part")
    partial.unlink(missing_ok=True)
    partial.with_name(f"{partial.name}-journal").unlink(missing_ok=True)
    pages, size = (
        con.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "page_size")
    )

    def look() -> int:
        """Say how much is written, and stop it if the user wants."""
        try:
            going(0)
            tell(STEP, min(1, partial.stat().st_size / (pages * size)) if partial.exists() else 0)
        except (KeyboardInterrupt, OSError):
            return 1
        return 0

    tell(STEP)
    # It is prepared in this computer, as an external disk takes minutes to do it
    near = Path(tempfile.gettempdir())
    if shutil.disk_usage(near).free < 2 * pages * size + FREE:
        near = target.parent
    with tempfile.TemporaryDirectory(prefix="facefinder-", dir=near) as room:
        copy = sqlite3.connect(Path(room, "names.db"))
        try:
            copy.execute("PRAGMA synchronous = OFF")
            con.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
            sync.turn_off(copy)
            with copy:
                copy.executemany("DELETE FROM settings WHERE key = ?", [(key,) for key in OURS])
            # So that nothing is left of what was removed
            copy.set_progress_handler(look, 200_000)
            whole = Path(room, "whole.db")
            copy.execute("VACUUM INTO ?", (str(whole),))
            vault.seal_file(con, whole, partial)
        except sqlite3.OperationalError as error:
            going(0)  # it was the user who stopped it
            raise OSError(str(error)) from error
        finally:
            copy.close()
    with partial.open("rb+") as new:
        os.fsync(new.fileno())
    partial.replace(target)
    hide(target.parent)


def close_names(con: sqlite3.Connection, place: Path) -> bool:
    """Close the names that this computer left in a copy before they were always closed."""
    folder = find_copy(place)
    path = _names_file(con, folder) if folder else None
    if not path or not path.exists() or vault.is_sealed(path):
        return False
    before, new = path.stat(), path.with_suffix(".closing")
    try:
        vault.seal_file(con, path, new)
        with new.open("rb+") as file:
            os.fsync(file.fileno())
        os.utime(new, ns=(before.st_atime_ns, before.st_mtime_ns))
        if path.stat().st_mtime_ns != before.st_mtime_ns:
            return False  # a copy has just written it again
        new.replace(path)
    finally:
        new.unlink(missing_ok=True)
    _explain(folder)
    return True


# To see whether the copy is still well, and to repair it

MISSING, DAMAGED, CHANGED = "missing", "damaged", "changed"


@dataclass
class Problem:
    """A photo of the copy that is not as it was left."""

    path: str  # relative to the folder of the photos
    kind: str
    state: str  # how it is now, to know later whether it is still the same
    sources: list[Path]  # where the same photo may be in this computer
    fixed: bool = False


@dataclass
class Check:
    """How a copy is."""

    folder: Path
    problems: list[Problem] = field(default_factory=list)
    seen: int = 0
    ignored: int = 0  # they are not well, but the user does not mind
    outside: int = 0  # they were out of the copy, in the same disk, and are no longer there
    names: list[str] = field(default_factory=list)  # the files with the names that are damaged

    def of(self, kind: str) -> list[Problem]:
        return [problem for problem in self.problems if problem.kind == kind]

    @property
    def fixable(self) -> list[Problem]:
        return [problem for problem in self.problems if problem.sources]


def _digest(path: Path, going: Going) -> str:
    digest = hashlib.sha256()
    with _long(path).open("rb") as file:
        while piece := file.read(PIECE):
            digest.update(piece)
            going(len(piece))
    return digest.hexdigest()


def _is_other_day(one: int, other: int) -> bool:
    """Tell whether a file was written again. Some disks change the date by whole hours."""
    apart = abs(one - other) % 3600
    return min(apart, 3600 - apart) > 2


def weigh(folder: Path) -> int:
    """Return how many bytes have to be read to check a copy."""
    return sum(size for size, _ in list_files(folder / PHOTOS, whole=True)[0].values())


def check(
    con: sqlite3.Connection, folder: Path, going: Going | None = None, again: bool = False
) -> Check:
    """Compare the copy with what was left in it. Nothing is written in the photos.

    Without 'going' it is quick, and only sees what is missing or has another size. With it, each
    photo is read whole, and those that were not in the list are noted. What the user ignored is
    only told again if it has changed since then.
    """
    listed = _read_list(folder)
    found = Check(folder)
    sources = _find_sources(con, listed)
    there = list_files(folder / PHOTOS, whole=True)[0] if is_folder(folder / PHOTOS) else {}
    if listed["files"] and not is_folder(folder):
        raise BackupError("El disco se ha desconectado. Conéctalo y vuelve a empezar.")
    for path, (size, modified, digest) in listed["files"].items():
        found.seen += 1
        now, at = there.get(path, (None, 0))
        kind, state = "", f"{now}:{at}"
        if now is None:
            kind = state = MISSING
        elif now != size:
            kind = CHANGED if _is_other_day(at, modified) else DAMAGED
        elif going and digest:
            try:
                same = _digest(folder / PHOTOS / path, going) == digest
            except OSError as error:
                if not is_folder(folder):
                    raise BackupError(
                        "El disco se ha desconectado. Conéctalo y vuelve a empezar."
                    ) from error
                log.warning("Damaged in the backup: %s, %s", path, error)
                same = False
            if not same:
                kind = CHANGED if _is_other_day(at, modified) else DAMAGED
        if not kind:
            continue
        if listed["ignored"].get(path) == state and not again:
            found.ignored += 1
            continue
        good = [*sources.get(digest, ()), *sources.get(path, ())] if digest else []
        good = [source for source in dict.fromkeys(good) if is_file(source)]
        found.problems.append(Problem(path, kind, state, good))
    found.outside = sum(not is_file(folder.parent / path) for path in listed["outside"].values())
    if going:
        for path in there.keys() - listed["files"].keys():  # the list was lost, so it begins again
            try:
                listed["files"][path] = [*there[path], _digest(folder / PHOTOS / path, going)]
                found.seen += 1
            except OSError as error:
                log.warning("Not read in the backup: %s, %s", path, error)
        if is_folder(folder):
            _write_list(folder, listed)
        for names in sorted((folder / NAMES).glob("*.db")):
            if not _is_sound(names, con):
                found.names.append(names.name)
    return found


def _find_sources(con: sqlite3.Connection, listed: dict) -> dict[str, list[Path]]:
    """Return where each photo is in this computer, by its contents and by its name there."""
    found: dict[str, list[Path]] = defaultdict(list)
    for group in _find_files(con, None, None):
        for file in group:
            path = Path(file.root, file.path)
            if file.hash:
                found[file.hash].append(path)
            if root := listed["roots"].get(file.root):
                found[PurePosixPath(root, file.path).as_posix()].append(path)
    return found


def _is_sound(path: Path, con: sqlite3.Connection) -> bool:
    """Tell whether a file with the names can be read whole."""
    if vault.is_sealed(path):
        if not vault.can_open(con, path):
            return True  # it is of another computer, which is the one that can tell
        with tempfile.TemporaryDirectory(prefix="facefinder-") as room:
            try:
                vault.unseal_file(con, path, Path(room, "names.db"))
            except (vault.VaultError, OSError):
                return False
            return _is_sound(Path(room, "names.db"), con)
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            return con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            con.close()
    except sqlite3.Error:
        return False


def repair(found: Check, con: sqlite3.Connection, going: Going = lambda size: None) -> int:
    """Put back the good photos, and set the others aside. Return how many could not be."""
    folder = found.folder
    listed = _read_list(folder)
    failed = 0
    try:
        for problem in found.problems:
            if _put_back(folder, problem, listed["files"][problem.path], going):
                listed["ignored"].pop(problem.path, None)
                problem.fixed = True
            else:
                failed += 1
        mine = _names_file(con, folder)
        if mine.name in found.names:
            aside = _aside(folder, f"{NAMES}/{mine.name}")
            mine.rename(aside)
            _copy_names(con, folder)
        failed += sum(name != mine.name for name in found.names)
    except OSError as error:
        log.warning("The backup could not be repaired: %s", error)
        raise BackupError(
            "No se puede escribir en ese disco. Comprueba que está conectado."
        ) from error
    finally:
        if is_folder(folder):
            _write_list(folder, listed)
    return failed


def mend(found: Check, con: sqlite3.Connection, going: Going = lambda size: None) -> int:
    """Repair what the disk has damaged, which needs no question. Return how many are well now."""
    some = [problem for problem in found.fixable if problem.kind == DAMAGED]
    names = [name for name in found.names if name == _names_file(con, found.folder).name]
    if not some and not names:
        return 0
    try:
        repair(Check(found.folder, some, names=names), con, going)
        found.names = [name for name in found.names if name not in names]
    except BackupError as error:  # they are told as the others
        log.warning("Not all could be repaired: %s", error)
    found.problems = [problem for problem in found.problems if not problem.fixed]
    return sum(problem.fixed for problem in some)


def _aside(folder: Path, path: str) -> Path:
    """Return a free place for something that is set aside."""
    first = _long(folder / ASIDE / path)
    first.parent.mkdir(parents=True, exist_ok=True)
    tries = (first if n == 1 else first.with_stem(f"{first.stem} ({n})") for n in count(1))
    return next(one for one in tries if not one.exists())


def _put_back(folder: Path, problem: Problem, entry: list, going: Going) -> bool:
    """Copy one photo again, and only then set aside the one there was."""
    target = _long(folder / PHOTOS / problem.path)
    new = target.with_name(f"{target.name}.new")
    for source in problem.sources:
        if shutil.disk_usage(folder).free < entry[0] + FREE:
            raise BackupError("No queda sitio en el disco para arreglarlas todas.")
        new.unlink(missing_ok=True)  # left when it was cut
        try:
            stat, digest = _copy(source, new, going)
        except OSError as error:
            if not is_folder(folder):
                raise
            log.warning("Not copied to the backup: %s, %s", source, error)
            continue
        if digest != entry[2]:  # the one of this computer is not the same any more
            new.unlink()
            continue
        if target.exists():
            target.rename(_aside(folder, problem.path))
        new.rename(target)
        entry[:2] = [stat.st_size, int(stat.st_mtime)]
        return True
    return False


def ignore(found: Check) -> None:
    """Do not tell these again while they stay as they are."""
    listed = _read_list(found.folder)
    listed["ignored"] |= {problem.path: problem.state for problem in found.problems}
    _write_list(found.folder, listed)


def find_copy(place: Path) -> Path | None:
    """Return the folder of the copy that there is in a place, if any."""
    folder = place if place.name == FOLDER else place / FOLDER
    return folder if is_folder(folder / PHOTOS) else None


def list_copied(place: Path) -> list[tuple[bytes, str, int]]:
    """Return the contents of each photo of a copy, where it is from the disk, and its size."""
    folder = find_copy(place)
    listed = _read_list(folder) if folder else {"files": {}, "ignored": {}}
    return [
        (bytes.fromhex(entry[2]), f"{FOLDER}/{PHOTOS}/{path}", entry[0])
        for path, entry in listed["files"].items()
        if entry[2] and path not in listed["ignored"]
    ]


def find_copied(con: sqlite3.Connection, place: Path) -> dict[int, Path]:
    """Return where each photo of this computer is in the copy that there is in a place.

    They are told by their contents, so the original may be in a disk that is not connected, and if
    not by their name. A photo may be known by what identifies it in another computer, where it has
    other labels inside, and a video by only some pieces of it.
    """
    folder = find_copy(place)
    if not folder:
        return {}
    listed = _read_list(folder)
    photos = {digest.hex(): photo for photo, digest in con.execute(
        "SELECT id, hash FROM photos WHERE hash NOTNULL")}  # fmt: skip
    found = {
        photos[entry[2]]: folder / PHOTOS / path
        for path, entry in listed["files"].items()
        if entry[2] in photos and path not in listed["ignored"]
    }
    for photo, root, path, size, mtime in con.execute(
        "SELECT f.photo_id, d.path, f.path, f.size, f.mtime"
        " FROM files f JOIN folders d ON d.id = f.folder_id"
    ):
        if photo in found or not (name := listed["roots"].get(root)):
            continue
        target = f"{name}/{path}"
        entry = listed["files"].get(target)
        if entry and entry[:2] == [size, mtime] and target not in listed["ignored"]:
            found[photo] = folder / PHOTOS / target
        elif there := listed["outside"].get(target):
            found[photo] = folder.parent / there
    return found


@dataclass
class Return:
    """What is going to be brought back from a copy."""

    folder: Path
    target: Path
    files: list[tuple[Path, str]]  # each file, and where it goes
    only_photos: bool = False  # without the names, as there is no key for them
    needed: int = 0
    lost: int = 0  # they were out of the copy, and are no longer there


def _all_of(folder: Path) -> Iterator[tuple[Path, str]]:
    for path in sorted(list_files(folder / PHOTOS, whole=True)[0]):
        yield folder / PHOTOS / path, path
    for target, path in _read_list(folder)["outside"].items():
        yield folder.parent / path, target


def _find_names(folder: Path) -> list[Path]:
    """Return the files with the names, the last one at the end."""
    return sorted((folder / NAMES).glob("*.db"), key=lambda path: path.stat().st_mtime)


def look_back(
    con: sqlite3.Connection, folder: Path, place: Path, only_photos: bool = False
) -> Return:
    """See what would be brought back to a place, without writing anything."""
    if not is_folder(place):
        raise BackupError("Esa carpeta no existe.")
    target = place / BACK
    if is_theirs(con, target) or settle(target).is_relative_to(settle(folder)):
        raise BackupError("Ahí ya hay fotos tuyas. Elige otra carpeta, por ejemplo Imágenes.")
    names = _find_names(folder)
    if names and move.is_new(con) and vault.is_sealed(names[-1]) and not only_photos:
        if not vault.can_open(con, names[-1]):
            raise LockedError("Los nombres de esta copia van cifrados.")
    plan = Return(folder, target, [], only_photos)
    for source, name in _all_of(folder):
        if not is_file(source):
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
    names = _find_names(plan.folder)
    if not names or plan.only_photos or not move.is_new(con):
        return False
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    partial = config.DATA_DIR / "faces-recovered.db"
    for end in ("", "-wal", "-shm", "-journal"):  # of one that was cut
        partial.with_name(partial.name + end).unlink(missing_ok=True)
    if vault.is_sealed(names[-1]):
        try:
            vault.unseal_file(con, names[-1], partial)
        except vault.VaultError as error:
            raise BackupError("Los nombres de la copia no se pueden abrir.") from error
    else:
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
            for key, value in con.execute(  # they are not in a copy, and here they may be known
                "SELECT key, value FROM settings WHERE key IN (?, ?)", (vault.KEYS, vault.CODE)
            ):
                brought.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
        brought.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        brought.execute("PRAGMA journal_mode = DELETE")
    finally:
        brought.close()
    partial.replace(config.DATA_DIR / move.BROUGHT)
    return True
