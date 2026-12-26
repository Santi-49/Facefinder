"""The backup: nothing is lost, repeated, replaced or deleted, and everything comes back."""

import json
import shutil

import pytest

from facefinder import backup, db, move
from facefinder.backup import FOLDER, PHOTOS
from facefinder.folders import add_folder
from facefinder.index import list_files, scan_folders


@pytest.fixture(autouse=True)
def with_room(monkeypatch):
    monkeypatch.setattr(backup, "FREE", 0)


@pytest.fixture
def drive(tmp_path):
    folder = tmp_path / "drive"
    folder.mkdir()
    return folder


def files(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_it_copies_the_originals_and_nothing_twice(con, index, photos, drive):
    index()
    (drive / "other.txt").write_text("mine")
    before = files(photos)
    plan = backup.look(con, drive)
    assert len(plan.missing) == 3 and files(drive).keys() == {
        (drive / "other.txt").relative_to(drive)
    }
    assert backup.fill(plan, con) == 0
    assert files(drive / FOLDER / PHOTOS / photos.name) == before == files(photos)
    assert (drive / "other.txt").read_text() == "mine"
    again = backup.look(con, drive)
    assert not again.missing and again.there == 3
    (drive / FOLDER / backup.LIST).unlink()  # then the files are compared
    assert backup.look(con, drive).there == 3


def test_what_is_deleted_or_changed_stays_in_the_copy(con, index, photos, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    before = files(drive / FOLDER / PHOTOS)
    (photos / "2012" / "a.png").unlink()
    (photos / "2012" / "b.png").write_bytes(b"another picture")
    scan_folders(con)
    backup.fill(backup.look(con, drive), con)
    after = files(drive / FOLDER / PHOTOS)
    assert before.items() <= after.items()
    new = after.keys() - before.keys()
    assert [path.name for path in new] == ["b (2).png"]
    assert not backup.look(con, drive).missing


def test_a_photo_that_was_moved_is_not_copied_again(con, index, photos, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    (photos / "2012" / "a.png").rename(photos / "new name.png")
    index()
    assert not backup.look(con, drive).missing


def test_what_the_disk_already_has_is_only_copied_if_a_whole_copy_is_wanted(
    con, index, photos, drive
):
    index()
    shutil.copytree(photos, drive / "old")
    plan = backup.look(con, drive)
    assert not plan.missing and len(plan.outside) == 3 and not plan.only_here
    assert len(backup.look(con, drive, whole=True).missing) == 3


def test_a_disk_with_the_only_photos_says_so(con, index, drive, photos, monkeypatch):
    shutil.move(photos, drive / "mine")
    con.execute("UPDATE folders SET path = ?", (str(drive),))
    index()
    with pytest.raises(backup.BackupError):  # not among the photos
        backup.look(con, drive / "mine")
    with pytest.raises(backup.BackupError):
        backup.look(con, drive)
    monkeypatch.setattr(backup.Path, "is_mount", lambda path: path.name == "drive")
    assert backup.look(con, drive).only_here == 3
    backup.fill(backup.look(con, drive, whole=True), con)
    assert len(list_files(drive)[0]) == 3  # and the copy is not taken for more photos


def test_it_goes_on_after_being_cut(con, index, drive):
    index()

    def cut(size):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        backup.fill(backup.look(con, drive), con, cut)
    assert not list(drive.rglob("*.part"))
    backup.fill(backup.look(con, drive), con)
    assert not backup.look(con, drive).missing


def test_a_full_disk_says_what_is_missing(con, index, drive, monkeypatch):
    index()
    plan = backup.look(con, drive)
    monkeypatch.setattr(backup, "FREE", 10**18)
    assert not plan.fits
    with pytest.raises(backup.BackupError, match="Faltan 3"):
        backup.fill(plan, con)


def test_only_some_folders_or_photos(con, index, drive, tmp_path, photos):
    index()
    more = tmp_path / "more"
    more.mkdir()
    (more / "c.png").write_bytes(b"c")
    add_folder(con, more)
    scan_folders(con)
    assert len(backup.look(con, drive).missing) == 4
    folder = con.execute("SELECT id FROM folders WHERE path LIKE '%more'").fetchone()
    assert [item.target for item in backup.look(con, drive, folders=folder).missing] == [
        "more/c.png"
    ]
    photo = db.all_photos(con)[0].id
    assert len(backup.look(con, drive, photos=[photo]).missing) == 1


def test_the_photos_of_an_unplugged_disk_are_counted(con, index, drive, photos):
    index()
    photos.rename(photos.with_name("elsewhere"))
    plan = backup.look(con, drive)
    assert plan.away == 3 and not plan.missing


def test_two_folders_with_the_same_name_do_not_mix(con, index, drive, tmp_path, photos):
    index()
    other = tmp_path / "x" / photos.name
    (other / "2012").mkdir(parents=True)
    (other / "2012" / "a.png").write_bytes(b"not the same")
    add_folder(con, other)
    scan_folders(con)
    backup.fill(backup.look(con, drive), con)
    assert len(list_files(drive / FOLDER / PHOTOS)[0]) == 4


def test_everything_comes_back_to_a_new_computer(con, index, photos, drive, tmp_path, installed):
    index()
    con.execute("INSERT INTO people(id, name) VALUES (77, 'Ana')")
    con.execute("UPDATE faces SET person_id = 77, source = 'manual'")
    con.execute("INSERT INTO settings VALUES ('pairs', '{\"secret\": 1}')")
    con.commit()
    shutil.copyfile(photos / "2012" / "a.png", drive / "already here.png")
    backup.fill(backup.look(con, drive), con)
    name = next((drive / FOLDER / backup.NAMES).glob("*.db"))
    assert b"secret" not in name.read_bytes()

    home = tmp_path / "new"
    home.mkdir()
    fresh = db.connect(installed / "data" / "faces.db")
    folder = backup.find_copy(drive)
    plan = backup.look_back(fresh, folder, home)
    assert len(plan.files) == 3 and not plan.lost
    assert backup.bring_back(plan, fresh)
    assert files(home / backup.BACK / photos.name) == files(photos)
    move.finish(fresh)  # when it opens again
    scan_folders(fresh)
    assert {p.file.exists() for p in db.all_photos(fresh)} == {True}
    assert not fresh.execute("SELECT 1 FROM files WHERE state = ?", (db.PENDING,)).fetchone()
    assert fresh.execute("SELECT COUNT(*) FROM faces WHERE person_id = 77").fetchone()[0] == 2
    fresh.close()


def test_coming_back_replaces_nothing(con, index, photos, drive, tmp_path):
    index()
    backup.fill(backup.look(con, drive), con)
    home = tmp_path / "home"
    mine = home / backup.BACK / photos.name / "2012" / "a.png"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"mine")
    plan = backup.look_back(con, drive / FOLDER, home)
    assert not backup.bring_back(plan, con)  # this library already has names
    assert mine.read_bytes() == b"mine"
    assert mine.with_name("a (2).png").read_bytes() == (photos / "2012" / "a.png").read_bytes()


def test_the_list_says_where_everything_is(con, index, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    listed = json.loads((drive / FOLDER / backup.LIST).read_text("utf-8"))
    assert len(listed["files"]) == 3 and all(len(one[2]) == 64 for one in listed["files"].values())
