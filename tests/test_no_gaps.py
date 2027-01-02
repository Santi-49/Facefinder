"""Changing what is shown never leaves the television without photos, nor makes anybody wait."""

import threading
import time

import pytest
from conftest import add_face, unit, wait_for_photos
from test_resume import wait

from facefinder import db
from facefinder.saver import Saver


@pytest.fixture
def years(saver, con):
    """Ana in 2012, as the others, and in 2020."""
    ana = db.person_id(con, "Ana")
    for i in range(8):
        add_face(con, f"2020/{i}.jpg", unit(1), ana, "manual", year=2020)
    con.commit()
    saver.change(years=[2012])
    wait_for_photos(saver)
    return saver


@pytest.fixture
def slow(years, monkeypatch):
    """The photos take long to be looked at, until it is told that they do not."""
    go, look = threading.Event(), Saver._load_usable

    def wait_first(*args):
        go.wait(20)
        return look(*args)

    monkeypatch.setattr(Saver, "_load_usable", wait_first)
    yield go
    go.set()


def coming(saver) -> set[int]:
    return {p["year"] for p in _photos(saver)}


def _photos(saver) -> list[dict]:
    with saver._lock:
        return [{"id": p.id, "year": p.year} for s in saver._coming() for p in s.photos]


def test_the_queue_from_before_stays_until_there_is_another(years, slow):
    years.change(years=[2012, 2020])
    years.change(years=[2020, 2012, 2019])
    wait(lambda: years._loaded < 0)  # it is looking at them
    started = time.monotonic()
    years.next()
    assert years.state()["next"] and years.watch()["slide"]
    assert time.monotonic() - started < 1  # nobody waits for it
    assert coming(years) == {2012}
    slow.set()
    wait(lambda: 2020 in coming(years) and not any(s.old for s in years._queue))


def test_what_is_taken_out_does_not_wait(years, slow, con):
    ben = db.person_id(con, "Ben")
    theirs = {i for (i,) in con.execute("SELECT photo_id FROM faces WHERE person_id = ?", (ben,))}
    assert theirs & {p["id"] for p in _photos(years)}
    years.change(avoid=[ben])
    left = {p["id"] for p in _photos(years)}
    assert left and not left & theirs
    gone = min(left)
    years.reject(gone)
    assert gone not in {p["id"] for p in _photos(years)}
    years.change(years=[2020])
    assert not _photos(years)  # 2012 was taken out
    slow.set()
    wait(lambda: coming(years) == {2020})


def test_the_guests_never_see_the_queue_of_the_house(years, slow, con):
    ben = db.person_id(con, "Ben")
    years.set_usual([db.person_id(con, "Ana")])
    years.show_people([ben])
    theirs = {i for (i,) in con.execute("SELECT photo_id FROM faces WHERE person_id = ?", (ben,))}
    assert {p["id"] for p in _photos(years)} <= theirs


def test_some_photos_come_before_all_of_them_are_compared(years, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr("facefinder.saver.load_looks", lambda *args: go.wait(20) and {})
    years.change(years=[2020])
    wait(lambda: coming(years) == {2020})
    assert years._rough and len(years._queue) <= 4
    go.set()
    wait(lambda: not years._rough)


def test_the_order_changes_without_looking_at_the_photos_again(years, slow):
    before = [s.photos for s in years._queue]
    chooser = years._chooser
    years.change(calm=False)
    wait(lambda: not any(s.old for s in years._queue) and years._how[0] is False)
    assert years._chooser is chooser and before != [s.photos for s in years._queue]
