"""Check what goes to a disk when the user takes some things out."""

import json

import pytest

from facefinder import backup, choice, db
from facefinder.choice import Choice


@pytest.fixture
def con(tmp_path):
    con = db.connect(tmp_path / "faces.db")
    (tmp_path / "fotos").mkdir()
    with con:
        con.execute("INSERT INTO folders VALUES (1, ?, 1)", (str(tmp_path / "fotos"),))
        con.execute("INSERT INTO folders VALUES (2, 'casa:other/7', 0)")
        con.executemany(
            "INSERT INTO people (id, name) VALUES (?, ?)",
            [(1, "Ana"), (2, "Ben"), (3, "Grupo 3")],
        )
        who = {1: [1], 2: [1, 2], 3: [2, 3], 4: [3], 5: [None], 6: [], 7: [1, 3], 8: [1]}
        for photo, people in who.items():
            path = f"{'viejo' if photo < 4 else 'nuevo'}/{photo}.jpg"
            (tmp_path / "fotos" / path).parent.mkdir(exist_ok=True)
            (tmp_path / "fotos" / path).write_bytes(bytes([photo]) * 10)
            house = photo == 8
            con.execute(
                "INSERT INTO photos (id, hash, year) VALUES (?, ?, ?)",
                (photo, bytes([photo]) * 32, 2000 + photo),
            )
            con.execute(
                "INSERT INTO files (folder_id, path, size, photo_id, state)"
                " VALUES (?, ?, 10, ?, ?)",
                (2 if house else 1, path, photo, db.HOUSE if house else db.DONE),
            )
            for person in people:
                con.execute(
                    "INSERT INTO faces (photo_id, x, y, w, h, person_id) VALUES (?, 1, 1, 9, 9, ?)",
                    (photo, person),
                )
    yield con
    con.close()


def test_without_taking_anything_out_everything_of_here_goes(con):
    assert Choice().is_all and choice.find_for_copy(con, Choice()) is None
    assert choice.weigh_copy(con, Choice()) == (7, 70)


def test_a_photo_goes_if_somebody_marked_is_there(con):
    def found(**what):
        return choice.find_for_copy(con, Choice(**what))

    assert found(without=(1,)) == {2, 3, 4, 5, 6}  # nor with a stranger behind
    assert found(without=(1, 2)) == {4, 5, 6}
    assert found(nobody=False) == {1, 2, 3, 4, 5, 7}
    assert found(unnamed=False) == {1, 2, 3, 6, 7}
    assert found(without=(1,), nobody=False, unnamed=False) == {2, 3}
    assert found(years=(2003, 2005)) == {3, 4, 5}


def test_the_folders_and_those_of_another_computer(con):
    assert choice.find_for_copy(con, Choice({"first": {"in": [1], "out": ["1/viejo"]}})) == {
        4, 5, 6, 7,
    }  # fmt: skip
    assert choice.find_for_copy(con, Choice({"first": {"in": [], "out": []}})) == set()
    both = choice.find_for_copy(con, Choice({"other": {"in": [7], "out": []}}))
    assert both == set(range(1, 9))


def test_the_copy_remembers_it_and_has_only_that(con, tmp_path):
    chosen = Choice({"first": {"in": [1], "out": ["1/viejo"]}}, (1,), True, False, (2000, 2009))
    choice.keep_copy(con, chosen)
    assert choice.read_copy(con) == chosen
    (tmp_path / "usb").mkdir()
    plan = backup.look(con, tmp_path / "usb", photos=choice.find_for_copy(con, chosen))
    assert {item.source.name for item in plan.missing} == {"4.jpg", "5.jpg"}


def test_what_is_saved_by_another_version_does_not_break_it(con):
    with con:
        con.execute(
            "INSERT INTO settings VALUES (?, ?)",
            (choice.COPY, json.dumps({"without": [2], "later": 1, "years": [2001, 2002]})),
        )
    assert choice.read_copy(con) == Choice(without=(2,), years=(2001, 2002))
