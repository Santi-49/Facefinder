"""Check what happens on a bad day: damaged data, wrong downloads and things that are off."""

import hashlib
import logging
import sqlite3
import urllib.request

import pytest

from facefinder import cloud, db, faraway, model
from facefinder.externals import External
from facefinder.processing import say_problem


def _spoil(path) -> None:
    """Damage the inside of a database, leaving its beginning as it was."""
    data = bytearray(path.read_bytes())
    data[4096 * 2 :] = b"\x7f" * (len(data) - 4096 * 2)
    path.write_bytes(data)


@pytest.fixture
def full(tmp_path):
    path = tmp_path / "data" / "faces.db"
    con = db.connect(path)
    with con:
        con.executemany("INSERT INTO people (name) VALUES (?)", [(f"P{i}",) for i in range(3000)])
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    return path


def test_a_damaged_database_never_takes_the_place_of_a_good_copy(full, tmp_path):
    copies = tmp_path / "copies"
    assert db.backup(full, copies)
    (good,) = copies.glob("*.db")
    before = good.read_bytes()
    _spoil(full)
    assert not db.backup(full, copies)
    assert [path.name for path in copies.iterdir()] == [good.name]
    assert good.read_bytes() == before


def test_the_last_good_copy_takes_the_place_of_a_damaged_database(full, tmp_path):
    db.backup(full, tmp_path / "copies")
    _spoil(full)
    assert not db.is_whole(full)
    assert db.recover(full)
    con = db.connect(full)
    assert con.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 3000
    con.close()
    assert len(list(full.parent.glob("faces-damaged-*.db"))) == 1  # nothing is thrown away


def test_without_copies_nothing_is_touched(full):
    _spoil(full)
    before = full.read_bytes()
    assert db.recover(full) is None
    assert full.read_bytes() == before


def test_a_download_that_is_not_the_expected_one_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(
        urllib.request, "urlretrieve", lambda url, path, going: path.write_bytes(b"model")
    )
    with pytest.raises(OSError, match="expected"):
        model.download("https://x", tmp_path / "a.onnx", "0" * 64)
    assert not list(tmp_path.iterdir())
    model.download("https://x", tmp_path / "a.onnx", hashlib.sha256(b"model").hexdigest())
    assert (tmp_path / "a.onnx").read_bytes() == b"model"


@pytest.mark.parametrize(("error", "said"), [
    (OSError(28, "No space left on device"), "No queda sitio"),
    (sqlite3.OperationalError("database or disk is full"), "No queda sitio"),
    (sqlite3.DatabaseError("database disk image is malformed"), "dañados"),
    (MemoryError(), "memoria"),
    (KeyError("x"), "guarda el informe"),
])  # fmt: skip
def test_the_errors_are_said_in_plain_words(error, said):
    assert said in say_problem(error)


class Others:
    """The computers of the house, one of them off."""

    def pairs(self):
        return {"a": {"name": "El portátil"}, "b": {"name": "El de casa"}}

    def is_off(self, computer):
        return computer == "a"

    def place_of(self, con):
        return cloud.computer_of


def test_what_is_not_connected_is_said_with_what_needs_it(con):
    empty = faraway.look(con, Others(), [])
    assert empty == [faraway.Far("El portátil", 0)] and "0 fotos" not in faraway.say(empty)[1]
    assert faraway.look(con, None, [External("1", "USB", "E:\\", False, 0, [], False)]) == []
    with con:
        for one in "ab":
            folder = con.execute(
                "INSERT INTO folders (path, active) VALUES (?, 0)", (f"{db.HOUSE_FOLDER}{one}/1",)
            ).lastrowid
            for i in range(2):
                photo = con.execute("INSERT INTO photos DEFAULT VALUES").lastrowid
                con.execute(
                    "INSERT INTO files (folder_id, path, photo_id, size, mtime, state)"
                    " VALUES (?, ?, ?, 1, 1, ?)", (folder, f"{i}.jpg", photo, db.HOUSE),
                )  # fmt: skip
    far = faraway.look(con, Others(), [External("1", "USB", "E:\\", False, 0, [], False)])
    assert far == [faraway.Far("El portátil", 2)]
    text, why = faraway.say(far)
    assert text == "El portátil no está conectado"
    assert "2 fotos" in why and "enciéndelo" in why and "\n" not in why


def test_a_copy_that_fails_is_written_in_the_log(full, tmp_path, caplog):
    _spoil(full)
    with caplog.at_level(logging.ERROR):
        db.backup(full, tmp_path / "copies")
    assert "damaged" in caplog.text or "cannot be copied" in caplog.text


def test_many_things_that_are_not_connected_are_still_said_in_few_lines():
    far = [faraway.Far(f"Disco {i}", i * 1000, True) for i in range(1, 8)]
    text, why = faraway.say([faraway.Far("El portátil", 50), *far])
    assert text == "1 ordenador y 7 discos sin conectar"
    lines = why.split("\n")
    assert len(lines) == 5
    assert lines[0] == "Disco 7: 7.000 fotos"
    assert lines[3] == "Y 5 más: 10.050 fotos"


def test_several_computers_are_named_only_once():
    far = [faraway.Far("El portátil", 34_907), faraway.Far("El de casa", 0)]
    assert faraway.say(far) == (
        "2 ordenadores sin conectar",
        "El portátil: 34.907 fotos\nEl de casa\nAbre Facefinder allí para verlas.",
    )


def test_those_that_are_connected_are_told_too_in_two_lines():
    far = [faraway.Far("El portátil", 0)]
    assert faraway.list_near(Others()) == ["El de casa"] and faraway.list_near(None) == []
    assert faraway.say(far, ["El de casa"]) == (
        "Conectado: El de casa",
        "Sin conectar: El portátil",
    )
    many = [faraway.Far(f"Disco {i}", i, True) for i in range(5)]
    said = faraway.say(many, ["A", "B"])
    assert said[0] == "Conectados: A, B" and said[1].endswith(" y 2 más")


def test_a_path_of_windows_can_be_the_name_of_a_button():
    from nicegui.props import Props

    from facefinder.shell import quoted

    path = 'C:\\Users\\ana\\Fotos de "verano" \\x'
    assert Props.parse(f"role=checkbox aria-label={quoted(path)}")["aria-label"] == path
