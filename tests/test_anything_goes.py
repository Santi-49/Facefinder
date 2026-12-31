"""What people do with their photos and disks at the worst moment. Each one was broken once."""

import ctypes
import hashlib
import os
import random
import sys
from pathlib import Path

import pytest
from conftest import PNG

from facefinder import backup, choice, db, folders, people
from facefinder import index as indexing
from facefinder.backup import FOLDER, PHOTOS
from facefinder.index import scan_folders


@pytest.fixture(autouse=True)
def with_room(monkeypatch):
    monkeypatch.setattr(backup, "FREE", 0)


@pytest.fixture
def drive(tmp_path):
    (tmp_path / "drive").mkdir()
    return tmp_path / "drive"


def put(path: Path, colour: int) -> None:
    """Write a photo, with a date that no other one has."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG(colour))
    os.utime(path, (1_600_000_000 + 10 * colour,) * 2)


def name(con, path: str, who: str) -> None:
    row = con.execute(
        "SELECT f.id FROM faces f JOIN files x ON x.photo_id = f.photo_id WHERE x.path = ?",
        (path,),
    )
    people.move(con, [row.fetchone()[0]], who)


def look(con) -> dict[str, tuple[str, str | None]]:
    """Return what each photo is, by its contents, and who is in it."""
    rows = con.execute(
        "SELECT x.path, p.hash, n.name FROM files x JOIN photos p ON p.id = x.photo_id"
        " JOIN folders d ON d.id = x.folder_id AND d.active"
        " LEFT JOIN faces f ON f.photo_id = p.id LEFT JOIN people n ON n.id = f.person_id"
        " WHERE x.state = ?", (db.DONE,),
    )  # fmt: skip
    return {path: (digest.hex(), who) for path, digest, who in rows}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def two(con, photos, index):
    """Return the folder of two photos, with somebody in each one."""
    folder = photos / "2012"
    (folder / "broken.jpg").unlink()
    put(folder / "a.png", 0), put(folder / "b.png", 100)
    index()
    name(con, "2012/a.png", "Ana"), name(con, "2012/b.png", "Ben")
    return folder


def test_two_photos_that_change_places_keep_their_people(con, two, index):
    (two / "a.png").rename(two / "other")
    (two / "b.png").rename(two / "a.png")
    (two / "other").rename(two / "b.png")
    index()
    seen = look(con)
    assert {path: who for path, (_, who) in seen.items()} == {
        "2012/a.png": "Ben", "2012/b.png": "Ana"
    }  # fmt: skip
    assert all(seen[f"2012/{n}"][0] == digest(two / n) for n in ("a.png", "b.png"))


def test_the_original_that_is_kept_after_an_edit_keeps_its_people(con, two, index):
    (two / "a.png").rename(two / "z original.png")
    put(two / "a.png", 200)
    index()
    assert look(con)["2012/z original.png"] == (digest(two / "z original.png"), "Ana")


def test_a_copy_that_was_away_is_not_taken_for_the_one_that_was_edited(con, two, index):
    (two / "c.png").write_bytes((two / "a.png").read_bytes())
    os.utime(two / "c.png", (1_600_000_000,) * 2)
    index()
    away = (two / "c.png").rename(two.parent.parent / "c.png")
    index()
    put(two / "a.png", 200)
    index()
    away.rename(two / "c.png")
    index()
    assert look(con)["2012/c.png"][0] == digest(two / "c.png") != look(con)["2012/a.png"][0]


def test_an_edited_photo_is_not_seen_as_it_was(con, two, index):
    photo = con.execute("SELECT photo_id FROM files WHERE path = '2012/a.png'").fetchone()[0]
    before = index.media.get("preview", photo).read_bytes()
    put(two / "a.png", 200)
    index()
    assert index.media.get("preview", photo).read_bytes() != before


def test_a_folder_that_was_emptied_has_no_photos_left(con, two, index):
    for path in list(two.iterdir()):
        path.unlink()
    two.rmdir()
    index()
    assert not look(con)


def test_what_phones_hide_with_a_dot_is_not_shown(con, two, index):
    put(two / ".trashed-1700000000-c.png", 150)
    (two / "._a.png").write_bytes(b"of a Mac")
    assert index() == 0 and len(look(con)) == 2


def test_a_folder_never_ends_up_inside_another(con, photos, tmp_path):
    other = tmp_path / "phone"
    put(other / "x" / "c.png", 150)
    folders.add_folder(con, photos)
    folders.add_folder(con, other)
    one, phone = folders.list_folders(con)
    for wrong in (photos / "2012", photos):
        with pytest.raises(ValueError):
            folders.move_folder(con, phone.id, wrong)
    folders.remove_folder(con, one.id)
    folders.add_folder(con, photos / "2012")
    with pytest.raises(ValueError):  # the button to undo it was still there
        folders.restore_folder(con, one.id)
    folders.move_folder(con, phone.id, photos.parent / "phone" / "x")
    # A place that was used before and then removed
    folders.remove_folder(con, folders.list_folders(con)[-1].id)
    folders.move_folder(con, phone.id, photos)
    assert [one.path for one in folders.list_folders(con)] == [photos]


def test_the_halves_of_a_copy_cut_by_the_power_do_not_stay(con, two, index, drive):
    backup.fill(backup.look(con, drive), con)
    half = drive / FOLDER / PHOTOS / "a photo that is gone.png.part"
    half.write_bytes(b"half")
    mine = half.with_name("notes.part")
    mine.write_bytes(b"of the user")
    backup.fill(backup.look(con, drive), con)
    assert not half.exists() and mine.exists()


def test_a_photo_already_in_the_disk_is_copied_once_it_is_edited(con, two, index, drive):
    photo = two / "a.png"
    (drive / "old").mkdir()
    (drive / "old" / "a.png").write_bytes(photo.read_bytes())
    os.utime(drive / "old" / "a.png", (photo.stat().st_mtime,) * 2)
    assert backup.look(con, drive).outside
    backup.fill(backup.look(con, drive), con)
    data = bytearray(photo.read_bytes())
    data[-20] ^= 1  # the same size, as when only its date is corrected
    photo.write_bytes(data)
    index()
    backup.fill(backup.look(con, drive), con)
    kept = (drive / FOLDER / PHOTOS).rglob("*.png")
    assert bytes(data) in [path.read_bytes() for path in kept]


def test_a_copy_cut_while_it_renames_misses_nothing(con, two, index, drive):
    backup.fill(backup.look(con, drive), con)
    before = (drive / FOLDER / backup.LIST).read_bytes()
    (two / "a.png").rename(two / "renamed.png")
    index()
    backup.fill(backup.look(con, drive), con)
    (drive / FOLDER / backup.LIST).unlink()  # Windows does not write over what is hidden
    (drive / FOLDER / backup.LIST).write_bytes(before)  # it had no time to write it
    backup.fill(backup.look(con, drive), con)
    assert not backup.check(con, drive / FOLDER, lambda size: None).problems


@pytest.mark.parametrize("seed", range(12))
def test_in_any_order_each_photo_is_what_its_file_has(con, two, index, seed):
    """Whatever is done to the files, and whenever they are looked at."""
    chance, colour = random.Random(seed), iter(range(1, 90))
    for _ in range(40):
        files = [path for path in two.parent.rglob("*") if path.is_file()]
        one = chance.choice(files or [two / "a.png"])
        act = chance.choice(["new", "edit", "move", "swap", "delete", "spoil", "hide", "look"])
        other = two.parent / chance.choice(["2012", "2015/trip"]) / f"{chance.randrange(5)}.png"
        if act == "new" and not other.exists():
            put(other, next(colour))
        elif act == "look":
            index()
        elif one.exists():
            if act == "edit":
                put(one, next(colour))
            elif act == "delete":
                one.unlink()
            elif act == "spoil":
                one.write_bytes(b"spoilt")
            elif act == "hide":
                one.replace(one.with_name("." + one.name.lstrip(".")))
            elif act == "move" and not other.exists():
                other.parent.mkdir(parents=True, exist_ok=True)
                one.rename(other)
            elif act == "swap":
                other = chance.choice(files)
                if other != one:
                    one.rename(two.parent / "aside")
                    other.rename(one)
                    (two.parent / "aside").rename(other)
    two.mkdir(exist_ok=True)
    index()
    scan_folders(con)
    there = {
        path.relative_to(two.parent).as_posix(): digest(path)
        for path in two.parent.rglob("*.png")
        if not path.name.startswith(".") and path.read_bytes() != b"spoilt"
    }
    assert {path: hashed for path, (hashed, _) in look(con).items()} == there


# What the user hides in Windows is not seen, but it is still in the backup


@pytest.fixture
def conceal(monkeypatch):
    """Return how to hide something, or to show it again. Out of Windows it is only noted."""
    if sys.platform == "win32":

        def mark(path, hidden=True):
            assert ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x2 if hidden else 0x80)

        return mark
    away = set()
    monkeypatch.setattr(indexing, "is_concealed", lambda entry: entry.path in away)
    return lambda path, hidden=True: (away.add if hidden else away.discard)(str(path))


def kept(place) -> set[str]:
    return {digest(path) for path in (place / FOLDER / PHOTOS).rglob("*.png")}


def fill(con, place) -> None:
    backup.fill(backup.look(con, place), con)


def seen(con) -> int:
    return con.execute("SELECT COUNT(*) FROM album").fetchone()[0]


def test_a_hidden_photo_is_not_seen_but_is_kept(con, two, index, drive, conceal):
    conceal(two / "a.png")
    assert index() == 0
    assert set(look(con)) == {"2012/b.png"} and seen(con) == 1
    assert not db.files_of(con, 1) or not db.files_of(con, 2)
    assert choice.weigh_copy(con, choice.Choice())[0] == 2
    fill(con, drive)
    assert kept(drive) == {digest(two / "a.png"), digest(two / "b.png")}
    fill(con, drive)  # and it does not go away the next time
    assert len(kept(drive)) == 2 and not backup.look(con, drive).missing
    conceal(two / "a.png", False)
    assert index() == 0  # there is nothing to process again
    assert look(con)["2012/a.png"][1] == "Ana"


def test_all_that_is_inside_a_hidden_folder_is_hidden(con, two, index, drive, conceal):
    put(two / "trip" / "c.png", 150)
    conceal(two)
    assert index() == 0 and not look(con) and seen(con) == 0
    fill(con, drive)
    assert len(kept(drive)) == 3
    conceal(two, False)
    assert index() == 1  # the one that was never seen
    assert len(look(con)) == 3


def test_a_hidden_photo_that_changes_is_kept_as_it_is_now(con, two, index, drive, conceal):
    conceal(two / "a.png")
    index()
    fill(con, drive)
    (two / "a.png").unlink()  # Windows does not write over what is hidden
    put(two / "a.png", 200)
    conceal(two / "a.png")
    index()
    fill(con, drive)
    assert digest(two / "a.png") in kept(drive)
    conceal(two / "a.png", False)
    assert index() == 1
    assert look(con)["2012/a.png"][0] == digest(two / "a.png")


def test_a_hidden_photo_can_be_moved_or_deleted(con, two, index, drive, conceal):
    (two.parent / "2015").mkdir()
    conceal(two / "a.png")
    index()
    os.replace(two / "a.png", two.parent / "2015" / "a.png")
    conceal(two.parent / "2015")
    index()
    assert not [path for path in look(con) if path.endswith("a.png")]
    conceal(two.parent / "2015", False)
    conceal(two.parent / "2015" / "a.png", False)
    assert index() == 0 and look(con)["2015/a.png"][1] == "Ana"
    conceal(two.parent / "2015" / "a.png")
    index()
    (two.parent / "2015" / "a.png").unlink()
    index()
    assert not con.execute("SELECT 1 FROM concealed").fetchone()
    fill(con, drive)
    assert kept(drive) == {digest(two / "b.png")}


def test_a_copy_that_is_not_hidden_is_still_seen(con, two, index, conceal):
    (two / "c.png").write_bytes((two / "a.png").read_bytes())
    index()
    conceal(two / "a.png")
    index()
    assert look(con)["2012/c.png"][1] == "Ana" and seen(con) == 2
    put(two / "c.png", 200)  # the hidden one is not taken for it
    index()
    conceal(two / "a.png", False)
    index()
    assert look(con)["2012/a.png"][0] == digest(two / "a.png") != look(con)["2012/c.png"][0]


def test_what_is_left_out_is_not_in_the_copy_although_it_is_hidden(con, two, index, drive, conceal):
    conceal(two / "a.png")
    index()
    folder = folders.list_folders(con)[0].id
    folders.set_ignored(con, folder, "2012", True)
    index()
    fill(con, drive)
    assert not kept(drive)
    folders.set_ignored(con, folder, "2012", False)
    index()
    assert set(look(con)) == {"2012/b.png"}
