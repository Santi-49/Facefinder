"""What the program does by itself, or says without being asked."""

import time

import pytest

from facefinder import backup, db, idle, remind
from facefinder.processing import Processor


@pytest.fixture
def work(con, tmp_path, monkeypatch):
    """What processes the photos, without doing it."""
    made = Processor(tmp_path / "faces.db", tmp_path, None)
    made.counts[db.PENDING] = 3
    made.did = []
    monkeypatch.setattr(made, "_index", lambda con: made.did.append(made._stop.wait(5)))
    return made


def test_the_new_photos_are_looked_at_only_while_nobody_is_there(con, work, monkeypatch):
    unused, plugged = 10, True
    monkeypatch.setattr(idle, "seconds_unused", lambda: unused)
    monkeypatch.setattr(idle, "is_plugged", lambda: plugged)
    idle.look(work, con)
    assert not work.running
    unused, plugged = 400, False
    idle.look(work, con)
    assert not work.running
    plugged = True
    idle.set_wanted(con, False)
    idle.look(work, con)
    assert not work.running
    idle.set_wanted(con, True)
    idle.look(work, con, can=False)
    assert not work.running
    idle.look(work, con)
    idle.look(work, con)
    assert work.running
    unused = 1  # somebody is back
    idle.look(work, con)
    work.wait()
    assert work.did == [True] and not work.paused  # it goes on another time
    work.start()  # what somebody begins is not stopped
    idle.look(work, con)
    assert work.running and not work.stopping
    work.stop()
    work.wait()
    unused = 400  # and what somebody pauses does not begin
    idle.look(work, con)
    assert not work.running


@pytest.fixture
def files(con):
    """Return a function that adds photos."""
    with con:
        con.execute("INSERT INTO folders(id, path) VALUES (77, '/none')")

    def add(many):
        with con:
            for _ in range(many):
                photo = con.execute("INSERT INTO photos(year) VALUES (2020)").lastrowid
                con.execute(
                    "INSERT INTO files(folder_id, path, photo_id) VALUES (77, ?, ?)",
                    (f"{photo}.jpg", photo),
                )

    return add


def test_the_backup_is_remembered_when_its_disk_is_there_or_it_is_very_old(
    con, files, tmp_path, monkeypatch
):
    assert remind.look(con) is None  # nobody has made one
    files(1)
    remind.note(con, remind.BACKUP, str(tmp_path))
    files(2)
    assert remind.look(con) is None  # another disk with the same letter
    (tmp_path / backup.FOLDER / backup.PHOTOS).mkdir(parents=True)
    told = remind.look(con)
    assert told.is_connected and "2 fotos nuevas" in told.text
    remind.put_off(con, told)
    assert remind.look(con) is None
    now = time.time() + 40 * remind.DAY
    monkeypatch.setattr(remind.time, "time", lambda: now)
    (tmp_path / backup.FOLDER / backup.PHOTOS).rmdir()
    assert remind.look(con) is None  # they are few
    files(300)
    told = remind.look(con)
    assert not told.is_connected and "302" in told.title and "40 días" in told.text


def test_the_disk_of_the_television_is_remembered_until_it_is_not_used(con, saver, files):
    saver.use_disk(True)
    saver.hear_disk({"copied": 5, "total": 9})
    assert not db.read_setting(con, remind.TELEVISION, {})
    saver.hear_disk({"copied": 9, "total": 9})
    last = db.read_setting(con, remind.TELEVISION, {})
    assert last["file"] == remind.last_file(con)
    saver.use_disk(False)
    assert not db.read_setting(con, remind.TELEVISION, {})
