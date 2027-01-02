"""A backup that is cut goes on by itself, and what is not well in it is repaired."""

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from facefinder import backup, db, externals, idle, remind, resume
from facefinder.backup import FOLDER, PHOTOS
from facefinder.backup_page import Copier
from facefinder.disk import LIST, OURS
from facefinder.resume import Resumer


@pytest.fixture
def house(con, index, photos, tmp_path, monkeypatch):
    """The program, with a disk where nothing has been copied yet."""
    monkeypatch.setattr(backup, "FREE", 0)
    monkeypatch.setattr(resume, "CALM", 0)
    monkeypatch.setattr(resume, "CARE_EVERY", 0)
    index()
    drive = tmp_path / "drive"
    drive.mkdir()
    database = Path(con.execute("PRAGMA database_list").fetchone()[2])
    lib = SimpleNamespace(
        con=con, database=database, sharing=None, filler=None, exporting=0, paused="", saver=None,
        copier=Copier(database), media=SimpleNamespace(away=lambda *some: None),
    )  # fmt: skip
    lib.is_copying = lambda: lib.copier.running
    here = SimpleNamespace(lib=lib, con=con, drive=drive, resumer=Resumer(lib))
    here.copies = drive / FOLDER / PHOTOS / photos.name / "2012"
    here.plan = lambda: backup.look(con, drive)
    return here


def look(house) -> str:
    """Look once, wait for what begins, and return why nothing did."""
    asyncio.run(house.resumer.look())
    if house.lib.copier._thread:
        house.lib.copier._thread.join()
    return house.lib.paused


def left(house) -> dict:
    return db.read_setting(house.con, remind.LEFT, {})


def cut(house, monkeypatch, error) -> None:
    """Copy one photo, and then something happens."""
    copy, done = backup._copy, []

    def one(source, target, going):
        if done:
            raise error
        done.append(source)
        return copy(source, target, going)

    with monkeypatch.context() as patch:
        patch.setattr(backup, "_copy", one)
        house.lib.copier.copy(house.plan(), True)
        house.lib.copier._thread.join()


def test_a_copy_that_was_cut_goes_on_by_itself(house, monkeypatch):
    cut(house, monkeypatch, RuntimeError("the program is closed"))
    assert house.lib.copier.failed and left(house) and house.plan().missing
    house.resumer = Resumer(house.lib)  # it is opened again
    house.lib.copier = Copier(house.lib.database)
    assert look(house) == "" and not house.plan().missing and not left(house)
    assert house.lib.copier.alone and house.lib.copier.text.startswith("Listo")
    assert db.read_setting(house.con, remind.BACKUP, {})["place"] == str(house.drive)


def test_the_television_learns_how_the_photos_that_moved_are_called(house, con, index, photos):
    house.lib.copier.copy(house.plan(), True)
    house.lib.copier._thread.join()
    start = f"{FOLDER}/{PHOTOS}/{photos.name}"
    listed = house.drive / OURS / LIST
    listed.parent.mkdir(parents=True)
    listed.write_text(json.dumps({"photos": [{"original": f"{start}/2012/a.png"}]}), "utf-8")
    (photos / "2012" / "a.png").rename(photos / "new name.png")
    index()
    house.lib.copier.copy(house.plan(), True)
    house.lib.copier._thread.join()
    assert not house.lib.copier.failed and not left(house)
    told = json.loads(listed.read_text("utf-8"))["photos"]
    assert told == [{"original": f"{start}/new name.png"}]


def test_it_waits_for_the_disk_and_for_the_power(house, monkeypatch, tmp_path):
    cut(house, monkeypatch, RuntimeError())
    house.resumer = Resumer(house.lib)
    house.lib.copier = Copier(house.lib.database)
    away = house.drive.rename(tmp_path / "away")
    assert "Conecta el disco" in look(house)
    away.rename(house.drive)
    monkeypatch.setattr(idle, "is_plugged", lambda: False)
    assert "Enchufa" in look(house) and house.plan().missing
    monkeypatch.setattr(idle, "is_plugged", lambda: True)
    look(house)
    assert not house.plan().missing


def test_what_the_user_stops_waits_for_the_user(house, monkeypatch):
    cut(house, monkeypatch, KeyboardInterrupt())
    assert house.lib.copier.stopped
    assert "La has parado" in look(house) and house.plan().missing
    remind.go_on(house.con)
    look(house)
    assert not house.plan().missing and not left(house)


def test_one_that_fails_is_tried_again_later_and_not_at_once(house, monkeypatch):
    cut(house, monkeypatch, RuntimeError())
    assert "Sigue sola" in look(house) and house.plan().missing
    house.resumer._next = 0
    look(house)
    assert not house.plan().missing


def test_a_disk_is_followed_by_its_number_and_not_by_its_letter(monkeypatch, house):
    backup.fill(house.plan(), house.con)
    left = {"place": str(house.drive), "disk": "AB12"}
    root = house.drive.anchor
    monkeypatch.setattr(externals, "list_connected", lambda: {"FFFF": (root, "Another")})
    assert resume.find_place(left) is None
    monkeypatch.setattr(externals, "list_connected", lambda: {"AB12": (root, "Mine")})
    assert resume.find_place(left) == house.drive


def test_what_is_missing_or_damaged_is_repaired_when_the_disk_is_plugged_in(house):
    house.lib.copier.copy(house.plan(), True)
    house.lib.copier._thread.join()
    good = (house.copies / "a.png").read_bytes()
    at = (house.copies / "a.png").stat().st_mtime
    (house.copies / "a.png").write_bytes(good[:50])
    os.utime(house.copies / "a.png", (at, at))
    (house.copies / "b.png").unlink()
    (house.copies / "broken.jpg").write_bytes(b"edited by somebody")
    os.utime(house.copies / "broken.jpg", (1, 1))
    look(house)
    assert (house.copies / "a.png").read_bytes() == good and (house.copies / "b.png").exists()
    assert (house.copies / "broken.jpg").read_bytes() == b"edited by somebody"
    (house.copies / "b.png").unlink()
    look(house)
    assert not (house.copies / "b.png").exists(), "once each time that it is plugged in"


def test_a_damaged_one_is_not_repeated_but_repaired(house):
    house.lib.copier.copy(house.plan(), True)
    house.lib.copier._thread.join()
    good, stat = (house.copies / "a.png").read_bytes(), (house.copies / "a.png").stat()
    (house.copies / "a.png").write_bytes(good[:50])
    os.utime(house.copies / "a.png", (stat.st_atime, stat.st_mtime))
    assert not house.plan().missing
    house.lib.copier.copy(house.plan(), True)
    house.lib.copier._thread.join()
    assert (house.copies / "a.png").read_bytes() == good
    assert "1 estaba dañada y se ha vuelto a copiar" in house.lib.copier.text


def test_what_was_copied_just_before_the_cut_is_noted(house):
    backup.fill(house.plan(), house.con)
    file = house.drive / FOLDER / backup.LIST
    listed = json.loads(file.read_text("utf-8"))
    whole = dict(listed["files"])
    listed["files"].popitem()
    file.unlink()  # Windows does not write over a hidden one
    file.write_text(json.dumps(listed), "utf-8")
    backup.fill(house.plan(), house.con)
    assert json.loads(file.read_text("utf-8"))["files"].keys() == whole.keys()


def test_it_can_be_brought_up_to_date_with_one_button(house):
    resume.bring_up_to_date(house.lib, house.drive)
    assert "Conecta el disco" in look(house), "there is no copy there"
    remind.leave_left(house.con)
    plan = house.plan()
    plan.missing = plan.missing[:1]
    backup.fill(plan, house.con)
    resume.bring_up_to_date(house.lib, house.drive)
    look(house)
    assert not house.plan().missing and not left(house)


def test_what_was_already_there_counts(house):
    whole = house.plan()
    whole.missing = whole.missing[:1]
    backup.fill(whole, house.con)
    plan, copier = house.plan(), house.lib.copier
    assert plan.had == whole.missing[0].size and plan.had + plan.needed == whole.needed
    copier.copy(plan, True)
    copier._thread.join()
    assert copier.before == plan.had and copier.done == copier.total == whole.needed
    copier.step = ""
    assert copier.detail.startswith("3 de 3 fotos y v")


def test_a_disk_only_has_one_copy(house, monkeypatch):
    backup.fill(house.plan(), house.con)
    remind.note(house.con, remind.BACKUP, str(house.drive))
    other = house.drive / "more"
    other.mkdir()
    monkeypatch.setattr(backup, "_drive", lambda path: "")
    assert backup.look(house.con, other).folder == other / FOLDER
    monkeypatch.setattr(backup, "_drive", lambda path: "D:")
    assert backup.look(house.con, other).folder == house.drive / FOLDER


def test_the_names_can_be_stopped_and_leave_the_old_ones(house):
    backup.fill(house.plan(), house.con)
    names = next((house.drive / FOLDER / backup.NAMES).glob("*.db"))
    before, told = names.read_bytes(), []

    def stop(size: int) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        backup._copy_names(house.con, house.drive / FOLDER, stop, lambda *some: told.append(some))
        stop(0)  # a small one ends before it is asked
    assert names.read_bytes()[:12] == before[:12] and told


def test_what_was_stopped_at_the_very_end_does_not_begin_with_the_television(house, monkeypatch):
    copier, begun = house.lib.copier, []
    check = backup.check

    def stopped(*some):
        copier.stop()  # all is copied, and there is nothing left to cut
        return check(*some)

    monkeypatch.setattr(backup, "check", stopped)
    copier.after = lambda: begun.append(1)
    copier.copy(house.plan(), True)
    copier._thread.join()
    assert copier.text.startswith("Listo") and not begun
