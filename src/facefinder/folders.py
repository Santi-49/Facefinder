"""The folders with photos. Their location is the only thing that changes between computers."""

import contextlib
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import CACHE_DIR, EXPORT_DIR, ROOT
from .db import BACK, GONE, MISSING
from .drives import is_folder, settle


@dataclass
class Folder:
    """A folder with photos and how many it has."""

    id: int
    path: Path
    photos: int

    @property
    def found(self) -> bool:
        """Whether it is where it should be."""
        return is_folder(self.path)


def list_folders(con: sqlite3.Connection) -> list[Folder]:
    """Return the folders in use."""
    rows = con.execute(
        """SELECT d.id, d.path, COUNT(f.id) FROM folders d
           LEFT JOIN files f ON f.folder_id = d.id AND f.state != ?
           WHERE d.active GROUP BY d.id ORDER BY d.id""",
        (MISSING,),
    )
    return [Folder(folder, Path(path), photos) for folder, path, photos in rows]


def find_absent(paths: list[Path]) -> list[Path]:
    """Return the folders that are not where they should be, such as those of a disk unplugged."""
    return [path for path in paths if not is_folder(path)]


def is_theirs(con: sqlite3.Connection, path: Path) -> bool:
    """Tell whether a place is among the photos of the user, where nothing is ever written."""
    path = settle(path)
    for (folder,) in con.execute("SELECT path FROM folders"):
        if path.is_relative_to(settle(Path(folder))):
            return True
        # The same place can have several names, as D:/Fotos and the one it has in the network
        for one in (path, *path.parents):
            try:
                if os.path.samefile(one, folder):
                    return True
            except OSError:  # it does not exist, at least yet
                continue
    return False


def place_for_copies(con: sqlite3.Connection, name: str, usual: Path | None = None) -> Path:
    """Return where to leave something that the user asks for, never among their photos.

    It is in 'usual' or, if it is not said, where the copies go.
    """
    for place in ((usual or EXPORT_DIR) / name, Path.home() / "Facefinder" / name):
        if not is_theirs(con, place):
            return place
    raise ValueError("Ahí solo hay carpetas de tus fotos, y en ellas no se escribe nada.")


def clean_name(name: str) -> str:
    """Return a name that can be the one of a folder, and of only one."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)[:120].strip(". ") or "Fotos"


def _check_sense(path: Path) -> None:
    """Refuse the folders that someone may choose by mistake, full of pictures of programs."""
    names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
    system = [Path(os.environ[name]) for name in names if os.environ.get(name)]
    if any(path.is_relative_to(other) for other in (*system, CACHE_DIR, ROOT)):
        raise ValueError(
            "En esa carpeta hay programas, no fotos. Elige la carpeta donde guardas tus fotos."
        )
    if Path.home().is_relative_to(path):
        raise ValueError(
            "Ahí está todo lo del ordenador. Elige solo la carpeta de tus fotos, como Imágenes."
        )


def check_new(path: Path, others: list[Path]) -> Path:
    """Return the whole path of a folder, or complain if it cannot be used with the others."""
    path = settle(path)
    if not is_folder(path):
        raise ValueError("No se encuentra esa carpeta. Si está en un disco, conéctalo.")
    _check_sense(path)
    _check_apart(path, others)
    return path


def _check_apart(path: Path, others: list[Path]) -> None:
    """Refuse a folder inside another one, or around it: its photos would be twice."""
    for other in others:
        if path.is_relative_to(other):
            raise ValueError(f"Esas fotos ya están: la carpeta forma parte de {other}.")
        if other.is_relative_to(path):
            raise ValueError(
                f"Dentro está {other}, que ya está añadida. Para usar la grande, quita esa."
            )


def add_folder(con: sqlite3.Connection, path: Path) -> None:
    """Start using a folder. One used before comes back with everything known about it."""
    path = check_new(path, [other.path for other in list_folders(con)])
    with con:
        con.execute(
            "INSERT INTO folders(path) VALUES (?) ON CONFLICT(path) DO UPDATE SET active = 1",
            (str(path),),
        )


def remove_folder(con: sqlite3.Connection, folder: int) -> None:
    """Stop using a folder. Nothing is deleted, neither its photos nor what is known of them."""
    with con:
        con.execute("UPDATE folders SET active = 0 WHERE id = ?", (folder,))


@dataclass
class Subfolder:
    """A folder inside another one, with how many photos it has in all."""

    path: str  # relative to the one the user added, with forward slashes
    photos: int
    ignored: bool
    inside: bool  # whether it has more folders
    left_out: int  # how many of those are ignored


def list_ignored(con: sqlite3.Connection, folder: int) -> list[str]:
    """Return what is left out of a folder."""
    rows = con.execute("SELECT path FROM ignored WHERE folder_id = ? ORDER BY path", (folder,))
    return [path for (path,) in rows]


def restore_folder(con: sqlite3.Connection, folder: int) -> None:
    """Use again a folder that was removed, unless another one has it now."""
    path = con.execute("SELECT path FROM folders WHERE id = ?", (folder,)).fetchone()[0]
    _check_apart(Path(path), [one.path for one in list_folders(con) if one.id != folder])
    with con:
        con.execute("UPDATE folders SET active = 1 WHERE id = ?", (folder,))


def set_ignored(con: sqlite3.Connection, folder: int, path: str, ignored: bool) -> None:
    """Leave a subfolder out, or use it again. Nothing is deleted, nor what is known of it.

    Its photos disappear or come back at once. Those that are gone are noted when it is looked at.
    """
    inside = "folder_id = ? AND path > ? AND path < ?"  # this way it uses the index
    values = (folder, f"{path}/", f"{path}0")  # the 0 goes after the /
    with con:
        if not ignored:
            con.execute("DELETE FROM ignored WHERE folder_id = ? AND path = ?", (folder, path))
            con.execute(
                f"""UPDATE files SET state = {BACK}
                    WHERE state = {MISSING} AND {inside}""",
                values,
            )
            return
        con.execute(f"DELETE FROM ignored WHERE {inside}", values)
        con.execute("INSERT OR IGNORE INTO ignored VALUES (?, ?)", (folder, path))
        con.execute(f"UPDATE files SET {GONE} WHERE state != {MISSING} AND {inside}", values)
        # Neither are those hidden in Windows in the backup now
        hidden = f"IN (SELECT id FROM files WHERE {inside})"
        con.execute(
            "UPDATE files SET mtime = NULL WHERE id IN"
            f" (SELECT file_id FROM concealed WHERE changed AND file_id {hidden})",
            values,
        )
        con.execute(f"DELETE FROM concealed WHERE file_id {hidden}", values)


def list_subfolders(con: sqlite3.Connection, folder: int, path: str = "") -> list[Subfolder]:
    """Return the folders with photos right inside another one."""
    start = f"{path}/" if path else ""
    ignored = list_ignored(con, folder)
    there = []
    for name, photos, everything, inside in con.execute(
        """SELECT substr(rest, 1, instr(rest, '/') - 1) AS name, SUM(state != ?), COUNT(*),
                  MAX(instr(substr(rest, instr(rest, '/') + 1), '/')) > 0
           FROM (SELECT substr(path, ?) AS rest, state FROM files
                 WHERE folder_id = ? AND path > ? AND path < ?)
           WHERE instr(rest, '/') GROUP BY name""",
        (MISSING, len(start) + 1, folder, start, f"{path}0" if path else "\U0010ffff"),
    ):
        one = start + name
        left_out = sum(other.startswith(f"{one}/") for other in ignored)
        photos = everything if one in ignored else photos
        if photos or left_out:
            there.append(Subfolder(one, photos, one in ignored, bool(inside), left_out))
    return sorted(there, key=lambda one: one.path.casefold())


def move_folder(con: sqlite3.Connection, folder: int, path: Path) -> None:
    """Say where a folder is now."""
    path = check_new(path, [one.path for one in list_folders(con) if one.id != folder])
    old = con.execute(
        "SELECT id FROM folders WHERE path = ? AND id != ?", (str(path), folder)
    ).fetchone()
    with con:
        if old:  # it was used before and then removed, so it comes back with what is known of it
            con.execute(
                "UPDATE folders SET active = id = ? WHERE id IN (?, ?)", (*old, *old, folder)
            )
        else:
            con.execute("UPDATE folders SET path = ? WHERE id = ?", (str(path), folder))


def find_moved(con: sqlite3.Connection) -> None:
    """Look next to the program for the folders that are not in their place.

    It is enough when the program and the photos share a drive whose letter has changed.
    """
    for folder in list_folders(con):
        # Windows paths must be understood in any system, hence the split by hand
        beside = ROOT.parent / str(folder.path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if not folder.found and is_folder(beside):
            with contextlib.suppress(ValueError):  # it is already another one of them
                move_folder(con, folder.id, beside)
