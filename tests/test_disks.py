"""The disks of the house are known in all its computers, and bring what each one did not hear."""

import json
import shutil
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import PNG, FakeEngine, FakeLooker
from test_safe import certificates, join, pair  # noqa: F401

from facefinder import backup, cloud, db, disk, hidden, people, register, share, stock, sync, vault
from facefinder.disks import Disks
from facefinder.externals import External
from facefinder.folders import add_folder, list_folders, remove_folder
from facefinder.index import index_photos, scan_folders
from facefinder.media import Media
from facefinder.reach import Reach


class Side:
    """One of the computers, with the disks that are plugged in it."""

    def __init__(self, sharing, name, tmp_path):
        self.sharing, self.database = sharing, tmp_path / f"{name}.db"
        self.con = db.connect(self.database)
        self.media = sharing._media = Media(self.database, tmp_path / f"{name}-cache")
        own = tmp_path / f"{name}-own" / "faces.db"  # as each one has a folder for itself
        own.parent.mkdir()
        sharing.stock, sharing.register = stock.Stock(own), register.Register(own)
        self.disks = Disks(self.database, sharing)
        self.media.away, self.media.beside = sharing.bring_picture, self.disks.beside

    def plug(self, *disks, copy=False):
        """Have only these ones. Each one is where it is, and its number."""
        self.found = [
            External(serial, "USB", str(root), True, time.time(), [
                folder.id for folder in list_folders(self.con) if folder.path.is_relative_to(root)
            ], copy) for root, serial in disks
        ]  # fmt: skip
        found = [disk for disk in self.found if disk.folders or disk.copy]
        return self.disks.look({disk.id: (disk.root, "USB") for disk in self.found}, found)

    def index(self):
        scan_folders(self.con)
        list(index_photos(self.con, FakeEngine(), FakeLooker(), self.media))

    def names(self):
        return {photo.file.name: photo.is_away for photo in db.all_photos(self.con)}


@pytest.fixture
def home(pair, tmp_path):  # noqa: F811
    """Two computers, and a disk with photos that only the first one has used."""
    join(pair)
    pair.update()
    pair.two._old.clear()
    one, two = Side(pair.one, "one", tmp_path), Side(pair.two, "two", tmp_path)
    usb = tmp_path / "usb"
    (usb / "Fotos").mkdir(parents=True)
    for name, colour in (("a", 0), ("b", 100)):
        (usb / "Fotos" / f"{name}.png").write_bytes(PNG(colour))
    add_folder(one.con, usb / "Fotos")
    one.index()
    made = SimpleNamespace(one=one, two=two, usb=usb, round=pair.two.round, pair=pair)
    yield made
    one.con.close()
    two.con.close()


def the_disk(side):
    return next(iter(side.disks.register.every()))


def test_a_disk_is_written_once_and_nobody_reads_it(home):
    home.one.plug((home.usb, "AB12"))
    disk = the_disk(home.one)
    assert (disk.serial, disk.uses, disk.folders, disk.photos) == ("AB12", ["photos"], ["Fotos"], 2)
    written = list((home.usb / ".facefinder").rglob("*.*"))
    assert {path.name for path in written} == {
        "disk.json", "photos.bin", "1.bin", "index.bin", "one.bin"
    }  # fmt: skip
    for path in written:
        assert b"Fotos" not in path.read_bytes()
        assert path.name == "disk.json" or vault.is_sealed(path)
    before = {path: path.stat().st_mtime_ns for path in written}
    home.one.plug((home.usb, "AB12"))
    home.one.plug()
    home.one.plug((home.usb, "AB12"))
    now = {path: path.stat().st_mtime_ns for path in written}
    again = {path.name for path in written if now[path] != before[path]}
    assert not again & {"1.bin", "index.bin", "disk.json"}  # what takes long is written once
    assert the_disk(home.one).version == 1


def test_the_others_know_what_it_has_and_where_it_is(home):
    home.one.plug((home.usb, "AB12"))
    home.round()
    home.round()
    disk = the_disk(home.two)
    assert (disk.id, disk.version, disk.photos, disk.place) == (the_disk(home.one).id, 1, 2, "one")
    assert home.two.sharing.computer_with(disk.id) == "one" and home.two.disks.is_on(disk.id)
    assert home.two.names() == {"a.png": True, "b.png": True}
    # It is in the disk, and not in that computer
    reach = Reach()
    look = lambda: reach.look(  # noqa: E731
        home.two.con, [], *home.two.sharing.list_places(), home.two.sharing.place_of(home.two.con)
    )
    look()
    photo = db.all_photos(home.two.con)[0].id
    assert reach.places_of(photo) == (disk.id,)
    assert home.two.sharing.is_near(photo) and home.two.media.get("preview", photo)
    home.one.plug()  # and it is taken out: that one is on, but it cannot be seen
    home.round()
    assert not home.two.disks.is_on(disk.id) and not home.two.sharing.is_near(photo)
    assert not home.two.sharing.list_near()


def test_the_computer_that_has_it_now_gives_what_another_one_put_there(home):
    """Nobody of those that are on has processed it, but it can be seen from both."""
    home.one.plug((home.usb, "AB12"))
    home.round()
    home.round()
    home.one.plug()
    remove_folder(home.one.con, 1)
    home.one.disks._mine.clear()  # another day
    home.one.plug((home.usb, "AB12"))
    home.round()
    photo = db.all_photos(home.two.con)[0].id
    assert home.two.media.get("preview", photo)


def test_in_another_computer_there_is_nothing_to_set_nor_to_process(home):
    people.move(home.one.con, [1], "Ana")
    home.one.plug((home.usb, "AB12"))
    home.round()
    home.one.plug()
    home.pair.two._off.add("one")
    assert home.two.plug((home.usb, "AB12"))  # there are new folders to look at
    assert [folder.path for folder in list_folders(home.two.con)] == [home.usb / "Fotos"]
    scan_folders(home.two.con)
    assert home.two.sharing._bring_stock(home.two.con, threading.Event(), lambda con: None) == 2
    assert home.two.names() == {"a.png": False, "b.png": False}
    assert [one.photos for one in db.list_people(home.two.con) if one.name == "Ana"] == [1]
    # If the user does not want it here, it does not come back, whatever letter it has
    home.two.plug((home.usb, "AB12"))
    remove_folder(home.two.con, list_folders(home.two.con)[0].id)
    home.two.plug((home.usb, "AB12"))
    home.two.plug()
    moved = home.usb.rename(home.usb.with_name("other"))
    assert not home.two.plug((moved, "AB12"))


def test_a_disk_goes_from_one_to_another_with_the_news(home):
    """They are never on at the same time, except the first day."""
    home.one.plug((home.usb, "AB12"))
    home.round()
    home.round()
    home.pair.two._off.add("one")
    people.move(home.one.con, [1], "Ana")
    home.one.plug()
    (home.usb.parent / "mine").mkdir()
    (home.usb.parent / "mine" / "c.png").write_bytes(PNG(200))
    add_folder(home.one.con, home.usb.parent / "mine")
    home.one.index()
    home.one.plug((home.usb, "AB12"))
    home.one.plug()
    home.two.plug((home.usb, "AB12"))
    assert home.two.names()["c.png"]  # it is in the first one, and it is known
    assert "Ana" in {one.name for one in db.list_people(home.two.con)}


def test_what_is_not_shared_is_never_written(home):
    with home.one.con as con:
        con.execute("INSERT INTO settings VALUES (?, ?)", (sync.PRIVATE, json.dumps([1])))
    home.one.plug((home.usb, "AB12"))
    disk = the_disk(home.one)
    assert disk.photos == 0 and disk.folders == []
    assert not hidden._read_index(home.one.con, home.usb)
    news = hidden.read(home.one.con, home.usb / ".facefinder" / "news" / "one.bin")
    assert news["held"]["photos"] == [] and "Fotos" not in json.dumps(news["held"])


def test_a_disk_of_another_house_is_not_touched(home, tmp_path, monkeypatch):
    home.one.plug((home.usb, "AB12"))
    before = {path: path.read_bytes() for path in home.usb.rglob("*.*") if path.is_file()}
    alone = Side(share.Sharing(tmp_path / "three.db", None), "three", tmp_path)
    alone.plug((home.usb, "AB12"))
    assert alone.disks.strangers == {str(home.usb): "USB"} and not alone.disks.register.every()
    assert before == {path: path.read_bytes() for path in before}
    # With the code it is known, and without it the user can start again
    assert vault.read_code(alone.con, vault.write_code(home.one.con).lower())
    assert alone.plug((home.usb, "AB12")) and not alone.disks.strangers
    other = Side(share.Sharing(tmp_path / "four.db", None), "four", tmp_path)
    other.plug((home.usb, "AB12"))
    other.disks.take_over(home.usb)
    add_folder(other.con, home.usb / "Fotos")
    other.plug((home.usb, "AB12"))
    assert not other.disks.strangers and the_disk(other).folders == ["Fotos"]
    assert len(list((home.usb / "Fotos").iterdir())) == 2
    alone.con.close()
    other.con.close()


def test_a_disk_copied_whole_is_another_one(home, tmp_path):
    home.one.plug((home.usb, "AB12"))
    copied = tmp_path / "copied"
    shutil.copytree(home.usb, copied)
    home.one.plug((home.usb, "AB12"), (copied, "CD34"))
    disks = home.one.disks.register.every()
    assert len({disk.id for disk in disks}) == 2 == len({disk.serial for disk in disks})


def test_a_new_key_when_somebody_leaves(home):
    home.one.plug((home.usb, "AB12"))
    before = vault.current(home.one.con)[0]
    home.one.sharing.part("two")
    assert vault.current(home.one.con)[0] != before
    home.one.plug()
    home.one.plug((home.usb, "AB12"))
    now = vault.current(home.one.con)[0].encode()
    closed = [path for path in (home.usb / ".facefinder").rglob("*.bin")]
    assert closed and all(path.read_bytes()[4:12] == now for path in closed)
    home.two.plug((home.usb, "AB12"))
    assert home.two.disks.strangers


def test_the_photos_of_a_backup_are_also_in_the_disk(home, tmp_path):
    drive = tmp_path / "drive"
    drive.mkdir()
    backup.fill(backup.look(home.one.con, drive), home.one.con)
    home.one.plug((home.usb, "AB12"), (drive, "CD34"), copy=True)
    copy = next(one for one in home.one.disks.register.every() if "copy" in one.uses)
    assert copy.photos == 2 and copy.serial == "CD34"
    home.round()
    home.round()
    assert len(home.two.disks.register.every()) == 2
    assert {folder.computer for folder in cloud.list_house_folders(home.two.con)} == {"one"}
    home.one.plug()
    home.round()
    home.two.plug((drive, "CD34"), copy=True)  # it is enough with the copy to see them
    photo = db.all_photos(home.two.con)[0]
    assert photo.is_away and home.two.media.original(photo.id).is_relative_to(drive)


def test_a_disk_has_the_same_name_everywhere_until_it_is_not_in_the_house(home):
    home.one.plug((home.usb, "AB12"))
    register.decide(home.one.con, the_disk(home.one).id, "El azul")
    home.round()
    home.round()
    found = home.two.disks.merge(home.two.con, [])
    assert [(disk.name, disk.here, disk.where) for disk in found] == [("El azul", False, "one")]
    home.one.plug()
    home.two.disks.forget(home.two.con, found[0])
    home.round()
    home.round()
    assert home.two.disks.merge(home.two.con, []) == home.one.disks.merge(home.one.con, []) == []
    home.one.plug((home.usb, "AB12"))  # and it was not lost
    assert len(home.one.disks.merge(home.one.con, [])) == 1


def test_what_somebody_else_tells_stays_in_the_disk():
    assert register.is_inside("Fotos/2012/a.png") and register.is_inside(".")
    for path in ("../a.png", "/etc/passwd", "C:/a.png", "a\\..\\b", "a//b", ""):
        assert not register.is_inside(path)


def test_a_closed_file_opens_whole_or_not_at_all(home, tmp_path):
    con, long = home.one.con, tmp_path / "long"
    for size in (0, 10, vault.PART, vault.PART + 1):
        long.write_bytes(b"x" * size)
        vault.seal_file(con, long, tmp_path / "closed")
        vault.unseal_file(con, tmp_path / "closed", tmp_path / "opened")
        assert (tmp_path / "opened").read_bytes() == long.read_bytes()
    whole = (tmp_path / "closed").read_bytes()
    (tmp_path / "closed").write_bytes(whole[: 12 + 12 + vault.PART + 16])  # without its end
    with pytest.raises(vault.VaultError):
        vault.unseal_file(con, tmp_path / "closed", tmp_path / "opened")
    assert not vault.read_code(con, "AAAAA-BBBBB")


def test_the_disk_of_the_television_says_which_one_it_is(home):
    ours = home.usb / disk.OURS
    ours.mkdir(parents=True)
    disk._begin(ours)
    home.one.plug((home.usb, "AB12"))
    one = the_disk(home.one)
    told = json.loads((ours / disk.MARK).read_text("utf-8"))
    assert one.uses == ["photos", "tv"] and told == {"facefinder": 1, "disk": one.id}
    disk._begin(ours)
    assert json.loads((ours / disk.MARK).read_text("utf-8")) == told
    home.one.plug()
    with home.one.con as con:
        con.execute("INSERT INTO settings VALUES ('televisions', ?)",
                    (json.dumps([{"id": "a", "ip": "1.2.3.4", "name": "Salón"}]),))  # fmt: skip
    home.one.disks.saw_in_television("1.2.3.4", one.id)
    home.round()
    seen = home.two.disks.merge(home.two.con, [])[0]
    assert home.two.disks.say_where(seen) == "En la tele Salón"
