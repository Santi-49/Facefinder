"""Two computers that are never on together, and a television where they leave the settings."""

import json
import shutil
from types import SimpleNamespace

import pytest
from test_sync import Computer

from facefinder import letters, people, sync, televisions, vault

IP = "192.168.1.5"


class Box:
    """A television that keeps what is left in it."""

    def __init__(self, folder):
        self.folder, self.asked = folder, 0
        folder.mkdir()

    def read_letters(self, place):
        self.asked += 1
        return sorted(shutil.copytree(self.folder, place / "facefinder").glob("*.bin"))

    def leave_letter(self, path):
        shutil.copy(path, self.folder / path.name)


@pytest.fixture
def home(tmp_path):
    box = Box(tmp_path / "tv")
    names = ("aa", "bb")

    def computer(name):
        (tmp_path / name).mkdir()
        made = Computer(tmp_path / name, [1, 2, 3])
        with made.con as con:
            con.execute("INSERT OR REPLACE INTO settings VALUES ('library', ?)", (name,))
        made.pairs = {other for other in names if other != name}
        made.letters = letters.Letters(lambda: made.pairs)
        made.go = lambda: made.letters.exchange(made.con, IP, box)
        return made

    one, two = map(computer, names)
    vault.add(two.con, vault.read(one.con) or (vault.current(one.con) and vault.read(one.con)))
    yield SimpleNamespace(one=one, two=two, box=box)
    one.con.close()
    two.con.close()


def names(computer):
    return {one["name"] for one in televisions.list_known(computer.con)}


def tell(computer, *called):
    known = [{"id": n, "ip": f"192.168.0.{i}", "name": n} for i, n in enumerate(called, 2)]
    televisions._write(computer.con, televisions.KNOWN, known)


def test_what_is_decided_goes_through_the_television(home):
    home.one.name(1, "Ana")
    ana = home.one.con.execute("SELECT id FROM people WHERE name = 'Ana'").fetchone()[0]
    tell(home.one, "Salon", "Alp")
    visit = {"guests": [ana], "since": 1, "until": 2, "later": {"seconds": 15}}
    with home.one.con as con:
        con.execute("INSERT INTO settings VALUES ('saver', ?)", (json.dumps(visit),))
    home.one.go()
    home.two.go()
    assert names(home.two) == {"Salon", "Alp"}
    there = home.two.con.execute("SELECT value FROM settings WHERE key = 'saver'").fetchone()
    same = home.two.con.execute("SELECT id FROM people WHERE name = 'Ana'").fetchone()[0]
    assert json.loads(there[0]) == visit | {"guests": [same]}
    tell(home.two, "Alp")
    home.two.go()
    home.one.go()
    assert names(home.one) == {"Alp"}


def test_nothing_of_the_photos_goes_there_nor_can_it_be_read(home):
    home.one.name(1, "Ana")
    told = sync.write_message(home.one.con, decided=True)
    assert {record[0] for record in told["records"]} == {"person"}
    assert not {"looks", "examples"} & set(told)
    home.one.go()
    assert b"Ana" not in (home.box.folder / "aa.bin").read_bytes()


def test_who_is_not_of_the_house_is_not_heard(home):
    tell(home.one, "Salon")
    home.one.go()
    home.two.pairs = {"cc"}
    home.two.go()
    assert names(home.two) == set()
    home.two.pairs = {"aa"}
    vault.renew(home.two.con)  # somebody left the house, and this is closed with the older key
    home.two.go()
    assert names(home.two) == set()


def test_the_television_is_only_asked_when_there_is_something_new(home, monkeypatch):
    monkeypatch.setattr(televisions, "is_there", lambda ip: True)
    monkeypatch.setattr(televisions.Updates, "_update", lambda self, ip: None)
    monkeypatch.setattr(televisions.Updates, "_find", lambda self, con: None)
    con = home.one.con
    tell(home.one, "Salon")
    updates = televisions.Updates(lambda ip: home.box, letters=home.one.letters)
    updates.look(con)
    assert not home.box.asked  # it has not let this computer in
    televisions.note_let(con, "192.168.0.2")
    for _ in range(3):
        updates.look(con)
    assert home.box.asked == 1
    people.move(con, [home.one.face(1)], "Ana")
    updates.look(con)
    updates.look(con)
    assert home.box.asked == 2
    home.one.pairs = set()
    tell(home.one, "Otra")
    updates.look(con)
    assert home.box.asked == 2
