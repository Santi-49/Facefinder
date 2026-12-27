"""What the others processed is kept here, also of photos that this computer does not have."""

import json
import threading

from test_share import House, house  # noqa: F401

from facefinder import db, share, sync

OURS = "folder_id IN (SELECT id FROM folders WHERE active)"


def leave(house: House, move=lambda folder: None) -> None:  # noqa: F811
    """The second has no photos while it hears of all. Then they come, and nobody answers."""
    two = house.two.con
    with two:
        two.execute(f"UPDATE files SET state = ? WHERE {OURS}", (db.MISSING,))
    house.two.sharing.round()
    house.two.sharing.round()
    with two:
        two.execute(f"UPDATE files SET state = ? WHERE {OURS}", (db.PENDING,))
    house.off = True


def states(con) -> dict[str, int]:
    return dict(con.execute(f"SELECT path, state FROM files WHERE {OURS}"))


def test_photos_that_come_later_need_nobody(house):  # noqa: F811
    leave(house)
    assert house.bring() == 2 and house.two.sharing.is_alone
    assert states(house.two.con) == {
        "2012/a.png": db.DONE, "2012/b.png": db.DONE, "2012/broken.jpg": db.PENDING,
    }  # fmt: skip
    faces = "SELECT embedding FROM faces ORDER BY embedding"
    assert house.two.con.execute(faces).fetchall() == house.one.con.execute(faces).fetchall()
    assert house.two.con.execute("SELECT COUNT(*) FROM looks").fetchone() == (2,)


def test_with_another_name_they_are_read(house):  # noqa: F811
    leave(house)
    con = house.two.con
    (house.two.folder / "2012" / "a.png").rename(house.two.folder / "2012" / "other.png")
    with con:
        con.execute(
            f"UPDATE files SET path = '2012/other.png' WHERE path = '2012/a.png' AND {OURS}"
        )
    assert house.bring() == 2 and states(con)["2012/other.png"] == db.DONE


def test_it_is_told_once_and_nothing_of_a_private_folder(house):  # noqa: F811
    folder = house.one.con.execute("SELECT id FROM folders").fetchone()[0]
    with house.one.con as con:
        con.execute("INSERT INTO settings VALUES (?, ?)", (sync.PRIVATE, json.dumps([folder])))
    leave(house)
    assert house.asked.count("stock") == 1 and "stocked" not in house.asked
    assert house.bring() == 0
    house.off = False
    digest = house.one.con.execute("SELECT hash FROM photos WHERE hash NOTNULL").fetchone()[0]
    pair = house.two.sharing.pairs()["one"]
    told = house.two.sharing._ask(pair, "stocked", {"hashes": [digest.hex()]})
    assert told == {"photos": [None]}


def test_it_can_be_stopped(house):  # noqa: F811
    leave(house)
    stop = threading.Event()
    stop.set()
    assert house.two.sharing.bring(house.two.con, stop, lambda con: None) == 0
    assert share.list_pending(house.two.con)
