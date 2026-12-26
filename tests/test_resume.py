"""The photo that is seen goes on when the program is closed, opened or updated."""

import json
import threading
import time
from collections import deque
from pathlib import Path

import pytest
from conftest import add_photo, wait_for_photos

from facefinder import db
from facefinder.saver import WATCHING, Saver


def wait(condition) -> None:
    end = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.01)


@pytest.fixture
def reopen(saver):
    """Close the program and open it again."""
    opened = [saver]

    def again(before: Saver, tidy: bool = True) -> Saver:
        if tidy:
            before.keep_place()
        before.settings.on = False
        new = Saver(before.database, before._media)
        opened.append(new)
        new.turn_on(True)
        wait(lambda: new._chooser and new._resumed)
        wait_for_photos(new)
        return new

    yield again
    for one in opened:
        one.settings.on = False


def ids(state: dict) -> list[int]:
    return [photo["id"] for photo in state["slide"]["photos"]]


@pytest.mark.parametrize("tidy", [True, False])
def test_the_same_photo_goes_on_after_several_restarts(saver, reopen, tidy) -> None:
    wait_for_photos(saver)
    saver.watch()
    saver.next()
    shown = ids(saver.watch())
    for _ in range(3):
        saver = reopen(saver, tidy)
        assert ids(saver.watch()) == shown and ids(saver.watch()) == shown
    saver = reopen(reopen(saver))  # nobody looked at it the first time
    assert ids(saver.watch()) == shown


def test_what_was_paused_is_still_paused(saver, reopen, monkeypatch) -> None:
    wait_for_photos(saver)
    shown = ids(saver.watch())
    saver.pause(True)
    saver = reopen(saver)
    state = saver.watch()
    assert ids(state) == shown and state["paused"]
    saver.pause(False)
    saver = reopen(saver)
    assert not saver.watch()["paused"]
    saver.pause(True)
    saver = reopen(saver)
    now = time.time()
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now + 24 * 3600)
    state = saver.watch()  # another day, whoever turns the television on wants to see them
    assert ids(state) == shown and not state["paused"]


def test_the_photo_to_which_one_went_back_is_the_one_that_goes_on(saver, reopen) -> None:
    wait_for_photos(saver)
    first = ids(saver.watch())
    saver.next()
    saver.previous()
    saver = reopen(saver, tidy=False)
    assert ids(saver.watch()) == first


def test_what_was_sent_by_hand_goes_on(con, saver, reopen) -> None:
    others = [add_photo(con, f"sea{i}.jpg") for i in range(3)]  # with nobody known
    con.commit()
    wait_for_photos(saver)
    saver.watch()
    saver.play(others)
    wait(lambda: ids(saver.watch()) == others[:1])
    for _ in range(2):
        saver = reopen(saver)
        assert ids(saver.watch()) == others[:1]
        assert saver.state()["playing"] == {"at": 1, "of": 3}
    saver.next()
    assert ids(saver.watch()) == others[1:2]


def test_a_whole_video_goes_on_where_it_was(con, saver, reopen, monkeypatch, tmp_path) -> None:
    film = add_photo(con, "film.mp4")
    con.execute("UPDATE photos SET duration = 3600 WHERE id = ?", (film,))
    con.commit()
    monkeypatch.setattr(saver._media, "film", lambda item, going: tmp_path / "film.mp4")
    wait_for_photos(saver)
    saver.play([film])
    wait(lambda: saver.watch()["slide"] and ids(saver.watch()) == [film])
    saver.reached(film, 1800.0)
    saver = reopen(saver)
    state = saver.watch()
    assert ids(state) == [film] and state["slide"]["photos"][0]["whole"]
    assert 1790 < state["gone"] < 1820
    assert saver._read_place()["second"] > 1790  # already, in case the computer goes off now
    assert saver.film_path(film)


def test_the_photo_of_the_family_does_not_go_on_if_guests_have_come(saver, reopen) -> None:
    ana, ben = saver.people()
    wait_for_photos(saver)
    saver.watch()
    while (now := saver._current.photos[0]).who != {ben}:
        saver.next()
    saver.keep_place()
    saver.settings.guests, saver.settings.since = [ana], time.time() - 1
    saver.settings.until = time.time() + 3600
    saver._save()
    saver = reopen(saver, tidy=False)
    seen = ids(saver.watch())
    assert seen != [now.id] and saver._current.photos[0].who == {ana}
    # And it works the other way round: the guest leaves
    saver.settings.family = [ben]
    saver.settings.guests = []
    saver._save()
    saver = reopen(saver, tidy=False)
    saver.watch()
    assert saver._current.photos[0].who == {ben}


def test_what_was_sent_by_hand_does_not_go_on_if_guests_have_come(con, saver, reopen) -> None:
    alone = add_photo(con, "papers.jpg")
    con.commit()
    wait_for_photos(saver)
    saver.play([alone])
    wait(lambda: saver.watch()["slide"] and ids(saver.watch()) == [alone])
    saver.keep_place()
    saver.settings.guests, saver.settings.since = [saver.people()[0]], time.time() - 1
    saver.settings.until = time.time() + 3600
    saver._save()
    saver = reopen(saver, tidy=False)
    assert ids(saver.watch()) != [alone]


def test_a_photo_that_is_not_wanted_any_more_does_not_go_on(con, saver, reopen) -> None:
    wait_for_photos(saver)
    shown = ids(saver.watch())
    con.executemany("INSERT INTO unwanted VALUES (?)", [(i,) for i in shown])
    con.commit()
    saver = reopen(saver)
    assert not set(ids(saver.watch())) & set(shown)


def test_the_television_knows_that_there_are_guests(con, saver) -> None:
    assert not saver.watch()["guests"]
    saver.show_people([db.person_id(con, "Ana")])
    assert saver.watch()["guests"]


def test_the_guests_do_not_find_the_photo_of_before_when_the_television_is_back(saver) -> None:
    ana, ben = saver.people()
    wait_for_photos(saver)
    saver.watch()
    while saver._current.photos[0].who != {ben}:
        saver.next()
    saver._watched -= WATCHING + 1
    saver.watch(only_look=True)
    saver.show_people([ana])
    wait(lambda: saver._chooser.people == [ana] and saver._loaded)
    wait_for_photos(saver)
    saver.watch()
    assert saver._current.photos[0].who == {ana}


def test_goes_on_with_what_the_television_showed_by_itself(saver, reopen) -> None:
    wait_for_photos(saver)
    state = saver.watch()
    alone = [[photo["id"] for photo in slide["photos"]] for slide in state["next"][:2]]
    saver = reopen(saver)
    saver.saw(alone)  # before it asks what to show
    assert ids(saver.watch()) == alone[-1]
    saver.keep_place()
    saver.settings.on = False
    slow = Saver(saver.database, saver._media)
    slow.saw(alone[:1])  # when it has not even looked at the photos
    slow.keep_place()
    assert not slow.watch()["slide"]
    slow.turn_on(True)
    wait(lambda: slow.watch()["slide"])
    slow.settings.on = False
    assert ids(slow.watch()) == alone[0]


def test_understands_the_place_kept_by_older_versions(con, saver, reopen) -> None:
    saver.settings.on = False
    photo = add_photo(con, "3.jpg")
    con.execute("INSERT OR REPLACE INTO settings VALUES ('now', ?)", (json.dumps([photo]),))
    con.commit()
    assert ids(reopen(saver, tidy=False).watch()) == [photo]
    for wrong in ("", "{", "5", '{"photos": "a"}', "[]", '{"photos": [99999], "asked": true}'):
        con.execute("INSERT OR REPLACE INTO settings VALUES ('now', ?)", (wrong,))
        con.commit()
        assert ids(reopen(saver, tidy=False).watch())


def test_nothing_moves_until_there_is_a_television_or_someone_presses_play(
    saver, reopen, monkeypatch
) -> None:
    wait_for_photos(saver)
    shown = ids(saver.watch())
    con = db.connect(saver.database)
    seen = con.execute("SELECT COUNT(*), MAX(at) FROM shown").fetchone()
    saver = reopen(saver)
    now = time.time()
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now + 3600)
    for _ in range(3):  # another screen does not count
        state = saver.watch(only_look=True)
        assert ids(state) == shown and state["paused"]
        assert saver.state()["paused"]
    assert con.execute("SELECT COUNT(*), MAX(at) FROM shown").fetchone() == seen
    saver.pause(False)
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now + 3600 + 3600)
    left = [slide for slide in list(saver._queue) if slide.photos[0].id != shown[0]]
    saver._queue = deque(left)  # with so few photos, the same one may be the next
    saver.state()  # the program itself makes them go on, with no other screen
    assert not saver.state()["paused"] and saver._current.photos[0].id != shown[0]
    con.close()


def test_another_screen_does_not_start_them_the_first_time(saver) -> None:
    wait_for_photos(saver)
    state = saver.watch(only_look=True)
    assert state["slide"] is None and state["paused"]
    saver.pause(False)
    assert saver.watch(only_look=True)["slide"]


def test_the_next_photo_is_not_followed_by_the_one_that_was_there(saver) -> None:
    wait_for_photos(saver)
    first = ids(saver.watch())[0]
    saver.keep_place()
    saver.settings.on = False
    get, opened = saver._media.get, threading.Event()

    def slow(kind, item, hurry=False):
        if item == first:
            opened.wait(10)
        return get(kind, item)

    saver._media.get = slow
    new = Saver(saver.database, saver._media)
    new.turn_on(True)
    try:
        wait(lambda: new._first and new._queue)
        with new._lock:  # with so few photos, it could also come next
            others = [slide for slide in new._queue if slide.photos[0].id != first]
            new._queue = deque(others)
        wait(lambda: any(map(new._is_ready, list(new._queue))))
        new.watch()
        new.next()
        shown = ids(new.watch())
        opened.set()
        wait(lambda: first in new._ready)
        assert ids(new.watch()) == shown != [first]
    finally:
        opened.set()
        new.turn_on(False)


def test_the_photos_come_back_with_their_disk(con, saver) -> None:
    get = saver._media.get
    saver._media.get = lambda kind, item, hurry=False: None
    saver._ready.clear()
    saver.miss([Path("D:/"), Path("E:/")])
    saver.start_over()
    wait(lambda: len(saver._lost) > 5)
    saver._media.get = get
    saver.miss([Path("D:/")])  # the other one is never there
    wait_for_photos(saver)
    assert not saver._lost and saver.watch()["slide"]


def test_something_is_seen_if_the_photo_that_was_paused_is_gone(saver, reopen, monkeypatch) -> None:
    monkeypatch.setattr("facefinder.saver.PATIENCE", 0.5)
    wait_for_photos(saver)
    saver.watch()
    saver.pause(True)
    saver.keep_place()
    gone, get = saver._current.photos[0].id, saver._media.get
    saver._media.get = lambda kind, item, hurry=False: None if item == gone else get(kind, item)
    new = reopen(saver)
    wait(lambda: new.watch()["slide"])
    assert new.watch()["paused"]
