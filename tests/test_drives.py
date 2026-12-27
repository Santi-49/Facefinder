"""A drive that fails gives errors where one that is not connected only says no."""

from pathlib import Path

import pytest

from facefinder import folders
from facefinder.disk import DiskError, look
from facefinder.index import scan_folders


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
