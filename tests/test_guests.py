"""Guests never see what is only of the house, whatever was set or sent before they came."""

import json
import time
from pathlib import Path

import numpy as np
import pytest
from conftest import wait_for_photos
from fastapi.testclient import TestClient
from test_resume import wait

from facefinder import db
from facefinder.families import Family, list_families, save_family
from facefinder.saver_web import network_app
from facefinder.search import TextSearch


@pytest.fixture
def two(saver, con):
    """Ana lives there. Ben comes to visit: half of the photos are of each one."""
    ana, ben = (db.person_id(con, name) for name in ("Ana", "Ben"))
    saver.set_usual([ana])
    saver.watch()
    return ana, ben


def of(con, person) -> list[int]:
    return [i for (i,) in con.execute("SELECT photo_id FROM faces WHERE person_id = ?", (person,))]


def is_chosen(saver) -> bool:
    with saver._lock:
        return bool(saver._loaded) and saver._for == saver._wanted()


def comes(saver, *people) -> dict:
    saver.show_people(list(people))
    state = saver.watch()
    wait(lambda: is_chosen(saver))
    return state


def test_who_is_always_seen_is_not_a_guest_although_there_are_other_groups(saver, con, two):
    ana, ben = two
    saver.set_usual([])
    save_family(con, "", Family("Primos", [ben]))
    saver.set_usual([ana])
    comes(saver, ana, ben)
    with saver._lock:
        assert ana in saver._home()
        assert saver._visiting() == [ben] and saver._takers() == {ben}


def test_what_the_house_sent_does_not_wait_for_the_guests(saver, con, two):
    ana, ben = two
    wait_for_photos(saver)
    house, theirs = of(con, ana)[:3], of(con, ben)[0]
    saver.queue([*house, theirs])
    comes(saver, ben)
    with saver._lock:
        left = [s.photos[0].id for s in [saver._current, *saver._queue] if s and s.asked]
    assert left == [theirs]
    assert not any(saver.is_near(photo) for photo in house if photo not in seen_now(saver))


def seen_now(saver) -> set[int]:
    return {p.id for p in saver._current.photos} if saver._current else set()


def test_only_the_photos_of_the_guests_start_over(saver, con, two):
    ana, ben = two
    house, theirs = set(of(con, ana)), set(of(con, ben))
    con.execute("INSERT INTO photos(year) VALUES (2012)")
    copy = con.execute("SELECT MAX(id) FROM photos").fetchone()[0]
    con.execute("UPDATE photos SET stack = ? WHERE id = ?", (min(theirs), copy))
    con.commit()
    with pytest.raises(ValueError):
        saver.start_over_for_guests()
    comes(saver, ana, ben)
    with con:
        con.executemany(
            "INSERT OR REPLACE INTO shown VALUES (?, ?)",
            [(photo, time.time() - 60) for photo in house | theirs | {copy}],
        )
    saver.start_over_for_guests()
    left = {photo for (photo,) in con.execute("SELECT photo_id FROM shown")}
    assert left == house and saver._seen == house
    assert saver.state()["visitors"]


def test_a_photo_of_the_same_moment_does_not_leave_one_of_the_guests_as_seen(saver, con, two):
    ana, ben = two
    same, other, theirs = *of(con, ana)[:2], of(con, ben)[0]
    looks = np.eye(3, 768, dtype=np.float16)
    with con:
        con.execute("DELETE FROM looks")
        for photo, look in ((same, looks[0]), (theirs, looks[0]), (other, looks[1])):
            con.execute("INSERT INTO looks VALUES (?, NULL, ?)", (photo, look.tobytes()))
            con.execute("INSERT OR REPLACE INTO shown VALUES (?, ?)", (photo, time.time() - 60))
    comes(saver, ben)
    saver.start_over_for_guests()
    left = {photo for (photo,) in con.execute("SELECT photo_id FROM shown")}
    assert other in left and not left & {same, theirs}


def test_the_settings_of_a_visit_go_with_it(saver, two):
    _, ben = two
    saver.change(seconds=60)
    now = time.time()
    saver.expect_guests([ben], now + 0.05, now + 3600, {"seconds": 15, "volume": 80})
    wait(lambda: saver.watch() and saver.settings.seconds == 15)
    saver.change(volume=30)  # what is changed meanwhile stays
    saver.show_people([])
    saver.watch()
    assert saver.settings.seconds == 60 and saver.settings.volume == 30


def test_a_guest_with_no_photos_sees_the_time_and_not_the_house(saver, con, two):
    ana, _ = two
    wait_for_photos(saver)
    new = db.person_id(con, "Eva", create=True)
    con.commit()
    for people in ([new], [ana, new]):
        saver.show_people(people)
        wait(lambda: saver.watch()["hush"])
        state = saver.watch()
        assert not state["slide"] and not state["next"]
        saver.next()
        assert not saver.watch()["slide"]
        assert not any(saver.is_near(photo) for photo in of(con, ana)[1:])
        saver.show_people([])
        wait(lambda: saver.watch()["slide"] and not saver.watch()["hush"])


def test_the_years_do_not_hide_a_guest(saver, con, two):
    ana, ben = two
    con.execute("UPDATE photos SET year = 1990")
    con.executemany("UPDATE photos SET year = 2020 WHERE id = ?", [(i,) for i in of(con, ana)])
    con.commit()
    saver.change(years=[2020])
    comes(saver, ana, ben)
    assert set(of(con, ben)) <= saver._chooser.photos.keys()


def test_the_link_of_other_guests_is_another_one(saver, con, two):
    _, ben = two
    comes(saver, ben)
    link = saver.settings.guest_key
    comes(saver)
    comes(saver, ben)  # they had only been taken off for a while
    assert saver.settings.guest_key == link
    comes(saver)
    new = db.person_id(con, "Eva", create=True)
    con.commit()
    comes(saver, new)
    assert saver.settings.guest_key != link


def test_the_disk_knows_that_there_are_guests_that_it_does_not_know(saver, two):
    _, ben = two
    assert comes(saver)["visitors"] == []
    assert comes(saver, ben)["visitors"] == [""]


def test_those_of_the_house_are_the_same_in_the_people_and_in_the_screensaver(saver, con, two):
    ana, ben = two
    save_family(con, "", Family("Primos", [ben]))
    assert [(f.name, f.people, f.home) for f in list_families(con)] == [
        ("Los de casa", [ana], True), ("Primos", [ben], False),
    ]  # fmt: skip
    save_family(con, "Los de casa", Family("Los de casa", [ana, ben], home=True))
    assert saver.state()["family"] == sorted([ana, ben])
    saver.set_usual([ben])
    assert list_families(con)[0].people == [ben]
    saver.set_usual([])  # everybody is seen, but they still live there
    assert list_families(con)[0].people == [ben] and saver.state()["family"] == []
    save_family(con, "Los de casa", Family("Los de casa", [ana], home=True))
    assert saver.state()["family"] == []


def test_the_group_of_the_house_of_older_versions_has_the_new_name(con, two):
    ana, _ = two
    old = json.dumps([{"name": "De casa", "people": [ana], "home": True}])
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('families', ?)", (old,))
    assert list_families(con)[0].name == "Los de casa"


def test_a_visit_can_be_changed_while_they_are_here(saver, con, two):
    ana, ben = two
    eva = db.person_id(con, "Eva", create=True)
    con.commit()
    saver.change(seconds=60)
    until = time.time() + 3600
    saver.expect_guests([ben], 0, until, {"seconds": 15})
    saver.watch()
    saver.kept()
    link, since = saver.settings.guest_key, saver.settings.since
    saver.settings.visited = True
    saver.expect_guests([ben, eva], 0, until + 600, {"seconds": 30})
    assert saver.state()["guests"] == sorted([ben, eva]) and saver.settings.seconds == 30
    assert saver.settings.since == since and saver.settings.guest_key == link  # one more has come
    saver.show_people([])
    saver.watch()
    assert saver.settings.seconds == 60


def test_what_can_be_searched_once_they_have_gone_and_before_others_come(saver, con, two):
    ana, ben = two
    eva = db.person_id(con, "Eva", create=True)
    con.execute("UPDATE faces SET person_id = ? WHERE photo_id = ?", (eva, of(con, ben)[0]))
    con.commit()
    saver._media.get = lambda kind, item, hurry=False: None
    saver.settings.key = "secret"
    saver.change(all_photos=True)
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    kept = {of(con, ana)[0]: Path("a.jpg")}
    saver.kept = lambda: kept

    def look(key: str, way: str = "") -> tuple[list[str], list[int], int]:
        found = client.get(f"/pantalla/{key}/fotos/find?ver={way}").json()
        people = [person["id"] for person in found["people"]]
        return found["ways"], people, sum(len(group["photos"]) for group in found["groups"])

    saver.empty()
    comes(saver, ben)
    screen, link = saver.settings.screen_key, saver.settings.guest_key
    assert saver.settings.visited
    saver.show_people([])
    assert look(screen)[:2] == look(link)[:2] == (["guardadas", "invitados"], [ben])
    saver.settings.until -= 3601
    saver._save()
    for key in (screen, link):
        assert look(key) == (["guardadas"], [ana], 1)  # all those kept, whoever is in them
    now = time.time()
    saver.expect_guests([eva], now + 600, now + 3600)
    assert look(screen)[:2] == (["guardadas", "invitados"], [eva])
    assert look(screen, "guardadas")[2] == 1
    assert look(link) == (["guardadas"], [ana], 1)  # who has gone does not see who comes
    saver.expect_guests([ben], now + 600, now + 3600)
    assert look(screen)[1] == [ben] and look(link)[1] == [ana]
    assert look(screen, "guardadas")[1:] == ([ana], 1)
