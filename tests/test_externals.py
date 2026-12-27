"""A disk is known by its number, and that it is not plugged in is not a mistake."""

import json
from pathlib import Path

import pytest

from facefinder import db, externals, folders, remind


@pytest.fixture
def disk(con, index, monkeypatch):
    """The photos are in the folder E:/Fotos of a disk, seen in any system. Return what is there."""
    index()
    there = {"E:/", "E:/Fotos"}

    def is_there(path: Path) -> bool:
        return str(path).replace("\\", "/").replace("//", "/") in there

    monkeypatch.setattr(externals, "is_folder", is_there)
    monkeypatch.setattr(folders, "is_folder", is_there)
    monkeypatch.setattr(folders, "settle", lambda path: path)
    monkeypatch.setattr(externals, "find_copy", lambda path: None)
    with con:
        con.execute("UPDATE folders SET path = 'E:\\Fotos'")
    return there


def test_it_is_followed_to_another_letter(con, disk):
    assert externals.look(con, {"1A": ("E:\\", "KINGSTON")})
    one = externals.list_disks(con, {"1A": ("E:\\", "KINGSTON")})[0]
    assert (one.name, one.here, len(one.folders)) == ("KINGSTON", True, 1)
    assert not externals.look(con, {"1A": ("E:\\", "KINGSTON")})  # nothing new
    disk.clear()
    disk.update({"F:/", "F:/Fotos"})
    assert externals.look(con, {"1A": ("F:\\", "KINGSTON")})
    path = con.execute("SELECT path FROM folders").fetchone()[0]
    assert path.replace("\\", "/").replace("//", "/") == "F:/Fotos"


def test_another_disk_with_the_same_letter_is_not_it(con, disk):
    externals.look(con, {"1A": ("E:\\", "KINGSTON")})
    disk.discard("E:/Fotos")
    externals.look(con, {"2B": ("E:\\", "OTHER")})
    found = externals.list_disks(con, {"2B": ("E:\\", "OTHER")})
    assert [(one.name, one.here) for one in found] == [("KINGSTON", False)]


def test_one_never_seen_before_is_also_a_disk(con, disk):
    disk.clear()
    one = externals.list_disks(con, {})[0]
    assert (one.name, one.here, one.at) == ("Disco E:", False, 0)
    externals.rename(con, one.id, " El de  las fotos ")
    assert externals.list_disks(con, {})[0].name == "El de las fotos"


def test_what_would_be_lost_with_it_is_counted(con, disk):
    externals.look(con, {"1A": ("E:\\", "KINGSTON")})
    one = externals.list_disks(con, {})[0]
    many, alone = externals.count_alone(con, one, set())
    photos = con.execute("SELECT id, hash FROM photos WHERE hash NOTNULL").fetchall()
    assert many >= alone == len(externals.find_only_in(con, set(one.folders))) > 1
    assert (
        externals.count_alone(con, one, {photos[0][1]})[1] == alone - 1
    )  # another computer has it
    last = {"place": "G:\\", "at": 1, "file": remind.last_file(con)}
    with con:
        con.execute(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)", (remind.BACKUP, json.dumps(last))
        )
    assert externals.count_alone(con, one, set())[1] == 0  # there is a whole backup in another disk
    with con:
        last["disk"] = "1A"
        con.execute(
            "UPDATE settings SET value = ? WHERE key = ?", (json.dumps(last), remind.BACKUP)
        )
    assert externals.count_alone(con, one, set())[1] == alone  # it is in the same one


def test_the_backup_is_followed_too(con, disk, monkeypatch):
    monkeypatch.setattr(externals, "find_copy", lambda path: path)
    remind.note(con, remind.BACKUP, "H:\\")
    externals.look(con, {"3C": ("H:\\", "COPIA")})
    assert externals.list_disks(con, {})[-1].copy
    externals.look(con, {"3C": ("I:\\", "COPIA")})
    place = db.read_setting(con, remind.BACKUP, {})["place"]
    assert place.startswith("I:")
