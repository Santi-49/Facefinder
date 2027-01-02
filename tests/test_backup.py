"""The backup: nothing is lost, repeated, replaced or deleted, and everything comes back."""

import json
import os
import shutil
from pathlib import Path

import pytest

from facefinder import backup, db, move, vault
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


def test_a_photo_known_by_its_copy_in_another_computer_is_found(con, index, photos, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    before = backup.find_copied(con, drive)
    assert before
    with con:  # there it has other labels inside
        con.execute("UPDATE photos SET hash = randomblob(32) WHERE hash NOTNULL")
    assert backup.find_copied(con, drive) == before
    with con:  # it was changed later here
        con.execute("UPDATE files SET mtime = mtime + 9")
    assert not backup.find_copied(con, drive)


def test_a_photo_that_was_moved_is_not_copied_again(con, index, photos, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    (photos / "2012" / "a.png").rename(photos / "new name.png")
    index()
    plan, there = backup.look(con, drive), drive / FOLDER / PHOTOS / photos.name
    assert not plan.missing and list(plan.moves.values()) == [f"{photos.name}/new name.png"]
    moved = []
    backup.fill(plan, con, moved=moved.append)
    assert (there / "new name.png").exists() and not (there / "2012" / "a.png").exists()
    start = f"{FOLDER}/{PHOTOS}/{photos.name}"
    assert moved == [{f"{start}/2012/a.png": f"{start}/new name.png"}]
    again = backup.look(con, drive)
    assert not again.missing and not again.moves
    assert not backup.check(con, drive / FOLDER, lambda size: None).problems


def test_a_folder_that_is_renamed_is_renamed_in_the_copy(con, index, photos, drive):
    (photos / "2012" / "broken.jpg").unlink()  # it is not known what it has, so it would stay
    index()
    backup.fill(backup.look(con, drive), con)
    before = sorted(files(drive / FOLDER / PHOTOS).values())
    (photos / "2012").rename(photos / "Verano de 2012")
    index()
    backup.fill(backup.look(con, drive), con)
    there = drive / FOLDER / PHOTOS / photos.name
    assert [one.name for one in there.iterdir()] == ["Verano de 2012"], "none is left empty"
    assert sorted(files(there).values()) == before


def test_a_photo_that_is_also_where_it_was_keeps_its_name(con, index, photos, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    shutil.copy2(photos / "2012" / "a.png", photos / "twin.png")
    index()
    assert not backup.look(con, drive).moves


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
    shutil.copy2(photos / "2012" / "a.png", drive / "already here.png")
    backup.fill(backup.look(con, drive), con)
    name = next((drive / FOLDER / backup.NAMES).glob("*.db"))
    assert b"secret" not in name.read_bytes()

    home = tmp_path / "new"
    home.mkdir()
    fresh = db.connect(installed / "data" / "faces.db")
    folder = backup.find_copy(drive)
    vault.read_code(fresh, vault.write_code(con))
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


def test_the_names_are_closed_and_who_has_the_code_brings_them_back(
    con, index, photos, drive, tmp_path, installed
):
    index()
    con.execute("INSERT INTO people(id, name) VALUES (77, 'Ana')")
    con.execute("UPDATE faces SET person_id = 77, source = 'manual'")
    con.commit()
    code = vault.write_code(con)
    vault.keep_code(con)
    vault.renew(con)  # somebody left the house, and the code is still good
    assert vault.write_code(con) == code
    backup.fill(backup.look(con, drive), con)
    closed = next((drive / FOLDER / backup.NAMES).glob("*.db"))
    assert vault.is_sealed(closed) and b"SQLite" not in closed.read_bytes()
    assert "Va cifrado" in (drive / FOLDER / backup.README).read_text("utf-8")
    assert not backup.check(con, drive / FOLDER, lambda size: None).names
    fresh = db.connect(installed / "data" / "faces.db")
    home = tmp_path / "back"
    home.mkdir()
    with pytest.raises(backup.LockedError):
        backup.look_back(fresh, drive / FOLDER, home)
    assert vault.read_code(fresh, code)
    assert backup.bring_back(backup.look_back(fresh, drive / FOLDER, home), fresh)
    brought = db.connect(installed / "data" / move.BROUGHT)
    assert brought.execute("SELECT 1 FROM faces WHERE person_id = 77").fetchone()
    assert vault.write_code(brought) == code
    brought.close()
    fresh.close()
    closed.write_bytes(closed.read_bytes()[:-1])
    assert backup.check(con, drive / FOLDER, lambda size: None).names == [closed.name]
    backup.repair(backup.check(con, drive / FOLDER, lambda size: None), con)
    assert vault.is_sealed(closed)


def test_without_the_code_only_the_photos_come_back(con, index, photos, drive, tmp_path, installed):
    index()
    backup.fill(backup.look(con, drive), con)
    fresh, home = db.connect(installed / "data" / "faces.db"), tmp_path / "back"
    home.mkdir()
    plan = backup.look_back(fresh, drive / FOLDER, home, only_photos=True)
    assert not backup.bring_back(plan, fresh)
    assert files(home / backup.BACK / photos.name) == files(photos)
    fresh.close()


def test_the_names_of_an_older_copy_are_closed_without_copying_again(con, index, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    path = next((drive / FOLDER / backup.NAMES).glob("*.db"))
    vault.unseal_file(con, path, drive / "open.db")
    (drive / "open.db").replace(path)
    at = path.stat().st_mtime_ns
    assert backup.close_names(con, drive) and vault.is_sealed(path)
    assert path.stat().st_mtime_ns == at and [p.name for p in path.parent.iterdir()] == [path.name]
    assert not backup.check(con, drive / FOLDER, lambda size: None).names
    assert not backup.close_names(con, drive)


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


def spoil(path):
    """Change what is inside without changing the size nor the date, as a bad disk does."""
    stat = path.stat()
    path.write_bytes(bytes(reversed(path.read_bytes())))
    os.utime(path, (stat.st_atime, stat.st_mtime))


@pytest.fixture
def copied(con, index, photos, drive):
    index()
    backup.fill(backup.look(con, drive), con)
    return drive / FOLDER / PHOTOS / photos.name / "2012"


def full(con, drive, **more):
    return backup.check(con, drive / FOLDER, lambda size: None, **more)


def test_a_copy_that_is_well_says_so(con, copied, drive):
    before = files(drive)
    assert not backup.check(con, drive / FOLDER).problems
    found = full(con, drive)
    assert not found.problems and found.seen == 3 and not found.names and files(drive) == before
    # A disk that keeps the dates with another clock has changed nothing
    stat = (copied / "a.png").stat()
    os.utime(copied / "a.png", (stat.st_atime, stat.st_mtime + 3601))
    assert not full(con, drive).problems


def test_what_is_missing_damaged_or_changed_is_found_and_repaired(con, copied, drive, photos):
    originals = files(photos)
    (copied / "a.png").unlink()
    spoil(copied / "b.png")
    (copied / "broken.jpg").write_bytes(b"edited by somebody")
    os.utime(copied / "broken.jpg", (1, 1))
    spoilt, edited = (copied / "b.png").read_bytes(), (copied / "broken.jpg").read_bytes()
    quick = {Path(p.path).name: p.kind for p in backup.check(con, drive / FOLDER).problems}
    assert quick == {"a.png": backup.MISSING, "broken.jpg": backup.CHANGED}
    found = full(con, drive)
    kinds = {Path(p.path).name: p.kind for p in found.problems}
    assert kinds == quick | {"b.png": backup.DAMAGED} and len(found.fixable) == 3
    assert backup.repair(found, con) == 0
    assert files(copied.parent) == originals == files(photos)
    aside = files(drive / FOLDER / backup.ASIDE)
    assert sorted(aside.values()) == sorted([spoilt, edited])  # nothing is deleted
    assert not full(con, drive).problems and not backup.look(con, drive).missing


def test_what_is_ignored_is_not_told_until_it_changes_again(con, copied, drive, photos):
    (copied / "a.png").unlink()
    spoil(copied / "b.png")
    backup.ignore(full(con, drive))
    found = full(con, drive)
    assert not found.problems and found.ignored == 2
    assert not backup.look(con, drive).missing  # it was deleted on purpose
    con.execute("UPDATE files SET state = ?", (db.PENDING,))  # even if its contents are not known
    assert not backup.look(con, drive).missing
    assert len(full(con, drive, again=True).problems) == 2
    (copied / "b.png").write_bytes(b"and again")
    os.utime(copied / "b.png", (1, 1))
    assert [p.kind for p in full(con, drive).problems] == [backup.CHANGED]
    assert backup.repair(full(con, drive, again=True), con) == 0
    assert not full(con, drive).ignored and files(copied.parent) == files(photos)


def test_a_bad_original_never_goes_over_the_copy(con, copied, drive, photos):
    spoil(copied / "a.png")
    spoil(copied / "b.png")
    (photos / "2012" / "a.png").write_bytes(b"another picture")
    (photos / "2012" / "b.png").unlink()
    before = files(copied)
    found = full(con, drive)
    assert len(found.problems) == 2 and len(found.fixable) == 1
    assert backup.repair(found, con) == 2
    assert files(copied) == before and len(full(con, drive).problems) == 2


def test_a_repair_that_is_cut_loses_nothing(con, copied, drive):
    spoil(copied / "a.png")
    before = files(copied)

    def cut(size):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        backup.repair(full(con, drive), con, cut)
    assert files(copied) == before
    (copied / "a.png.new").write_bytes(b"left by a power cut")
    assert backup.repair(full(con, drive), con) == 0 and not full(con, drive).problems
    assert not list(drive.rglob("*.new"))


def test_damaged_names_are_made_again(con, copied, drive):
    names = next((drive / FOLDER / backup.NAMES).glob("*.db"))
    names.write_bytes(names.read_bytes()[:5000])
    found = full(con, drive)
    assert found.names == [names.name]
    assert backup.repair(found, con) == 0 and not full(con, drive).names
    assert (drive / FOLDER / backup.ASIDE / backup.NAMES / names.name).stat().st_size == 5000


def test_a_copy_that_lost_its_list_is_noted_again(con, copied, drive):
    (drive / FOLDER / backup.LIST).unlink()
    assert full(con, drive).seen == 3
    spoil(copied / "a.png")
    assert [p.kind for p in full(con, drive).problems] == [backup.DAMAGED]


def test_a_disk_that_already_has_the_photos_is_seen_without_opening_them(
    con, index, photos, drive, monkeypatch
):
    index()
    shutil.copytree(photos, drive / "mine")  # with their dates
    told = []
    with monkeypatch.context() as closed:
        closed.setattr(backup, "_same", lambda *_: pytest.fail("it was opened"))
        plan = backup.look(con, drive, going=lambda *done: told.append(done))
        assert not plan.missing and len(plan.outside) == 3 and told[0] == (0, 3)
    for path in (drive / "mine").rglob("*.*"):
        os.utime(path, (1, 1))  # then only what is inside can tell
    assert len(backup.look(con, drive).outside) == 3
    for path in (drive / "mine").rglob("*.*"):
        path.write_bytes(bytes(path.stat().st_size))
        os.utime(path, (1, 1))
    assert len(backup.look(con, drive).missing) == 3


def test_looking_at_a_disk_can_be_stopped(con, index, photos, drive):
    index()

    def stop(done: int, total: int) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        backup.look(con, drive, going=stop)
