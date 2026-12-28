"""A drive that fails gives errors where one that is not connected only says no."""

import sys
import threading
from pathlib import Path

import pytest

from facefinder import db, drives, folders
from facefinder.disk import DiskError, look
from facefinder.index import scan_folders
from facefinder.processing import Processor


@pytest.fixture
def broken(con, photos, index, monkeypatch):
    """The drive of the photos, that was well and now Windows does not know what it is."""
    index()

    def fail(what):
        def asked(path, *args, **kwargs):
            if path == photos or photos in path.parents:
                raise OSError(5, "The volume does not contain a recognised file system")
            return what(path, *args, **kwargs)

        return asked

    for name in ("exists", "is_dir", "is_file", "resolve", "stat", "open", "is_mount"):
        monkeypatch.setattr(Path, name, fail(getattr(Path, name)))
    return photos


def test_the_folders_of_a_broken_drive_are_like_those_of_one_unplugged(con, broken, tmp_path):
    before = states(con)
    (folder,) = folders.list_folders(con)
    assert folder.path == broken and not folder.found
    assert folders.find_absent([broken]) == [broken]
    scan_folders(con)
    assert states(con) == before


def test_nothing_is_written_in_a_broken_drive_either(con, broken, tmp_path):
    assert folders.is_theirs(con, broken / "album")
    assert not folders.is_theirs(con, tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        folders.add_folder(con, broken / "2014")
    with pytest.raises(DiskError):
        look(broken, None)


def states(con):
    return con.execute("SELECT id, state FROM files ORDER BY id").fetchall()


def test_a_drive_that_is_left_is_like_an_unplugged_one_until_it_comes_back(
    con, photos, index, monkeypatch, tmp_path
):
    monkeypatch.setattr(drives, "_left", set())
    index()
    photo = con.execute("SELECT photo_id FROM files").fetchone()[0]
    assert index.media.original(photo)
    before = states(con)
    drives.leave(photos)
    (folder,) = folders.list_folders(con)
    assert not folder.found and drives.is_left(photos / "a.jpg")
    assert index.media.original(photo) is None
    scan_folders(con)
    with con:
        con.execute("UPDATE files SET state = ?", (db.PENDING,))
    index()
    assert {state for _, state in states(con)} == {db.PENDING}  # they are not damaged
    drives.look_for_unplugged()
    assert drives.is_left(photos)  # it is still there
    monkeypatch.setattr(Path, "exists", lambda path: False)
    drives.look_for_unplugged()
    monkeypatch.undo()
    assert not drives.is_left(photos)
    index()
    assert states(con) == before


def test_the_work_leaves_a_drive_and_goes_on_later(con, tmp_path, index):
    work = Processor(tmp_path / "faces.db", tmp_path, index.media)
    reading, looked = threading.Event(), threading.Event()

    def read(own):
        work.state = "indexing"
        reading.set()
        work._stop.wait(10)
        work._remember(own, processing=0)
        work.state = "recognising"
        looked.wait(10)

    work._launch(read)
    reading.wait(5)
    work.let_go()
    assert work.running and not work.stopping  # it does not wait for what does not read
    looked.set()
    work.wait()
    row = con.execute("SELECT value FROM settings WHERE key = 'processing'").fetchone()
    assert int(row[0]) == 1


def test_only_what_can_be_unplugged_is_ejected():
    assert not drives.is_external(Path(sys.executable).parents[-1])
    assert not drives.eject(Path("somewhere"))
