"""Leave the photos in a disk for the television, which shows them with the computer off.

See disk_page.py for what the user sees. It can be the disk with the photos of the user, so nothing
is ever written, changed or deleted outside a folder of its own: the only one that the app of the
television can use there.
"""

import contextlib
import ctypes
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from . import backup, db, sync
from .choice import Choice
from .db import MISSING, files_of, library
from .drives import hide, is_folder, is_there, settle
from .engine import decode
from .media import PREVIEW_SIDE, Media, shrink, to_jpeg
from .saver import Photo, Saver, find_for_disk, write_date
from .video import make_clip

log = logging.getLogger(__name__)

# Where Android lets the app write in a disk without asking for anything
OURS = Path("Android", "data", "es.facefinder.tv", "files", "Facefinder")
LIST = "list.json"
MARK = "facefinder.json"  # says that the folder is ours
COPY = re.compile(r"[0-9a-f]{24}\.(jpg|mp4)")
FILE = re.compile(r"photos/[0-9a-f]{2}/[0-9a-f]{24}\.(jpg|mp4)")  # as the list says it
HEAVY = 30_000_000  # bytes of a photo that would take long to open in a television
FREE = 500_000_000  # bytes that are always left in the disk
USUAL = {"jpg": 600_000, "mp4": 6_000_000}  # bytes of a copy, until some of them are made
AT_ONCE = max(1, min(4, (os.cpu_count() or 1) // 2))  # copies, as each uses some processors
LOOK_EVERY = 0.5  # seconds between two looks at whether the user wants to stop
GONE = "El disco se ha desconectado. Conéctalo y vuelve a empezar: sigue por donde iba."
USED = "disk"  # in the settings, once there is a disk


class DiskError(Exception):
    """What went wrong, told to the user."""


@dataclass
class Plan:
    """What is missing in the disk, and what is left over."""

    folder: Path
    wanted: dict[str, Photo]  # by the name of their copy
    missing: list[str]
    old: list[Path] = field(default_factory=list)
    needed: int = 0  # bytes, more or less
    free: int = 0
    left_out: int = 0  # how many had no room
    own: dict[str, str] = field(default_factory=dict)  # photos of the user already in the disk
    copied: dict[int, Path] = field(default_factory=dict)  # those of a backup in the same disk

    @property
    def fits(self) -> bool:
        """Whether everything that is missing has room."""
        return not self.missing or self.needed + FREE <= self.free


def name_copy(photo: Photo, digest: bytes, original: bool = False) -> str:
    """Name a copy after its contents, so that it is the same in any computer.

    With all its quality it has another name, as the one for the television may be there.
    """
    if photo.duration:  # always the piece that is shown
        return digest.hex()[:24] + ".mp4"
    text = hashlib.sha256(digest + b"original").hexdigest() if original else digest.hex()
    return text[:24] + ".jpg"


def _choose_from(con: sqlite3.Connection, folders: dict[str, dict]) -> set[int] | None:
    """Return the photos in the folders of this computer that were chosen, or None for all.

    For each computer: 'in', the folders by their id, and 'out', those inside that do not go.
    """
    ours = folders.get(library(con) or "first")
    if not ours:
        return None
    chosen, out = set(ours.get("in", [])), {}
    for one in ours.get("out", []):
        folder, _, path = one.partition("/")
        out.setdefault(int(folder), []).append(f"{path}/")
    outside = {folder: tuple(paths) for folder, paths in out.items()}
    return {
        photo
        for photo, folder, path in con.execute(
            "SELECT photo_id, folder_id, path FROM files WHERE state != ?", (MISSING,)
        )
        if folder in chosen and not path.startswith(outside.get(folder, ("\0",)))
    }


def list_wanted(
    saver: Saver,
    most: int | None = None,
    guests: list[int] | None = None,
    folders: dict[str, dict] | None = None,
    search: dict | None = None,
) -> dict[str, Photo]:
    """Return the photos for when there are no guests, and those of whoever can be one.

    How many, and who, are those that the user saved, unless others are said.
    """
    con = db.join(saver.database)
    try:
        hashes = dict(con.execute("SELECT id, hash FROM photos WHERE hash IS NOT NULL"))
        # The disk is of all the house: what is kept for this computer does not go there
        private = sync.find_private(con)[0] if sync.is_on(con) else set()
        there = _choose_from(con, saver.disk_folders if folders is None else folders)
        found = find_for_disk(con, saver.disk_search if search is None else search)
        hashes = {
            photo: one
            for photo, one in hashes.items()
            if one.hex() not in private
            and (there is None or photo in there)
            and (found is None or photo in found)
        }
    finally:
        con.close()

    original = saver.disk_original

    def name(photos: list[Photo]) -> dict[str, Photo]:
        return {name_copy(p, hashes[p.id], original): p for p in photos if p.id in hashes}

    guests = saver.disk_people if guests is None else guests
    now = most is not None  # it is being chosen
    usual = name(saver.usual_photos(now, search))
    theirs = name(saver.photos_of(guests)) if guests else {}
    named = theirs | usual
    most = saver.disk_most if most is None else most
    if not most or len(named) <= most:
        return named
    # The names have no order, so the first ones are of all the years, and always the same
    share = max(1, most // 2 // max(1, len(guests)))  # so that each guest has something to see
    seen: Counter = Counter()
    kept = set()
    for one in sorted(theirs):
        if len(kept) < most * 0.8 and any(seen[person] < share for person in theirs[one].who):
            kept.add(one)
            seen.update(theirs[one].who)
    kept |= set([one for one in sorted(usual) if one not in kept][: max(0, most - len(kept))])
    return {one: photo for one, photo in named.items() if one in kept}


def weigh(
    saver: Saver,
    most: int | None = None,
    guests: list[int] | None = None,
    folders: dict[str, dict] | None = None,
    search: dict | None = None,
) -> tuple[int, int, int]:
    """Return how many photos would go to the disk, and their bytes for a television and whole."""
    wanted = list_wanted(saver, most, guests, folders, search)
    con = db.join(saver.database)
    try:
        sizes = dict(con.execute("SELECT photo_id, MAX(size) FROM files GROUP BY photo_id"))
    finally:
        con.close()
    small = sum(USUAL["mp4" if photo.duration else "jpg"] for photo in wanted.values())
    whole = sum(
        USUAL["mp4"] if photo.duration else sizes.get(photo.id) or USUAL["jpg"]
        for photo in wanted.values()
    )
    return len(wanted), small, whole


def weigh_choice(saver: Saver, choice: Choice, most: int) -> tuple[int, int, int]:
    """The same with what is being chosen, that is not saved yet."""
    told = choice.write()
    return weigh(saver, most, None, told.pop("folders"), told | {"choice": 1})


def _fit(plan: Plan) -> None:
    """Leave for the disk only what has room, from all the years, as the names have no order."""
    room = max(0, plan.free - FREE)
    many = int(len(plan.missing) * room / plan.needed)
    out = sorted(plan.missing)[many:]
    plan.left_out = len(out)
    plan.missing = sorted(plan.missing)[:many]
    plan.wanted = {name: photo for name, photo in plan.wanted.items() if name not in set(out)}


def look(disk: Path, saver: Saver) -> Plan:
    """Say what would be done in a disk, without writing anything."""
    if not is_folder(disk):
        raise DiskError("Ese disco no está conectado.")
    if not disk.is_mount():  # the television would not find it, and it may be among the photos
        raise DiskError("Elige el disco entero, como E:\\, no una de sus carpetas.")
    folder = disk / OURS
    if settle(folder) != settle(disk) / OURS:  # a link to somewhere else
        raise DiskError(f"{folder} lleva a otro sitio. No se toca nada.")
    if folder.exists() and any(folder.iterdir()) and not _is_ours(folder):
        raise DiskError(f"En {folder} hay cosas que no son de Facefinder. No se toca nada.")
    wanted = list_wanted(saver)
    there = {
        path.name: path
        for path in folder.glob("photos/*/*")
        if COPY.fullmatch(path.name) and _is_whole(path)
    }
    copied = _find_copied(disk, saver)
    # A new television has not said yet whether it can, and there everything would be twice
    may = saver.reads_originals or bool(copied) and not saver.refuses_originals
    own = _find_own(disk, wanted, saver, copied) if may else {}
    missing = [name for name in wanted if name not in there and name not in own]
    missing += [
        name
        for name, photo in wanted.items()
        if photo.duration and name in there and saver.can_reshape(photo.id, there[name])
    ]
    listed = _read_list(folder)
    kept = {
        Path(one["file"]).name for one in merge(listed, describe(wanted, saver), saver)["photos"]
    }
    old = [there[name] for name in there if name in own or name not in wanted.keys() | kept]
    plan = Plan(folder, wanted, missing, old, own=own, copied=copied)
    kinds = dict(USUAL)
    if saver.disk_original and wanted:
        many, _, whole = weigh(saver)
        kinds["jpg"] = max(kinds["jpg"], int(whole / many))
    for kind, usual in kinds.items():
        sizes = [path.stat().st_size for name, path in there.items() if name.endswith(kind)][:500]
        each = sum(sizes) / len(sizes) if sizes else usual
        plan.needed += int(each * sum(name.endswith(kind) for name in missing))
    plan.free = shutil.disk_usage(disk).free
    return plan


def fill(
    plan: Plan,
    saver: Saver,
    media: Media,
    going: Callable[[int], None] = lambda done: None,
    tell: Callable[[str, float], None] = lambda step, share: None,
) -> int:
    """Copy what is missing. Return how many could not be read.

    It can be stopped, or the disk taken out, at any moment: what is there is whole, and the next
    time it goes on from there. The list goes last, so that it never talks about what is missing.
    """
    if not plan.fits and plan.old:  # what is not wanted any more leaves room
        write_list(plan, saver)
        _take_out(plan.old, tell)
        plan.old, plan.free = [], shutil.disk_usage(plan.folder).free
    if not plan.fits:
        _fit(plan)
        if not plan.wanted:
            raise DiskError("El disco está lleno. Haz sitio, o elige otro.")
    con, begun = db.join(saver.database), False
    try:
        _begin(plan.folder)
        begun = True
        _write_faces(plan.folder, saver, media)
        write_list(plan, saver)  # what the disk already has can be seen from now on
        # The videos go last, as they are what takes long
        plan.missing.sort(key=lambda name: bool(plan.wanted[name].duration))
        failed = _copy_all(plan, saver, media, going)
        write_list(plan, saver)
        with con:  # from now on, the television may ask for the new ones
            con.execute(
                "INSERT INTO settings VALUES (?, 2) ON CONFLICT(key) DO UPDATE SET value = 2"
                " WHERE CAST(value AS INTEGER) != 1",
                (USED,),
            )
        _take_out(plan.old, tell)  # after the list, which already does not name them
    except KeyboardInterrupt:
        write_list(plan, saver)  # the television can already use what there is
        raise
    except OSError as error:
        if begun and not _is_ours(plan.folder):
            raise DiskError(GONE) from error
        raise DiskError(f"No se puede escribir en el disco: {error.strerror or error}") from error
    finally:
        con.close()
    return failed


def _copy_all(plan: Plan, saver: Saver, media: Media, going: Callable[[int], None]) -> int:
    """Copy what is missing, some at once. Return how many could not be read."""
    cut = threading.Event()

    def copy(name: str) -> None:
        photo = plan.wanted[name]
        target, clip = _place(plan.folder, name), saver.clip_path(photo.id)
        if photo.duration and _is_whole(clip) and not saver.can_reshape(photo.id, clip):
            target.parent.mkdir(parents=True, exist_ok=True)
            _write(target, clip.read_bytes())  # it was already made to be seen from here
            return
        con = db.join(saver.database)  # one of its own, as each works in another thread
        try:
            spare = plan.copied.get(photo.id)
            _copy(con, media, photo, target, saver.disk_original, spare, lambda: not cut.is_set())
        finally:
            con.close()

    failed, left = 0, deque(plan.missing)
    copying: dict[Future, str] = {}
    with ThreadPoolExecutor(AT_ONCE) as pool:
        try:
            for number in range(len(plan.missing)):
                if number % 50 == 0 and shutil.disk_usage(plan.folder).free < FREE:
                    wait(copying)
                    write_list(plan, saver)
                    raise DiskError("El disco se ha llenado. Lo copiado hasta ahora vale.")
                while left and len(copying) < AT_ONCE:
                    name = left.popleft()
                    copying[pool.submit(copy, name)] = name
                while not (done := wait(copying, LOOK_EVERY, FIRST_COMPLETED).done):
                    going(0)  # a video takes long, and the user may want to stop
                one = next(iter(done))
                name = copying.pop(one)
                if error := one.exception():  # a damaged video fails in many ways
                    if not _is_ours(plan.folder):
                        raise DiskError(GONE) from error
                    log.warning("Not copied to the disk: %s, %s", plan.wanted[name].id, error)
                    failed += 1
                going(1)
        except BaseException:
            cut.set()  # the others leave what they are doing
            raise
    return failed


def _take_out(old: list[Path], tell: Callable[[str, float], None]) -> None:
    """Delete the copies that are not wanted any more. They are never originals."""
    for number, path in enumerate(old):
        if number % 20 == 0:
            tell("Quitando las que ya no salen en la tele", number / len(old))
        path.unlink(missing_ok=True)
    tell("", 0)


def _is_whole(copy: Path) -> bool:
    """Tell whether a copy is there. An empty one is from when the power was cut."""
    try:
        return copy.stat().st_size > 0
    except OSError:
        return False


def write_list(plan: Plan, saver: Saver) -> None:
    """Write what the television needs to choose and show the copies that are there."""
    there = {
        name: photo
        for name, photo in plan.wanted.items()
        if name in plan.own or _is_whole(_place(plan.folder, name))
    }
    told = merge(_read_list(plan.folder), describe(there, saver), saver)
    disk = plan.folder.parents[len(OURS.parts) - 1]
    photos = []
    for one in told["photos"]:
        name = Path(one["file"]).name
        original = plan.own.get(name) if name in plan.wanted else one.get("original")
        one = {key: value for key, value in one.items() if key != "original"}
        if original and (disk / original).exists():
            photos.append(one | {"original": original})
        elif _is_whole(plan.folder / one["file"]):
            photos.append(one)
    told["photos"] = photos
    _write(plan.folder / LIST, json.dumps(told, ensure_ascii=False).encode())


def follow_moves(disk: Path, moves: dict[str, str]) -> None:
    """Tell the television how the photos of the backup of the same disk are called now."""
    folder = disk / OURS
    told = _read_list(folder)
    some = [one for one in told.get("photos", []) if one.get("original") in moves]
    for one in some:
        one["original"] = moves[one["original"]]
    if some:
        _write(folder / LIST, json.dumps(told, ensure_ascii=False).encode())


def _find_copied(disk: Path, saver: Saver) -> dict[int, Path]:
    """Return where each photo is in the backup that the same disk has, if any."""
    con = db.join(saver.database)
    try:
        return backup.find_copied(con, disk)
    finally:
        con.close()


def _find_own(
    disk: Path, wanted: dict[str, Photo], saver: Saver, copied: dict[int, Path]
) -> dict[str, str]:
    """Return where the disk already has some photos, which then need no copy of ours."""
    found = {}
    con = db.join(saver.database)
    try:
        for name, photo in wanted.items():
            spare = [copied[photo.id]] if photo.id in copied else []
            for file in [*files_of(con, photo.id), *spare] if not photo.duration else ():
                if (
                    file.suffix.lower() in (".jpg", ".jpeg")  # what any television shows
                    and file.is_relative_to(disk)
                    and is_there(file)
                    and file.stat().st_size <= HEAVY
                ):
                    found[name] = file.relative_to(disk).as_posix()
                    break
    finally:
        con.close()
    return found


def _read_list(folder: Path) -> dict:
    try:
        return json.loads((folder / LIST).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def merge(there: dict, told: dict, saver: Saver) -> dict:
    """Add what this computer has for the disk to what is there, which may be from another one.

    Each computer only takes out what it brought itself, or what nobody wants to see any more.
    """
    before = [one for one in there.get("photos", []) if FILE.fullmatch(str(one.get("file")))]
    if not any(one.get("from") for one in before):  # older than this: all of the same computer
        return told
    mine = {one["id"]: one for one in told["photos"]}
    gone = _find_gone(saver)
    for one in before:
        if one.get("original") and one.get("id") in mine:  # only the disk knows that it has it
            mine[one["id"]] = mine[one["id"]] | {"original": one["original"]}
    # Who can be a guest, also those that this computer does not know
    people = list(told["people"])
    place = {one["name"]: i for i, one in enumerate(people)}
    others = there.get("people", [])
    kept = []
    for one in before:
        if one.get("from") == told["from"] or one.get("id") in mine or one.get("id") in gone:
            continue
        who = []
        for i in one.get("who", []):
            name = others[i]["name"]
            if name in told["chosen"] and name not in place:
                place[name] = len(people)
                people.append(others[i])
            who += [place[name]] if name in place else []
        if one.get("usual") or who:
            kept.append(one | {"who": who})
    most = saver.disk_most
    if most and len(kept) + len(mine) > most:
        had = {one.get("id") for one in before}
        if len(before) <= most:  # what is there stays, and the new ones only if they have room
            old = [one for one in mine.values() if one["id"] in had]
            new = [one for one in mine.values() if one["id"] not in had]
            mine = {one["id"]: one for one in old + new[: max(0, most - len(kept) - len(old))]}
        else:
            kept = kept[: max(0, most - len(mine))]
    return told | {"people": people, "photos": [*mine.values(), *kept]}


def _find_gone(saver: Saver) -> set[str]:
    """Return the photos that must not be in any disk, whoever brought them."""
    con = db.join(saver.database)
    try:
        rows = con.execute(
            "SELECT hash FROM photos WHERE hash NOTNULL AND (COALESCE(stack, id) IN ("
            "  SELECT COALESCE(o.stack, o.id) FROM unwanted u JOIN photos o ON o.id = u.photo_id)"
            " OR id IN (SELECT photo_id FROM faces"
            "           WHERE person_id IN (SELECT value FROM json_each(?))))",
            (json.dumps(saver.settings.avoid),),
        ).fetchall()
    finally:
        con.close()
    return {digest.hex()[:24] for (digest,) in rows}


def describe(copies: dict[str, Photo], saver: Saver) -> dict:
    """Return what the television needs to know about some copies, and who can be a guest."""
    show = saver.settings
    events: dict[str, int] = {}  # only a number: the name of a folder may tell too much
    people, order = list_guests(saver)
    who = _find_who(saver, [photo.id for photo in copies.values()], order)
    usual = {photo.id for photo in saver.usual_photos()}
    here = hashlib.sha256(saver.settings.key.encode()).hexdigest()[:8]  # says nothing of the key
    ids = _read_ids(saver)
    photos = [
        {
            "file": f"photos/{name[:2]}/{name}",
            "id": ids[photo.id],
            "from": here,
            "event": f"{here} {events.setdefault(photo.event, len(events))}",
            **saver.tell_place(photo),
            "date": write_date(photo.taken, photo.year) if show.date else "",
            "who": who.get(photo.id, []),
            "usual": photo.id in usual,
        }
        for name, photo in copies.items()
    ]
    chosen = [person["name"] for person in people]
    return {
        "seconds": show.seconds or 60, "people": people, "photos": photos, "from": here,
        "chosen": chosen,
    }  # fmt: skip


def _read_ids(saver: Saver) -> dict[int, str]:
    """Return the name of each photo, which is the same in any computer and quality."""
    con = db.join(saver.database)
    try:
        rows = con.execute("SELECT id, hash FROM photos WHERE hash NOTNULL").fetchall()
    finally:
        con.close()
    return {photo: digest.hex()[:24] for photo, digest in rows}


def list_guests(saver: Saver) -> tuple[list[dict], dict[int, int]]:
    """Return who can be a guest without the computer, and the place of each one in the list."""
    chosen = saver.disk_people
    if not chosen:
        return [], {}
    everyone, families = saver.list_people()
    group = {person: family["name"] for family in families for person in family["people"]}
    people = [one for one in everyone if one["id"] in set(chosen)]
    order = {family["name"]: place for place, family in enumerate(families)}
    people.sort(key=lambda one: order.get(group.get(one["id"], ""), len(order)))
    told = [
        {"name": one["name"], "group": group.get(one["id"], ""), "face": name_face(one)}
        for one in people
    ]
    return told, {one["id"]: place for place, one in enumerate(people)}


def name_face(person: dict) -> str:
    """Name the picture of somebody, so that it changes when they choose another one."""
    text = f"{person['name']}|{person['face']}"
    return f"faces/{hashlib.sha256(text.encode()).hexdigest()[:24]}.jpg"


def _find_who(saver: Saver, photos: list[int], order: dict[int, int]) -> dict[int, list[int]]:
    """Return which of the guests are in each photo."""
    if not order:
        return {}
    con = db.join(saver.database)
    try:
        rows = con.execute(
            "SELECT DISTINCT photo_id, person_id FROM faces"
            " WHERE photo_id IN (SELECT value FROM json_each(?))"
            " AND person_id IN (SELECT value FROM json_each(?))",
            (json.dumps(photos), json.dumps(list(order))),
        ).fetchall()
    finally:
        con.close()
    who: dict[int, list[int]] = {}
    for photo, person in rows:
        who.setdefault(photo, []).append(order[person])
    return who


def _write_faces(folder: Path, saver: Saver, media: Media) -> None:
    """Leave the picture of each guest, and take away those that are not used."""
    chosen = set(saver.disk_people)
    faces = {name_face(p): p["face"] for p in saver.list_people()[0] if p["id"] in chosen}
    (folder / "faces").mkdir(exist_ok=True)
    for name, face in faces.items():
        source = None if (folder / name).exists() else media.get("face", face)
        if source:
            _write(folder / name, source.read_bytes())
    for path in (folder / "faces").iterdir():
        if COPY.fullmatch(path.name) and f"faces/{path.name}" not in faces:
            path.unlink(missing_ok=True)


def _is_ours(folder: Path) -> bool:
    try:
        return "facefinder" in json.loads((folder / MARK).read_text("utf-8"))
    except (OSError, ValueError):
        return False


def sign(root: Path, disk: str) -> None:
    """Write which disk of the house it is, as the television can only read its own folder."""
    path, told = root / OURS / MARK, {"facefinder": 1, "disk": disk}
    with contextlib.suppress(OSError, ValueError):
        if json.loads(path.read_text("utf-8")) != told:
            _write(path, json.dumps(told).encode())


def _begin(folder: Path) -> None:
    """Make the folder. It is hidden, as the user has nothing to do there."""
    top = folder.parents[len(OURS.parts) - 2]
    is_new = not top.exists()
    folder.mkdir(parents=True, exist_ok=True)
    if is_new:  # else it may be of another program
        hide(top)
    if not _is_ours(folder):
        _write(folder / MARK, json.dumps({"facefinder": 1}).encode())
    (folder / ".nomedia").touch()  # otherwise the gallery of the television shows them too
    for partial in folder.glob("photos/*/*.part"):  # of when it was cut short
        partial.unlink(missing_ok=True)
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetFileAttributesW(str(folder), 2)


def _place(folder: Path, name: str) -> Path:
    return folder / "photos" / name[:2] / name


def _write(path: Path, data: bytes) -> None:
    partial = path.with_name(path.name + ".part")
    partial.write_bytes(data)
    partial.replace(path)


def _copy(
    con: sqlite3.Connection,
    media: Media,
    photo: Photo,
    target: Path,
    original: bool = False,
    spare: Path | None = None,
    goes_on: Callable[[], bool] = lambda: True,
) -> None:
    """Make a copy that any television can show, smaller unless all its quality is wanted.

    If the original is not here, it is made from the one of a backup. A video can be left halfway.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    made = media.path("preview", photo.id)
    if not photo.duration and made.exists() and not original:
        _write(target, made.read_bytes())
        return
    places = [*files_of(con, photo.id), *([spare] if spare else [])]
    source = next((file for file in places if is_there(file)), None)
    if source is None:
        raise ValueError("its disk is not connected")
    if photo.duration:
        partial = target.with_name(target.name + ".part")
        if make_clip(source, partial, *photo.clip, lambda second: goes_on()):
            partial.replace(target)
        else:
            partial.unlink(missing_ok=True)
        return
    data = source.read_bytes()
    if original and data.startswith(b"\xff\xd8"):  # already a JPEG
        _write(target, data)
        return
    image = decode(data)
    if original:
        _write(target, to_jpeg(image, 95))
        return
    _write(target, to_jpeg(shrink(image, PREVIEW_SIDE / max(image.shape[:2])), 88))


def serve(saver: Saver, media: Media, others: Callable[[], list[str]] = lambda: []) -> APIRouter:
    """Give the television the photos that its disk does not have yet.

    There is nothing here until somebody has filled a disk. It is only for the television, whose
    key goes before in the address.
    """
    router = APIRouter()
    wanted: dict[str, Photo] = {}

    @router.get("")
    def everything() -> dict:
        if not saver.has_disk:
            raise HTTPException(404)
        found = list_wanted(saver)
        wanted.clear()
        wanted.update(found)
        return describe(found, saver) | {"others": others()}

    @router.post("")
    def join(there: Annotated[dict, Body()]) -> dict:
        """Say how the disk has to be, given how it is."""
        told = everything()
        try:
            return merge(there, told, saver)
        except (TypeError, KeyError, IndexError, AttributeError):
            raise HTTPException(400) from None

    @router.get("/faces/{name}")
    def face(name: str) -> FileResponse:
        chosen = set(saver.disk_people)
        people = [p for p in saver.list_people()[0] if p["id"] in chosen]
        found = next((p["face"] for p in people if name_face(p) == f"faces/{name}"), 0)
        path = found and media.get("face", found)
        if not path:
            raise HTTPException(404)
        return FileResponse(path)

    @router.get("/photos/{_}/{name}")
    def copy(_: str, name: str) -> FileResponse:
        photo = wanted.get(name)
        if not photo:
            raise HTTPException(404)
        saver.note_sent()
        path = media.path("disk", photo.id).with_suffix(Path(name).suffix)
        con = db.join(saver.database)
        try:
            if not path.exists():
                _copy(con, media, photo, path, saver.disk_original)
        except (OSError, ValueError, LookupError):
            raise HTTPException(404) from None
        finally:
            con.close()
        return FileResponse(path, background=BackgroundTask(path.unlink, missing_ok=True))

    return router
