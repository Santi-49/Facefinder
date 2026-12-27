"""Photos that come, in a disk, to a computer that is alone but knew who is in them."""

import threading

from conftest import FakeEngine, FakeLooker
from test_share import House, face, house  # noqa: F401

from facefinder import db, people, share, sync
from facefinder.index import index_photos, progress
from facefinder.recall import recall


def leave_alone(house: House) -> None:  # noqa: F811
    """The second computer knows the names, but had none of the photos, and nobody answers."""
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    two = house.two.con
    with two:
        two.execute("UPDATE files SET state = ?", (db.MISSING,))
        two.execute("INSERT INTO settings VALUES (?, 'false')", (share.HOUSE_PHOTOS,))
    house.two.sharing.round()
    house.two.sharing._stock._path.unlink(missing_ok=True)  # as with those of before: see stock.py
    with two:
        two.execute("UPDATE files SET state = ?", (db.PENDING,))
    house.off = True


def states(con) -> dict[str, int]:
    return dict(con.execute("SELECT path, state FROM files"))


def test_a_photo_that_others_processed_is_only_read(house):  # noqa: F811
    leave_alone(house)
    con, media = house.two.con, house.two.media
    assert house.bring() == 0 and house.two.sharing.is_alone
    assert recall(con, media, threading.Event()) == 1
    assert house.who(house.two) == {("2012/a.png", "Ana")}
    assert states(con) == {
        "2012/a.png": db.KNOWN, "2012/b.png": db.PENDING, "2012/broken.jpg": db.PENDING,
    }  # fmt: skip
    assert progress(con)[db.DONE] == 1
    photo, mine = con.execute("SELECT photo_id, id FROM faces").fetchone()
    assert media.path("thumb", photo).exists() and media.get("face", mine).exists()
    assert recall(con, media, threading.Event()) == 0  # nor is anything read twice
    assert not con.execute("SELECT 1 FROM sync_quiet").fetchall()
    # What is not known is processed, and that one is left as it is
    list(index_photos(con, FakeEngine(), FakeLooker(), media))
    assert states(con)["2012/a.png"] == db.KNOWN and states(con)["2012/b.png"] == db.DONE


def test_the_rest_comes_when_the_others_answer(house):  # noqa: F811
    leave_alone(house)
    con = house.two.con
    recall(con, house.two.media, threading.Event())
    house.off = False
    assert house.bring() == 2 and not house.two.sharing.is_alone
    assert states(con)["2012/a.png"] == db.DONE
    assert con.execute("SELECT COUNT(*) FROM faces WHERE embedding IS NULL").fetchone() == (0,)
    assert con.execute("SELECT COUNT(*) FROM looks").fetchone() == (2,)
    house.two.sharing.round()
    assert house.who(house.two) == {("2012/a.png", "Ana")} == house.who(house.one)


def test_a_copy_of_a_known_photo_that_is_processed_here(house):  # noqa: F811
    leave_alone(house)
    con = house.two.con
    recall(con, house.two.media, threading.Event())
    folder = house.two.folder / "2012"
    (folder / "copy.png").write_bytes((folder / "a.png").read_bytes())
    from facefinder.index import scan_folders

    scan_folders(con)
    list(index_photos(con, FakeEngine(), FakeLooker(), house.two.media))
    assert states(con)["2012/copy.png"] == states(con)["2012/a.png"] == db.DONE
    assert con.execute("SELECT COUNT(*) FROM photos WHERE hash NOTNULL").fetchone() == (2,)
    sync.name_faces(con)
    assert ("2012/a.png", "Ana") in house.who(house.two)


def test_a_computer_that_is_alone_does_it_by_itself_only_once(house):  # noqa: F811
    leave_alone(house)
    asked = []
    house.two.sharing.share = lambda: asked.append(1)
    house.two.sharing.round()
    house.two.sharing.round()
    assert asked == [1]


def test_a_known_photo_with_other_labels_there_is_not_opened(house, monkeypatch):  # noqa: F811
    leave_alone(house)
    con = house.two.con
    recall(con, house.two.media, threading.Event())
    mine = con.execute("SELECT hash FROM photos WHERE hash NOTNULL").fetchone()
    with house.one.con as there:  # the same photo, with something else written inside
        there.execute("UPDATE files SET size = size + 3 WHERE path LIKE '%.png'")
        for (photo,) in there.execute("SELECT id FROM photos WHERE hash NOTNULL").fetchall():
            there.execute("UPDATE photos SET hash = ? WHERE id = ?", (bytes([photo] * 32), photo))
    opened, shape = [], share._shape
    monkeypatch.setattr(share, "_shape", lambda path: opened.append(path.name) or shape(path))
    house.off = False
    assert house.bring() == 2
    assert opened.count("b.png") == 1 and "a.png" not in opened  # it only had a small copy of one
    assert states(con)["2012/a.png"] == states(con)["2012/b.png"] == db.DONE
    assert mine in con.execute("SELECT hash FROM photos").fetchall()  # it is still known as here


def test_a_computer_that_processes_is_not_asked_again_and_again(house, monkeypatch):  # noqa: F811
    house.bring()
    sharing, con = house.two.sharing, house.two.con
    pair = sharing.pairs()["one"]
    assert not sharing._has_news(con, "one", pair | {"done": 2})
    assert not sharing._has_news(con, "one", pair | {"done": 3})
    monkeypatch.setattr(share, "AGAIN", -1)
    assert sharing._has_news(con, "one", pair | {"done": 3})
    monkeypatch.setattr(share, "AGAIN", 600)
    with con:
        con.execute("UPDATE files SET state = ? WHERE path = '2012/a.png'", (db.PENDING,))
    assert sharing._has_news(con, "one", pair | {"done": 2})  # there are more here
