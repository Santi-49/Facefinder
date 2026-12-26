"""Move to the installed program from a folder where it was used before.

Everything is copied, and the folder is left as it was, so that it is always possible to go back.
"""

import http.client
import json
import logging
import shutil
import sqlite3
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from . import config, startup
from .upgrade import upgrade

log = logging.getLogger(__name__)

BROUGHT = "faces-brought.db"  # waits next to the database until the program opens again
APART = 1_000_000  # more photos than anybody adds
USUAL = ("Desktop", "Documents", "Downloads")
LEAVING = 8  # seconds that a program that is being closed may take
DOOR = "open.port"  # where the program that is open says how to call it


class AlreadyOpenError(Exception):
    """There is another Facefinder open."""


def only_one(port: int) -> sqlite3.Connection:
    """Complain if the program is already open, from any folder. Else, keep what it returns.

    Two at once would fight for the television, which uses that port, and for the copies of the
    photos.
    """
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(config.CACHE_DIR / "open.db", timeout=LEAVING, isolation_level=None)
    try:
        lock.execute("BEGIN EXCLUSIVE")  # the system ends it with the program, however that ends
    except sqlite3.OperationalError as error:
        lock.close()
        raise AlreadyOpenError from error
    if config.FROZEN and _old_one_answers(port):
        lock.close()
        raise AlreadyOpenError
    return lock


def tell_where(port: int) -> None:
    """Write down where this program answers, for whoever opens it again."""
    (config.CACHE_DIR / DOOR).write_text(str(port))


def call_open_one() -> str | None:
    """Ask the program that is already open to come to the front.

    It returns nothing if it has done so, or else the address to see it in the browser. It
    complains if there is none.
    """
    try:
        port = int((config.CACHE_DIR / DOOR).read_text())
        address = f"http://127.0.0.1:{port}"
        # Without the proxy that the computer may have
        browser = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with browser.open(f"{address}/facefinder/ven", data=b"", timeout=3) as answer:
            return None if json.load(answer) is True else address
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise AlreadyOpenError from error


def _old_one_answers(port: int) -> bool:
    """Tell whether a version from before that lock is showing photos on the television."""
    known = f"http://127.0.0.1:{port}/pantalla/-/static/facefinder.ico"
    try:
        # Without the proxy that the computer may have
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(known, timeout=2).close()
        return True
    except (OSError, ValueError):
        return False


def is_new(con: sqlite3.Connection) -> bool:
    """Whether nothing has been done with this database yet."""
    tables = ("folders", "photos", "people")
    return not any(con.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in tables)


def find_folder() -> Path | None:
    """Look for the folder where the program was used before, in the usual places."""
    home = Path.home()
    usual = [place / "Facefinder" for place in (home, *map(home.joinpath, USUAL))]
    for folder in (startup.folder(), *usual):
        if folder and folder != config.ROOT and _database(folder).is_file():
            return folder
    return None


def _database(folder: Path) -> Path:
    return folder / "data" / "faces.db"


def bring(folder: Path) -> None:
    """Copy what the program knows in another folder, to use it when it opens again."""
    source = _database(folder)
    if folder == config.ROOT or not source.is_file():
        raise ValueError("Ahí no está Facefinder. Elige la carpeta que tiene Facefinder.bat.")
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=config.DATA_DIR) as beside:
        copy = Path(beside, "faces.db")
        try:
            _copy(source, copy)
            upgrade(copy, folder / ".env")  # the only thing in that file that is still needed
            con = sqlite3.connect(copy)
            try:
                if is_new(con):
                    raise ValueError("En esa carpeta Facefinder todavía no tiene fotos.")
                with con:
                    # Both use the same small copies, so their new photos need different numbers
                    con.execute("UPDATE sqlite_sequence SET seq = seq + ?", (APART,))
            finally:
                con.close()
        except sqlite3.Error as error:
            log.exception("Could not copy %s", source)
            raise ValueError("No se han podido leer los datos de esa carpeta.") from error
        _copy_models(folder / "data" / "models")
        copy.replace(config.DATA_DIR / BROUGHT)


def _copy(source: Path, target: Path) -> None:
    """Copy a database, with its last changes, even if it is being used."""
    old, new = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        old.backup(new)
    finally:
        new.close()
        old.close()


def _copy_models(models: Path) -> None:
    """Copy the models that are missing. Those that cannot be copied are downloaded again."""
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    for model in models.glob("*"):
        ours = config.MODELS_DIR / model.name
        if model.suffix == ".part" or ours.exists():
            continue
        partial = ours.with_suffix(".part")
        try:
            shutil.copyfile(model, partial)
            partial.replace(ours)
        except OSError as error:
            log.warning("Could not copy %s: %s", model, error)
            partial.unlink(missing_ok=True)


def finish(con: sqlite3.Connection) -> None:
    """Start using what was brought, unless there is already something here."""
    brought = config.DATA_DIR / BROUGHT
    if not brought.exists():
        return
    if not is_new(con):
        log.warning("There is already something here, so %s is not used", brought)
        return
    source = sqlite3.connect(brought)
    try:
        source.backup(con)
    finally:
        source.close()
    brought.unlink()
    if startup.folder():  # it opened the other one
        startup.set_on(startup.how())
