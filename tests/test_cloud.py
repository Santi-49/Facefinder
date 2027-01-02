"""The photos of the other computers are found and seen here, and nothing else is done with them."""

import json
import shutil

import cv2
from conftest import FakeEngine, FakeLooker
from test_only_some import three  # noqa: F401
from test_safe import certificates, join, pair  # noqa: F401
from test_share import House, face, house  # noqa: F401

from facefinder import backup, cloud, db, identify, people, share, stock, sync
from facefinder.folders import add_folder, list_folders
from facefinder.index import index_photos, progress, scan_folders
from facefinder.media import Media
from facefinder.saver import Saver, load_photos


def go_without(house: House) -> None:  # noqa: F811
    """The second computer has none of the photos, and hears of them."""
    folder = house.two.con.execute("SELECT id FROM folders WHERE active").fetchone()[0]
    with house.two.con as con:
        con.execute("DELETE FROM files")
        con.execute("DELETE FROM photos")
        con.execute("DELETE FROM folders WHERE id = ?", (folder,))
    house.two.sharing.round()
    house.two.sharing.round()


def names(photos) -> set[str]:
    return {photo.file.name for photo in photos}


def test_what_another_one_has_is_found_here(house):  # noqa: F811
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    go_without(house)
    con = house.two.con
    found = db.all_photos(con)
    assert names(found) == {"a.png", "b.png"} and all(photo.is_away for photo in found)
    ana = next(person for person in db.list_people(con) if person.name == "Ana")
    assert names(db.find_photos(con, [ana.id])) == {"a.png"} and ana.photos == 1
    assert [one for one, _ in house.two.sharing.find_holders(found[0].id)] == ["one"]
    assert con.execute("SELECT COUNT(*) FROM looks").fetchone() == (2,)


def test_it_says_what_depends_on_another_computer(house):  # noqa: F811
    assert house.two.sharing.count_missing().get("one", (0, 0)) == (0, 0)
    go_without(house)
    assert house.two.sharing.count_missing() == {"one": (2, 2)}


def test_it_is_not_used_for_anything_else(house, tmp_path):  # noqa: F811
    go_without(house)
    con = house.two.con
    assert list_folders(con) == [] and not any(progress(con).values())
    Saver(house.two.sharing._database, house.two.media)  # it makes its own tables
    assert load_photos(con, [person.id for person in db.list_people(con)], anyone=True) == {}
    assert stock.list_shared(con, set()) == [] and share.list_pending(con) == []
    assert not share.Known(con)._files
    assert con.execute("SELECT COUNT(*) FROM album").fetchone() == (0,)
    (tmp_path / "disk").mkdir()
    assert backup.look(con, tmp_path / "disk").needed == 0
    assert sync.find_private(con) == (set(), set())


def test_it_goes_when_it_is_not_there_any_more(house):  # noqa: F811
    go_without(house)
    two, con = house.two.sharing, house.two.con
    with house.one.con as one:
        one.execute("UPDATE files SET state = ? WHERE path LIKE '%a.png'", (db.MISSING,))
    two._stocked = {one: (mark, -1e9) for one, (mark, _) in two._stocked.items()}
    two.round()
    assert names(db.all_photos(con)) == {"b.png"}
    two.part("one")
    two.round()
    assert db.all_photos(con) == [] and con.execute("SELECT COUNT(*) FROM faces").fetchone() == (0,)


def test_what_is_not_shared_any_more_goes_at_once(house):  # noqa: F811
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    go_without(house)
    one, two, con = house.one.sharing, house.two.sharing, house.two.con
    assert names(db.all_photos(con)) == {"a.png", "b.png"}
    folder = list_folders(house.one.con)[0].id
    two.busy = lambda: True  # it does not wait for the work of this one
    one.share_with(folder, [])
    two.round()
    assert db.all_photos(con) == [] and two.list_held() == set()
    one.round()
    two.round()
    # Nothing is lost where the photos are
    assert names(db.all_photos(house.one.con)) == {"a.png", "b.png"}
    assert house.who(house.one) == {("2012/a.png", "Ana")}
    assert all(path.exists() for path in (house.one.folder / "2012").iterdir())
    two.busy = lambda: False
    one.share_with(folder, None)
    two.round()
    assert names(db.all_photos(con)) == {"a.png", "b.png"}
    assert ("2012/a.png", "Ana") in house.who(house.two)


def test_who_cannot_ask_is_told_what_is_not_shared_any_more(house):  # noqa: F811
    """Windows lets the second computer call the first one, and not the other way round."""
    assert house.bring() == 2
    one, two = house.one.sharing, house.two.sharing
    listed = two.tell_stock(house.two.con)

    def ask(hashes):
        found = [stock.list_files(house.two.con, digest) for digest in hashes]
        return [share.pack(house.two.con, photo) | {"files": files} for photo, files in found]

    with house.one.con as con:
        con.execute("DELETE FROM files")
        con.execute("DELETE FROM photos")
    one.stock.fill([], listed["photos"], ask, lambda: True)
    one.keep_stock(house.one.con, "two", "Portatil", listed)
    assert names(db.all_photos(house.one.con)) == {"a.png", "b.png"}
    one._deaf.add("two")
    folder = list_folders(house.two.con)[0].id
    two.share_with(folder, [])
    two.round()
    assert db.all_photos(house.one.con) == []
    assert names(db.all_photos(house.two.con)) >= {"a.png", "b.png"}
    house.asked.clear()
    two.round()
    assert "stock" not in house.asked  # it is told once
    two.share_with(folder, None)
    two.round()
    assert names(db.all_photos(house.one.con)) == {"a.png", "b.png"}


def test_the_user_may_not_want_it(house):  # noqa: F811
    with house.two.con as con:
        con.execute("INSERT INTO settings VALUES (?, 'false')", (share.HOUSE_PHOTOS,))
    go_without(house)
    assert db.all_photos(house.two.con) == []


def test_its_own_file_counts_when_it_comes(house):  # noqa: F811
    go_without(house)
    con = house.two.con
    add_folder(con, house.two.folder)
    scan_folders(con)
    assert house.bring() == 2
    assert not any(photo.is_away for photo in db.all_photos(con))
    two = house.two.sharing
    two._stocked = {one: ("", -1e9) for one in two._stocked}
    two.round()
    assert not con.execute("SELECT 1 FROM files WHERE state = ?", (db.HOUSE,)).fetchall()
    assert len(db.all_photos(con)) == 2


def test_two_photos_may_have_the_same_name(house):  # noqa: F811
    names_ = {"2012/a.png"}
    assert cloud._free("2012/a.png", names_) == "2012/a (2).png"
    assert cloud._free("2012/b.png", names_) == "2012/b.png"


def test_what_is_only_for_this_one_is_seen_here_and_nowhere_else(three):  # noqa: F811
    folders = {str(three.folder): ["two"]}
    with three.one.con as con:
        con.execute(
            "INSERT INTO settings VALUES (?, ?)", (sync.PRIVATE, json.dumps([three.folder]))
        )
        con.execute("INSERT INTO settings VALUES (?, ?)", (sync.SOME, json.dumps(folders)))
    three.meet()
    seen = {name: names(db.all_photos(one.con)) for name, one in three.all.items()}
    assert "party.png" in seen["two"] and "party.png" not in seen["three"]
    assert not three.knows("three")


def test_the_pictures_come_when_they_are_needed(pair, photos, tmp_path):  # noqa: F811

    join(pair)
    pair.update()
    medias = [Media(tmp_path / f"{name}.db", tmp_path / f"{name}-cache") for name in ("one", "two")]
    pair.one._media, pair.two._media = medias
    medias[1].away = pair.two.bring_picture
    one, two = (db.connect(tmp_path / f"{name}.db") for name in ("one", "two"))
    shutil.copytree(photos, tmp_path / "theirs")
    add_folder(one, tmp_path / "theirs")
    scan_folders(one)
    list(index_photos(one, FakeEngine(), FakeLooker(), medias[0]))
    pair.two._old.clear()
    pair.two.round()
    pair.two.round()
    photo = next(photo for photo in db.all_photos(two) if photo.path.endswith("a.png"))
    assert photo.is_away and pair.two.is_near(photo.id)
    for kind in ("thumb", "preview"):
        assert cv2.imread(str(medias[1].get(kind, photo.id))) is not None
    mine = two.execute("SELECT id FROM faces WHERE photo_id = ?", (photo.id,)).fetchone()[0]
    assert cv2.imread(str(medias[1].get("face", mine))) is not None
    target = tmp_path / "copy.png"
    assert pair.two.bring_picture("file", photo.id, target) == b""
    assert target.read_bytes() == (tmp_path / "theirs" / "2012" / "a.png").read_bytes()
    # Neither is it copied by itself, only if its folder is chosen
    disk, chosen = tmp_path / "disk", cloud.list_house_folders(two)
    disk.mkdir()
    assert [(one.name, one.photos, one.is_only_ours) for one in chosen] == [("theirs", 2, False)]
    assert not backup.look(two, disk).missing
    assert backup.look(two, disk, [chosen[0].id]).away == 2  # that computer is off
    plan = backup.look(two, disk, [chosen[0].id], near=pair.two.list_near())
    assert len(plan.missing) == 2 and backup.fill(plan, two, bring=pair.two.bring_picture) == 0
    copied = {file.name: file.read_bytes() for file in disk.rglob("*.png")}
    assert copied["a.png"] == target.read_bytes() and len(copied) == 2
    again = backup.look(two, disk, [chosen[0].id], near=pair.two.list_near())
    assert again.there == 2 and not again.missing
    # Not what it does not share, although it knows how it is called
    folder = one.execute("SELECT id FROM folders WHERE active").fetchone()[0]
    with one:
        one.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                    (sync.PRIVATE, json.dumps([folder])))  # fmt: skip
    assert pair.two.bring_picture("preview", photo.id) is None
    pair.two._off.add("one")
    assert not pair.two.is_near(photo.id) and pair.two.bring_picture("thumb", photo.id) is None
    one.close()
    two.close()


def test_with_its_own_disk_broken_another_computer_gives_them(pair, photos, tmp_path):  # noqa: F811
    join(pair)
    pair.update()
    cons, medias = [], []
    for name in ("one", "two"):
        folder = tmp_path / f"disk-{name}"
        shutil.copytree(photos, folder)
        con, media = db.connect(tmp_path / f"{name}.db"), Media(tmp_path / f"{name}.db", folder)
        add_folder(con, folder)
        scan_folders(con)
        list(index_photos(con, FakeEngine(), FakeLooker(), media))
        cons.append(con)
        medias.append(Media(tmp_path / f"{name}.db", tmp_path / f"{name}-small"))
    pair.one._media, pair.two._media = medias
    medias[1].away = pair.two.bring_picture
    pair.two._old.clear()
    pair.two.round()
    shutil.rmtree(tmp_path / "disk-two")
    photo = db.all_photos(cons[1])[0]
    assert not photo.is_away and medias[1].get("preview", photo.id)
    (tmp_path / "usb").mkdir()
    assert backup.look(cons[1], tmp_path / "usb").away >= 2
    plan = backup.look(cons[1], tmp_path / "usb", near=pair.two.list_near())
    assert len(plan.missing) == 2
    assert backup.fill(plan, cons[1], bring=pair.two.bring_picture) == 0
    names_ = {file.name for file in (tmp_path / "usb").rglob("*.png")}
    assert names_ == {"a.png", "b.png"}
    for con in cons:
        con.close()


def test_looking_for_it_in_the_network_does_not_cut_the_round(house):  # noqa: F811
    two = house.two.sharing
    two._looked, two._look = -share.SEARCH, lambda: {"one": ("127.0.0.1", 8123)}
    assert two._search("one") == ("127.0.0.1", 8123)
    go_without(house)
    assert two.said["one"] == "Al día"
    assert db.all_photos(house.two.con)


def test_the_file_is_not_opened_for_each_photo_of_a_page(house, monkeypatch):  # noqa: F811
    two, opened = house.two.sharing, []
    before = two._open
    monkeypatch.setattr(two, "_open", lambda: opened.append(1) or before())
    for _ in range(1000):
        two.is_on("one")
    assert len(opened) <= 2
    two.part("one")
    assert not two.is_on("one")


def test_a_photo_knows_all_the_places_where_it_is(con, index):
    from facefinder.externals import External
    from facefinder.reach import DISK, Reach, join_names

    index()
    photo, digest = con.execute("SELECT id, hash FROM photos WHERE hash NOTNULL LIMIT 1").fetchone()
    (folder,) = con.execute("SELECT id FROM folders WHERE active LIMIT 1").fetchone()
    disk = External("3C", "Fotos", "E:\\", False, 0, [folder])
    reach = Reach()
    reach.look(con, [disk], lambda: [(digest, "other"), (b"nobody has it", "other")])
    assert reach.places_of(photo) == (DISK + "3C", "other")
    assert len(reach.list_closed(lambda place: place == "other")) == 1, "the rest are only there"
    assert len(reach.list_closed(lambda place: False)) == 2, "with the computer, and without"
    disk.here = True
    reach.look(con, [disk], list)
    assert reach.places_of(photo) == () and join_names(["A", "B", "C"]) == "A, B y C"


def test_the_faces_that_another_one_named_are_not_compared_again(house, monkeypatch):  # noqa: F811
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    go_without(house)
    con = house.two.con
    compared = []
    choose = identify.choose_finalists
    monkeypatch.setattr(
        identify, "choose_finalists", lambda rough: compared.append(len(rough)) or choose(rough)
    )
    con.execute("UPDATE faces SET source = 'auto' WHERE person_id NOTNULL")
    before = con.execute("SELECT id, person_id, source FROM faces ORDER BY id").fetchall()
    identify.identify(con)
    assert sum(compared) == 1  # only the one without a name, and only once
    assert con.execute("SELECT id, person_id, source FROM faces ORDER BY id").fetchall() == before

    compared.clear()  # when the photos are here too, they are compared as any other
    con.execute("UPDATE files SET state = ?", (db.DONE,))
    identify.identify(con)
    assert sum(compared) >= 2
