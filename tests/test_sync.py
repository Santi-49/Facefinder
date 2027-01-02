"""Several computers that share the names of the faces, with clocks that differ and cuts."""

import json
import random
import sqlite3
import time
from functools import partial
from pathlib import Path

import pytest
from conftest import unit

from facefinder import db, people, sync, televisions

HOUR = 3600_000


class Computer:
    """A library with some of the photos of the house, and a clock that may be wrong."""

    def __init__(self, folder, photos, late=0):
        self.con, self.late = db.connect(folder / "faces.db"), late
        with self.con as con:
            for photo in photos:
                item = con.execute(
                    "INSERT INTO photos(hash) VALUES (?)", (bytes([photo]) * 32,)
                ).lastrowid
                con.execute(  # one face in each photo, of one of three people
                    "INSERT INTO faces(photo_id, x, y, w, h, embedding, quality)"
                    " VALUES (?, ?, 10, 100, 100, ?, 20)",
                    (item, 10 + folder.name.count("b"), db.to_blob(unit(photo % 3, 0.4, photo))),
                )
        sync.turn_on(self.con)

    def face(self, photo):
        return self.con.execute(
            "SELECT f.id FROM faces f JOIN photos p ON p.id = f.photo_id WHERE hash = ?",
            (bytes([photo]) * 32,),
        ).fetchone()[0]

    def name(self, photo, name):
        self.touch(lambda: people.move(self.con, [self.face(photo)], name))

    def guess(self, photo, name):
        """What the program does on its own."""
        person = db.person_id(self.con, name, create=True)
        with self.con as con:
            con.execute(
                "UPDATE faces SET person_id = ?, source = 'auto'"
                " WHERE id = ? AND source IS NOT 'manual'",
                (person, self.face(photo)),
            )

    def touch(self, change):
        """Do something at the time of its clock."""
        self.con.execute("CREATE TEMP TABLE IF NOT EXISTS before AS SELECT * FROM sync_dirty")
        self.con.execute("DELETE FROM before")
        self.con.execute("INSERT INTO before SELECT * FROM sync_dirty")
        self.con.commit()
        result = change()
        with self.con as con:
            con.execute(
                "UPDATE sync_dirty SET time = time + ? WHERE NOT EXISTS (SELECT 1 FROM before b"
                " WHERE b.kind = sync_dirty.kind AND b.id = sync_dirty.id"
                " AND b.time = sync_dirty.time)",
                (self.late,),
            )
        return result

    def view(self):
        """Return who is in each photo."""
        return dict(
            self.con.execute(
                "SELECT p.hash, n.name FROM faces f JOIN photos p ON p.id = f.photo_id"
                " JOIN people n ON n.id = f.person_id"
            )
        )

    @property
    def id(self):
        return self.con.execute("SELECT value FROM settings WHERE key = 'sync_id'").fetchone()[0]


def tell(one, other):
    """Give to one computer what another has, as it would travel."""
    message = json.loads(json.dumps(sync.write_message(one.con)))
    return sync.read_message(other.con, message)


def meet(one, other):
    tell(one, other)
    tell(other, one)


@pytest.fixture
def house(tmp_path):
    def build(count, photos=range(12), late=(0, 0, 0)):
        made = []
        times = len(list(tmp_path.iterdir()))
        for i in range(count):
            folder = tmp_path / str(times) / "abc"[i]
            folder.mkdir(parents=True)
            made.append(Computer(folder, photos, late[i]))
        return made

    yield build


def test_a_library_that_does_not_share_has_nothing_of_this(con):
    names = {name for (name,) in con.execute("SELECT name FROM sqlite_master")}
    assert not [name for name in names if name.startswith("sync")]
    sync.turn_on(con)
    sync.turn_off(con)
    assert {name for (name,) in con.execute("SELECT name FROM sqlite_master")} == names
    assert not con.execute("SELECT 1 FROM settings WHERE key LIKE 'sync%'").fetchone()


def test_names_travel_and_the_last_one_wins(house):
    one, two = house(2)
    one.name(0, "Ana")
    one.name(1, "Ben")
    meet(one, two)
    assert two.view() == one.view() and len(two.view()) == 2
    two.name(0, "Ben")  # it was a mistake, and says so later
    meet(one, two)
    assert one.view() == two.view() == {bytes([0]) * 32: "Ben", bytes([1]) * 32: "Ben"}
    assert tell(one, two) == tell(two, one) == 0


def test_what_a_person_says_wins_over_the_program(house):
    one, two = house(2)
    one.name(3, "Ana")
    two.guess(3, "Ben")  # later, but it is only a guess
    meet(one, two)
    assert one.view()[bytes([3]) * 32] == two.view()[bytes([3]) * 32] == "Ana"


def test_who_has_seen_a_decision_comes_after_it_even_with_a_late_clock(house):
    one, two = house(2, late=(0, -HOUR // 2, 0))
    one.name(0, "Ana")
    meet(one, two)
    two.name(0, "Ben")  # its clock says that it was before
    meet(one, two)
    assert one.view() == two.view() == {bytes([0]) * 32: "Ben"}


def test_clocks_too_far_apart_are_refused(house):
    one, two = house(2)
    one.name(0, "Ana")
    message = sync.write_message(one.con)
    with pytest.raises(sync.SyncError, match="reloj"):
        sync.read_message(two.con, message, message["now"] - 2 * HOUR)
    assert not two.view()


def test_a_cut_in_the_middle_changes_nothing_and_repeating_is_safe(house, monkeypatch):
    one, two = house(2)
    for photo in range(6):
        one.name(photo, "Ana" if photo % 2 else "Ben")
    message = sync.write_message(one.con)
    show, seen = sync._store, []

    def cut(con, record, batch=0):
        seen.append(record)
        if len(seen) == 3:
            raise OSError("somebody pulled the plug")
        return show(con, record, batch)

    monkeypatch.setattr(sync, "_store", cut)
    with pytest.raises(OSError):
        sync.read_message(two.con, message)
    assert not two.view()
    monkeypatch.setattr(sync, "_store", show)
    assert sync.read_message(two.con, message) == 8
    assert two.view() == one.view()
    assert sync.read_message(two.con, message) == 0


def test_an_exchange_can_be_undone_and_the_others_know(house):
    one, two = house(2)
    two.name(0, "Ana")
    two.name(4, "Eva")
    meet(one, two)
    one.name(0, "Ben")
    one.touch(lambda: people.rename(one.con, db.person_id(one.con, "Eva"), "Eva Luz"))
    tell(one, two)
    assert set(two.view().values()) == {"Ben", "Eva Luz"}
    assert sync.undo(two.con)
    assert two.view() == {bytes([0]) * 32: "Ana", bytes([4]) * 32: "Eva"}
    meet(one, two)
    assert one.view() == two.view() == {bytes([0]) * 32: "Ana", bytes([4]) * 32: "Eva"}


def test_the_same_name_is_one_person_if_they_look_alike(house):
    one, two = house(2)
    one.name(0, "Marta")
    two.name(3, "marta")  # the same face, in another photo
    meet(one, two)
    meet(one, two)
    assert one.view().keys() == two.view().keys() and len(one.view()) == 2
    assert len(set(one.view().values())) == len(set(two.view().values())) == 1
    assert not sync.questions(one.con) and not sync.questions(two.con)


@pytest.mark.parametrize("same", [True, False])
def test_the_same_name_with_another_face_is_asked(house, same):
    one, two = house(2)
    one.name(0, "Marta")
    two.name(1, "Marta")
    tell(one, two)
    (ask,) = sync.questions(two.con)
    assert ask.name == "Marta" and set(two.view().values()) == {"Marta", "Marta (2)"}
    with pytest.raises(sync.SyncError):
        sync.answer(two.con, ask.uid, False, "Marta")
    two.touch(lambda: sync.answer(two.con, ask.uid, same, "Marta Ruiz"))
    for _ in range(3):
        meet(one, two)
    assert one.view() == two.view()
    assert set(one.view().values()) == ({"Marta"} if same else {"Marta", "Marta Ruiz"})
    assert not sync.questions(one.con) and not sync.questions(two.con)


def test_joining_two_people_by_hand_keeps_the_name_that_was_chosen(house):
    for chosen, other in (("Ana", "Anita"), ("Anita", "Ana")):  # whoever came first
        one, two = house(2)
        one.name(0, "Ana")
        one.name(3, "Anita")
        meet(one, two)
        gone = db.person_id(two.con, other)
        two.touch(partial(people.rename, two.con, gone, chosen))
        meet(one, two)
        assert set(one.view().values()) == set(two.view().values()) == {chosen}


def test_photos_that_arrive_later_know_who_is_in_them(tmp_path):
    folders = [tmp_path / name for name in "ab"]
    for folder in folders:
        folder.mkdir()
    one, two = Computer(folders[0], range(6)), Computer(folders[1], range(3))
    one.name(5, "Ana")
    meet(one, two)
    assert not two.view()
    with two.con as con:
        photo = con.execute("INSERT INTO photos(hash) VALUES (?)", (bytes([5]) * 32,)).lastrowid
        con.execute("INSERT INTO faces(photo_id, x, y, w, h) VALUES (?, 12, 9, 101, 99)", (photo,))
    tell(one, two)
    assert two.view() == {bytes([5]) * 32: "Ana"}


def test_a_shared_folder_is_enough(house, tmp_path):
    one, two = house(2)
    shared = tmp_path / "común"
    with pytest.raises(sync.SyncError, match="encuentra"):
        sync.meet(one.con, shared)
    shared.mkdir()
    one.name(0, "Ana")
    assert sync.meet(one.con, shared) == (0, [])
    assert sync.meet(two.con, shared) == (2, [])
    assert two.view() == one.view()
    left = sorted(path.name for path in shared.iterdir())
    assert left == sorted(f"facefinder-{c.id}.json" for c in (one, two))
    (shared / left[0]).write_text('{"version": 1, "from"')  # it was still being copied
    (shared / "facefinder-x.json").write_text("[]")
    reader = one if left[0].endswith(f"{two.id}.json") else two
    changes, wrong = sync.meet(reader.con, shared)
    assert changes == 0 and len(wrong) == 2


def test_nothing_is_left_among_the_photos(house, tmp_path):
    (one,) = house(1)
    photos = tmp_path / "fotos" / "2020"
    photos.mkdir(parents=True)
    with one.con as con:
        con.execute("INSERT INTO folders(path) VALUES (?)", (str(photos.parent),))
    with pytest.raises(sync.SyncError, match="fotos"):
        sync.meet(one.con, photos)
    assert not list(photos.iterdir())


@pytest.mark.parametrize("seed", range(25))
def test_everybody_ends_with_the_same(house, seed):
    """Three computers, decisions at random, and exchanges in any order that may get lost."""
    chance = random.Random(seed)
    house_ = house(3, late=(0, HOUR // 3, -HOUR // 3))
    names = {0: ("Ana", "Ana Gil"), 1: ("Ben", "Benito"), 2: ("Eva", "Eva Luz")}
    for _ in range(40):
        one = chance.choice(house_)
        photo, act = chance.randrange(12), chance.random()
        if act < 0.35:
            one.name(photo, names[photo % 3][0])
        elif act < 0.45:
            one.guess(photo, names[photo % 3][0])
        elif act < 0.55 and photo < 6:
            one.touch(lambda one=one, photo=photo: people.separate(one.con, [one.face(photo)]))
        elif act < 0.65:
            old, new = names[photo % 3]
            row = one.con.execute("SELECT id FROM people WHERE name = ?", (old,)).fetchone()
            if row:
                change = one.touch(partial(people.rename, one.con, row[0], new))
                if chance.random() < 0.3:
                    one.touch(partial(people.undo, one.con, change))
        elif act < 0.7:
            sync.undo(one.con)
        else:
            other = chance.choice([c for c in house_ if c is not one])
            tell(one, other)
            if chance.random() < 0.6:  # otherwise the answer got lost
                tell(other, one)
    for _ in range(4):
        for one in house_:
            for other in house_:
                if one is not other:
                    tell(one, other)
    named = [
        {photo: name for photo, name in one.view().items() if people.is_named(name)}
        for one in house_
    ]
    assert named[0] == named[1] == named[2]
    # Undoing that two were the same leaves a question, and the same one for everybody
    assert len({tuple(sync.questions(one.con)) for one in house_}) == 1
    for one in house_:
        assert not one.con.execute("SELECT 1 FROM sync_quiet").fetchone()


def test_an_id_that_is_used_again_does_not_mix_two_people(house):
    one, two = house(2)
    one.name(0, "Ben")
    one.name(1, "Ana")
    meet(one, two)
    two.name(4, "Ana")
    two.name(7, "Ana")
    ana = db.person_id(one.con, "Ana")
    people.merge(one.con, ana, db.person_id(one.con, "Ben"))
    one.name(2, "Carla")
    assert db.person_id(one.con, "Carla") == ana
    meet(one, two)
    assert two.view() == one.view()
    assert {photo[0]: name for photo, name in two.view().items()} == {
        0: "Ben", 1: "Ben", 2: "Carla", 4: "Ben", 7: "Ben"
    }  # fmt: skip


def test_a_correction_while_it_is_sharing_is_not_lost(house, monkeypatch):
    (one,) = house(1)
    one.name(0, "Ana")
    path = one.con.execute("PRAGMA database_list").fetchone()[2]
    other = db.connect(Path(path))
    other.execute("PRAGMA busy_timeout = 0")
    real = sync._find_joined

    def busy(con):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            people.move(other, [one.face(1)], "Ana")
        return real(con)

    monkeypatch.setattr(sync, "_find_joined", busy)
    sync.write_message(one.con)
    other.close()


def test_the_groups_of_one_computer_stay_after_an_exchange(house):
    one, two = house(2)
    for photo in (0, 3, 6):
        one.name(photo, "Ana")
    meet(one, two)
    people.separate(one.con, [one.face(0), one.face(3)])
    before = one.view()
    two.name(1, "Eva")
    meet(one, two)
    assert one.view() == before | {bytes([1]) * 32: "Eva"}
    assert two.view() == {bytes([1]) * 32: "Eva", bytes([6]) * 32: "Ana"}


def test_a_face_deleted_after_joining_two_people_stops_nothing(house):
    one, two = house(2)
    one.guess(0, "Ana")
    one.guess(1, "Ben")
    meet(one, two)
    people.merge(one.con, db.person_id(one.con, "Ana"), db.person_id(one.con, "Ben"))
    with one.con as con:
        con.execute("DELETE FROM faces WHERE id = ?", (one.face(0),))
    meet(one, two)
    assert set(two.view().values()) == {"Ben"}


def test_a_name_that_begins_like_a_group_is_a_name(house):
    one, two = house(2)
    one.name(0, "Grupo Scout")
    for _ in range(2):
        meet(one, two)
    assert set(two.view().values()) == {"Grupo Scout"}


def test_two_people_in_the_same_place_of_a_video(house):
    one, two = house(2)
    for computer in (one, two):
        with computer.con as con:
            con.execute("UPDATE faces SET second = 1.5 WHERE id = ?", (computer.face(0),))
            con.execute(
                "INSERT INTO faces(photo_id, x, y, w, h, embedding, quality, second)"
                " SELECT photo_id, x, y, w, h, embedding, quality, 9 FROM faces WHERE id = ?",
                (computer.face(0),),
            )

    def who(computer):
        return computer.con.execute(
            "SELECT f.second, n.name FROM faces f JOIN people n ON n.id = f.person_id ORDER BY 1"
        ).fetchall()

    second = one.con.execute("SELECT id FROM faces WHERE second = 9").fetchone()[0]
    one.name(0, "Ana")
    people.move(one.con, [second], "Ben")
    meet(one, two)
    assert who(one) == who(two) == [(1.5, "Ana"), (9.0, "Ben")]


def test_a_wrong_file_does_not_hang_it(house):
    one, two = house(2)
    one.name(0, "Ana")
    message = sync.write_message(one.con)
    uid = next(record[1] for record in message["records"] if record[0] == "person")
    message["records"].append(["same", uid, {"into": uid}, 1, message["now"], "x"])
    sync.read_message(two.con, message)
    assert set(two.view().values()) == {"Ana"}


def test_a_copy_of_the_library_is_another_computer(house, tmp_path):
    (one,) = house(1)
    shared = tmp_path / "shared"
    shared.mkdir()
    one.name(0, "Ana")
    sync.meet(one.con, shared)
    twin = db.connect(tmp_path / "twin.db")
    one.con.backup(twin)
    people.rename(twin, db.person_id(twin, "Ana"), "Anita")
    sync.meet(twin, shared)
    sync.meet(one.con, shared)
    assert set(one.view().values()) == {"Anita"} and len(list(shared.iterdir())) == 2
    twin.close()


def group(computer, photos):
    with computer.con as con:
        person = people.new_group(con)
        for photo in photos:
            face = computer.face(photo)
            con.execute("UPDATE faces SET person_id = ? WHERE id = ?", (person, face))
    return person


def shown(computer):
    return {photo[0]: name for photo, name in computer.view().items()}


def person(computer, name):
    return db.person_id(computer.con, name)


def test_a_group_named_after_an_exchange_takes_its_faces(house):
    one, two = house(2)
    ana = group(one, (0, 3, 6))
    meet(one, two)
    people.rename(one.con, ana, "Ana")
    meet(one, two)
    assert shown(two) == shown(one) == {0: "Ana", 3: "Ana", 6: "Ana"}


def test_joining_several_in_a_row_is_known_by_the_others(house):
    one, two = house(2)
    for photo, name in enumerate(("Ana", "Ben", "Eva")):
        one.name(photo, name)
    meet(one, two)
    two.name(3, "Ana")
    two.name(4, "Ben")
    people.merge(one.con, person(one, "Ana"), person(one, "Ben"))
    people.merge(one.con, person(one, "Ben"), person(one, "Eva"))
    meet(one, two)
    meet(one, two)
    assert shown(one) == shown(two) == dict.fromkeys(range(5), "Eva")


def test_what_is_undone_before_an_exchange_never_happened(house):
    one, two = house(2)
    one.name(0, "Ana")
    one.name(1, "Ben")
    meet(one, two)
    two.name(3, "Ana")
    people.undo(one.con, people.rename(one.con, person(one, "Ana"), "Anna"))
    people.undo(one.con, people.merge(one.con, person(one, "Ana"), person(one, "Ben")))
    meet(one, two)
    meet(one, two)
    assert shown(one) == shown(two) == {0: "Ana", 1: "Ben", 3: "Ana"}


def test_many_changes_are_shown_once_and_also_if_it_was_cut(house, monkeypatch):
    one, two = house(2)
    for photo in range(6):
        one.name(photo, "Ana")
    meet(one, two)
    looked, find = [], sync._find_wrong
    monkeypatch.setattr(sync, "_find_wrong", lambda *some: looked.append(1) or find(*some))
    monkeypatch.setattr(sync, "AT_ONCE", 2)

    def forget() -> None:
        """The program thinks another thing, and what a person said wins."""
        with two.con as con:
            con.execute("INSERT INTO sync_quiet VALUES (1)")
            con.execute("UPDATE faces SET source = 'auto'")
            con.execute("DELETE FROM sync_quiet")
            con.execute("UPDATE faces SET person_id = NULL, source = NULL")

    forget()
    assert two.con.execute("SELECT COUNT(*) FROM sync_dirty").fetchone()[0] > 4
    sync._catch_up(two.con)
    assert len(looked) == 1 and two.view() == one.view()
    forget()
    with monkeypatch.context() as patch:
        patch.setattr(sync, "_show_the_rest", lambda con: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            sync._catch_up(two.con)
    sync._catch_up(two.con)
    assert two.view() == one.view()


def test_a_television_that_only_shows_the_time_does_so_from_any_computer(house):
    one, other = house(2)
    meet(one, other)
    ip = "192.168.1.35"
    for computer, on in ((one, True), (other, False)):
        computer.touch(partial(televisions.rest, computer.con, ip, on))
        meet(one, other)
        assert [televisions.rests(c.con, ip) for c in (one, other)] == [on, on]


@pytest.mark.parametrize("noted", [True, False])
def test_a_television_that_was_told_and_not_shown_is_not_taken_out(house, monkeypatch, noted):
    """The program closed in the middle, or it was a version that did not know of televisions."""
    one, other = house(2)
    meet(one, other)
    here = {"id": "a", "ip": "192.168.1.5", "name": "Old", "network": ""}
    told = [
        here | {"name": "Salon"},
        {"id": "b", "ip": "192.168.0.9", "name": "Alp", "network": ""},
    ]
    televisions._write(one.con, televisions.KNOWN, told)
    with monkeypatch.context() as patch:
        patch.setattr(sync, "_show_the_rest", lambda con: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            sync.read_message(other.con, sync.write_message(one.con))
    if not noted:
        with other.con as con:
            con.execute("DELETE FROM settings WHERE key = 'sync_shown'")
    televisions._write(other.con, televisions.KNOWN, [here])
    meet(one, other)
    for computer in (one, other):
        assert {t["name"] for t in televisions.list_known(computer.con)} == {"Salon", "Alp"}
    televisions.forget(other.con, "b")  # and what the user does take out goes from both
    meet(one, other)
    assert [t["name"] for t in televisions.list_known(one.con)] == ["Salon"]


def test_the_usual_television_taken_out_goes_from_all_the_house(house):
    one, other = house(2)
    televisions._write(one.con, televisions.KNOWN, [{"id": "a", "ip": "192.168.1.5", "name": "A"}])
    with one.con as con:
        con.execute("INSERT INTO settings VALUES ('tv_ip', '192.168.1.5')")
    meet(one, other)
    assert [t["name"] for t in televisions.list_known(other.con)] == ["A"]
    televisions.forget(one.con, "a")
    meet(one, other)
    meet(other, one)
    assert [televisions.list_known(c.con) for c in (one, other)] == [[], []]


def test_what_is_prepared_for_a_visit_is_known_in_all_the_computers(house):
    one, other = house(2)
    read = db.read_setting

    def write(computer, key, value):
        with computer.con as con:
            con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))

    def later(computer):
        return read(computer.con, "saver", {})["later"]

    write(one, "saver", {"later": {"seconds": 15, "key": "mine"}})
    write(other, "saver", {"later": {}})
    meet(other, one)  # the one that has nothing prepared does not take it out
    assert later(one)["seconds"] == 15 and later(other) == {"seconds": 15}  # and no keys
    write(other, "saver", {"later": {}})  # they come, with the first computer off
    write(other, "before_visit", {"seconds": [60, 15]})
    meet(one, other)
    assert later(one) == {} and read(one.con, "before_visit", {}) == {"seconds": [60, 15]}
    write(one, "before_visit", {})  # and they go with the other one off
    meet(one, other)
    assert read(other.con, "before_visit", {"seconds": []}) == {}


def test_the_computer_that_was_told_changes_the_settings_when_the_guests_come(house, saver):
    one, _ = house(2)
    with one.con as con:
        con.execute(
            "INSERT INTO settings VALUES ('saver', ?)", (json.dumps({"later": {"seconds": 15}}),)
        )
    sync.turn_on(saver._con)
    sync.read_message(saver._con, sync.write_message(one.con))
    ben = saver._con.execute("SELECT id FROM people WHERE name = 'Ben'").fetchone()[0]
    now = time.time()
    saver._follow()
    assert saver.settings.later == {"seconds": 15} and saver.settings.seconds == 60
    saver.settings.guests, saver.settings.since, saver.settings.until = [ben], now - 1, now + 3600
    saver.watch()
    assert saver.settings.seconds == 15
    saver.show_people([])
    saver.watch()
    assert saver.settings.seconds == 60
