"""The folders with photos. Their location is the only thing that changes between computers."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import ROOT
from .db import MISSING


@dataclass
class Folder:
    """A folder with photos and how many it has."""

    id: int
    path: Path
    photos: int

    @property
    def found(self) -> bool:
        """Whether it is where it should be."""
        return self.path.is_dir()


def list_folders(con: sqlite3.Connection) -> list[Folder]:
    """Return the folders in use."""
    rows = con.execute(
        """SELECT d.id, d.path, COUNT(f.id) FROM folders d
           LEFT JOIN files f ON f.folder_id = d.id AND f.state != ?
           WHERE d.active GROUP BY d.id ORDER BY d.id""",
        (MISSING,),
    )
    return [Folder(folder, Path(path), photos) for folder, path, photos in rows]


def add_folder(con: sqlite3.Connection, path: Path) -> None:
    """Start using a folder. One used before comes back with everything known about it."""
    path = path.resolve()
    if not path.is_dir():
        raise ValueError("Esa carpeta no existe.")
    for other in list_folders(con):
        if path.is_relative_to(other.path) or other.path.is_relative_to(path):
            raise ValueError(f"Esa carpeta coincide con {other.path}, que ya está añadida.")
    with con:
        con.execute(
            "INSERT INTO folders(path) VALUES (?) ON CONFLICT(path) DO UPDATE SET active = 1",
            (str(path),),
        )


def remove_folder(con: sqlite3.Connection, folder: int) -> None:
    """Stop using a folder. Nothing is deleted, neither its photos nor what is known of them."""
    with con:
        con.execute("UPDATE folders SET active = 0 WHERE id = ?", (folder,))


def move_folder(con: sqlite3.Connection, folder: int, path: Path) -> None:
    """Say where a folder is now."""
    path = path.resolve()
    if not path.is_dir():
        raise ValueError("Esa carpeta no existe.")
    if con.execute(
        "SELECT 1 FROM folders WHERE path = ? AND id != ?", (str(path), folder)
    ).fetchone():
        raise ValueError("Esa carpeta ya está añadida.")
    with con:
        con.execute("UPDATE folders SET path = ? WHERE id = ?", (str(path), folder))


def find_moved(con: sqlite3.Connection) -> None:
    """Look next to the program for the folders that are not in their place.

    It is enough when the program and the photos share a drive whose letter has changed.
    """
    for folder in list_folders(con):
        # Windows paths must be understood in any system, hence the split by hand
        beside = ROOT.parent / str(folder.path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if not folder.found and beside.is_dir():
            move_folder(con, folder.id, beside)
