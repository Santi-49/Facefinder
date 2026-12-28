"""A computer recognises whoever the others of the house know, although it has no photos of them."""

import json
import time

import pytest
from conftest import add_face, person_of, unit

from facefinder import db, families, folders, people, sync
from facefinder.absorb import absorb
from facefinder.group import group_unnamed
from facefinder.identify import identify, read_told, recognise
from facefinder.processing import Processor

ANA, BEN = 1, 2


@pytest.fixture
def house(tmp_path):
    """Two computers: one knows Ana and Ben, and the other is empty."""
    made = [db.connect(tmp_path / f"{name}.db") for name in ("one", "two")]
    for con in made:
        sync.turn_on(con)
    one = made[0]
    for name, seed in (("Ana", ANA), ("Ben", BEN)):
        person = db.person_id(one, name, create=True)
        for i in range(8):
            look = unit(seed, 0.6, seed * 100 + i)
            add_face(one, f"{name}{i}.jpg", look, person, "manual", 2012 + i % 2)
    one.commit()
    yield made
    for con in made:
        con.close()


def tell(one, other):
    return sync.read_message(other, json.loads(json.dumps(sync.write_message(one))))


def find(con):
    absorb(con)
    identify(con)
    group_unnamed(con)


def name_of(con, face):
    row = con.execute("SELECT name FROM people WHERE id IS ?", (person_of(con, face),)).fetchone()
    return row and row[0]


def test_an_empty_computer_recognises_who_another_one_knows(house):
    one, two = house
    assert tell(one, two).decided
    assert identify(two) == 0  # there is nothing here yet, and it does not break
    ana = add_face(two, "new.jpg", unit(ANA, 0.6, 1), year=2014)
    nobody = add_face(two, "other.jpg", unit(9, 0.6, 2), year=2014)
    assert recognise(two, unit(BEN, 0.6, 3)[None])[0] == db.person_id(two, "Ben")
    find(two)
    assert name_of(two, ana) == "Ana" and person_of(two, nobody) is None
    tell(two, one)
    assert not one.execute("SELECT 1 FROM examples").fetchone()  # a guess is not a proof
    assert not tell(one, two).decided  # and nobody begins again


def test_photos_already_processed_get_their_name(house):
    one, two = house
    faces = [add_face(two, f"old{i}.jpg", unit(ANA, 0.6, i)) for i in range(5)]
    alone = add_face(two, "alone.jpg", unit(BEN, 0.6, 7))
    with two:
        two.execute("UPDATE faces SET w = 90, h = 90, x = 0, y = 0, quality = 20")
    find(two)
    assert name_of(two, faces[0]) == "Grupo 01"
    assert tell(one, two).decided
    find(two)
    assert {name_of(two, face) for face in faces} == {"Ana"} and name_of(two, alone) == "Ben"


def test_a_house_that_already_shared_everything_learns_when_it_is_updated(house):
    one, two = house
    message = sync.write_message(one)
    told = message.pop("examples")
    sync.read_message(two, message)  # as an older version tells it
    ana = add_face(two, "new.jpg", unit(ANA, 0.6, 1))
    find(two)
    assert person_of(two, ana) is None
    news = sync.read_message(two, message | {"examples": told})
    assert news == 0 and news.decided
    find(two)
    assert name_of(two, ana) == "Ana"
    assert not sync.read_message(two, message | {"examples": told}).decided
    sync.read_message(two, message)
    assert two.execute("SELECT 1 FROM examples").fetchone()


def test_a_private_folder_teaches_nobody(house, tmp_path):
    one, two = house
    (tmp_path / "private").mkdir()
    folders.add_folder(one, tmp_path / "private")
    folder = one.execute("SELECT MAX(id) FROM folders").fetchone()[0]
    ana = db.person_id(one, "Ana")
    secret = add_face(one, "secret.jpg", unit(ANA, 0.6, 50), ana, "manual", 1999)
    look = "SELECT f.photo_id, f.embedding FROM faces f WHERE id = ?"
    photo, vector = one.execute(look, (secret,)).fetchone()
    one.commit()
    before = sync.write_message(one)
    with one:
        one.execute("UPDATE files SET folder_id = ? WHERE photo_id = ?", (folder, photo))
        one.execute("INSERT INTO settings VALUES (?, ?)", (sync.PRIVATE, json.dumps([folder])))
    after = sync.write_message(one)
    uid = next(k for kind, k, value, *_ in after["records"]
               if kind == "person" and value["name"] == "Ana")  # fmt: skip
    assert {year for year, *_ in before["examples"][uid]} == {1999, 2012, 2013}
    assert {year for year, *_ in after["examples"][uid]} == {2012, 2013}
    assert before["looks"][uid] != after["looks"][uid]
    sync.read_message(two, before)
    sync.read_message(two, after)  # what it had told is forgotten
    assert (vector,) not in two.execute("SELECT embedding FROM examples").fetchall()


def test_what_the_user_said_that_is_not_somebody_is_kept(house):
    one, two = house
    tell(one, two)
    ana = db.person_id(two, "Ana")
    mine = add_face(two, "new.jpg", unit(ANA, 0.6, 1))
    find(two)
    people.remove(two, ana, [mine])
    tell(one, two)
    find(two)
    assert person_of(two, mine) != ana
    # The same photo is in both, and here somebody has said that it is not her
    same = add_face(two, "Ana0.jpg", unit(ANA, 0.6, 100), year=2012)
    many = two.execute("SELECT COUNT(*) FROM examples WHERE person_id = ?", (ana,)).fetchone()
    assert len([1 for person, *_ in read_told(two) if person == ana]) == many[0]
    people.refuse(two, ana, [same])
    assert len([1 for person, *_ in read_told(two) if person == ana]) == many[0] - 1


def test_two_computers_that_teach_each_other_come_to_an_end(house):
    one, two = house
    carla = db.person_id(two, "Carla", create=True)
    for i in range(6):
        add_face(two, f"carla{i}.jpg", unit(3, 0.6, 300 + i), carla, "manual", 2001 + i)
    for i in range(12):  # each has photos that only the other one can name
        add_face(one, f"one{i}.jpg", unit(3, 0.7, 400 + i), year=2000 + i)
        add_face(two, f"two{i}.jpg", unit(ANA + i % 2, 0.7, 500 + i), year=2005 + i)
    one.commit()
    two.commit()
    begun = 0
    for turn in range(8):
        for here, there in ((one, two), (two, one)):
            if tell(here, there).decided:
                begun += 1
                last = turn
                find(there)
    assert 2 <= begun <= 4 and last <= 1
    for con in house:
        named = "SELECT COUNT(*) FROM faces WHERE source = 'auto'"
        assert con.execute(named).fetchone()[0] >= 10


def test_the_examples_follow_who_is_joined_and_stay_without_sharing(house):
    one, two = house
    tell(one, two)
    ana, ben = db.person_id(two, "Ana"), db.person_id(two, "Ben")
    count = "SELECT person_id, COUNT(*) FROM examples GROUP BY person_id ORDER BY person_id"
    before = two.execute(count).fetchall()
    change = people.merge(two, ben, ana)
    assert two.execute(count).fetchall() == [(ana, sum(many for _, many in before))]
    people.undo(two, change)
    assert two.execute(count).fetchall() == before
    assert not families.list_families(two)
    sync.turn_off(two)
    face = add_face(two, "new.jpg", unit(ANA, 0.6, 1))
    find(two)
    assert name_of(two, face) == "Ana"


def test_a_few_faces_of_each_year_are_told(house):
    one, _ = house
    ana = db.person_id(one, "Ana")
    for i in range(30):
        add_face(one, f"more{i}.jpg", unit(ANA, 0.6, 200 + i), ana, "manual", 2012)
    guess = add_face(one, "guess.jpg", unit(ANA, 0.6, 300), ana, "auto", 1990)
    with one:
        one.execute("UPDATE faces SET score = 0.9 WHERE id = ?", (guess,))
        one.execute(
            """INSERT INTO faces (x, y, w, h, embedding, person_id, source)
               SELECT 0, 0, 9, 9, embedding, person_id, 'reference' FROM faces LIMIT 1"""
        )
    told = [face for faces in sync.write_message(one)["examples"].values() for face in faces]
    years = [year for year, *_ in told]
    assert set(years) == {0, 2012, 2013}  # what the program recognised is not told
    assert years.count(2012) == sync.SHARED * 2  # of the two people


def test_somebody_is_known_in_the_years_that_only_another_computer_recognised(con):
    """What was vouched for is of when they were a child: see read_heard."""
    ana = db.person_id(con, "Ana", create=True)
    for i in range(5):
        add_face(con, f"child{i}.jpg", unit(1, 0.4, i), ana, "manual", 2005)
    con.commit()
    sync.turn_on(con)
    sync.write_message(con)
    uid = con.execute("SELECT uid FROM sync_people WHERE person_id = ?", (ana,)).fetchone()[0]

    def grown(i: int, told: bool, origin: str = "other") -> int:
        face = add_face(con, f"grown{i}.jpg", unit(2, 0.4, 50 + i), None, None, 2026)
        digest = i.to_bytes(32, "big")
        con.execute(
            "UPDATE photos SET hash = ? WHERE id = (SELECT photo_id FROM faces WHERE id = ?)",
            (digest, face),
        )
        con.execute("UPDATE faces SET x=1, y=2, w=90, h=90, quality=22 WHERE id = ?", (face,))
        if told:
            con.execute(
                "INSERT INTO sync_records VALUES ('face', ?, ?, 0, 1, ?)",
                (f"{digest.hex()}:1,2,90,90", json.dumps({"person": uid}), origin),
            )
        return face

    for i in range(6):
        grown(i, told=True)
    new = grown(9, told=False)
    con.commit()
    assert len(sync.read_heard(con)) == 6
    identify(con)
    assert person_of(con, new) == ana
    # Who has recognised somebody most does not learn it from the others
    for i in range(20, 30):
        grown(i, told=True, origin=con.execute(
            "SELECT value FROM settings WHERE key = 'sync_id'").fetchone()[0])  # fmt: skip
    assert sync.read_heard(con) == []


def test_a_blurred_face_teaches_nothing_and_has_no_name(con, family):
    ana, _ = family
    blurred = [add_face(con, f"blur{i}.jpg", unit(7, 0.3, i)) for i in range(6)]
    con.executemany("UPDATE faces SET quality = 11 WHERE id = ?", [(face,) for face in blurred])
    con.execute("UPDATE faces SET person_id = ?, source = 'manual' WHERE id = ?", (ana, blurred[0]))
    like_them = add_face(con, "clear.jpg", unit(7, 0.3, 90))
    con.commit()
    identify(con)
    assert person_of(con, blurred[0]) == ana  # what the user says stays
    assert all(person_of(con, face) is None for face in [*blurred[1:], like_them])


def test_it_says_how_much_is_recognised(con, family):
    said = []
    identify(con, going=said.append)
    assert said == sorted(said) and all(0 <= share < 1 for share in said) and said


def test_the_faces_wait_for_the_first_page(tmp_path, monkeypatch):
    done = []
    monkeypatch.setattr(Processor, "_recognise", lambda self, con: done.append(1))
    database = tmp_path / "faces.db"
    db.connect(database).close()
    work = Processor(database, tmp_path, None)
    work.opening = True
    work.recognise()
    work.wait()
    assert not done
    work.let_begin(0)
    end = time.monotonic() + 5
    while not done and time.monotonic() < end:
        time.sleep(0.01)
    assert done and not work.opening


def test_it_leaves_half_of_the_computer_to_who_uses_it(tmp_path):
    database = tmp_path / "faces.db"
    db.connect(database).close()
    work = Processor(database, tmp_path, None)
    began = work._rested = time.monotonic()
    time.sleep(0.2)
    work._rest()
    assert time.monotonic() - began < 0.35
    work.is_used, work._rested = lambda: True, time.monotonic()
    began = time.monotonic()
    time.sleep(0.2)
    work._rest()
    assert time.monotonic() - began >= 0.39
