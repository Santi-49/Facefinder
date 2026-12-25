"""Convert the database of the first version, which only knew one folder of photos."""

import sqlite3
from pathlib import Path

from . import db
from .dates import folder_date


def photos_dir(env_file: Path) -> str:
    """Read PHOTOS_DIR from the .env file that the first version used."""
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "PHOTOS_DIR":
            return value.strip().strip("\"'")
    raise ValueError(f"PHOTOS_DIR is missing in {env_file}")


def upgrade(path: Path, env_file: Path) -> None:
    """Write a new database and keep the old one next to it, as faces-v1.db."""
    if not path.exists():
        return
    old = sqlite3.connect(path)
    if old.execute("PRAGMA user_version").fetchone()[0] >= 2:  # db.connect does the rest
        old.close()
        return
    old.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    old.execute("PRAGMA journal_mode = DELETE")
    old.close()

    fresh = path.with_name("faces-new.db")
    fresh.unlink(missing_ok=True)
    con = db.connect(fresh)
    con.create_function("folder_date", 1, folder_date)
    con.execute("ATTACH ? AS old", (str(path),))
    people = {row[1] for row in con.execute("PRAGMA old.table_info(people)")}
    tables = {row[0] for row in con.execute("SELECT name FROM old.sqlite_master")}
    born = "born" if "born" in people else "NULL"
    with con:
        con.execute("INSERT INTO folders(id, path) VALUES (1, ?)", (photos_dir(env_file),))
        con.execute(
            f"INSERT INTO people(id, name, hidden, cover_id, born)"
            f" SELECT id, name, hidden, cover_id, {born} FROM old.people"
        )
        # Every photo is processed again: their hash and the quality of the faces are missing
        con.execute(
            "INSERT INTO photos(id, year, taken) SELECT id, year, folder_date(path) FROM old.photos"
        )
        con.execute(
            "INSERT INTO files(folder_id, path, size, mtime, photo_id)"
            " SELECT 1, path, size, mtime, id FROM old.photos"
        )
        con.execute(
            """INSERT INTO faces(id, photo_id, x, y, w, h, embedding, person_id, source, score)
               SELECT id, photo_id, x, y, w, h, embedding, person_id, source, score
               FROM old.faces"""
        )
        for table in ("rejections", "different", "settings"):
            if table in tables:
                con.execute(f"INSERT INTO {table} SELECT * FROM old.{table}")
    con.execute("DETACH old")
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    path.replace(path.with_name("faces-v1.db"))
    fresh.replace(path)
