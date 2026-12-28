"""Check the videos of other computers, that are seen while they come."""

import os
import threading
import time

import pytest

from facefinder import arriving
from facefinder.arriving import Arriving, Piece


@pytest.fixture
def film(monkeypatch):
    monkeypatch.setattr(arriving, "PART", 1000)
    return os.urandom(10_500)


def _asker(film, asked, wait=0.0):
    def ask(at):
        asked.append(at)
        time.sleep(wait)
        return Piece(film[at : at + 1000], len(film), True)

    return ask


def test_it_can_be_seen_from_any_place_before_it_is_whole(film, tmp_path):
    asked = []
    ask = _asker(film, asked)
    one = Arriving(tmp_path / "1" / "a.mp4", ask(0), ask)
    assert one.read(200) == film[200:1000]
    assert one.read(7300) == film[7300:8000] and asked == [0, 7000]
    assert one.read(7000) == film[7000:8000] and asked == [0, 7000]  # it was here
    assert not one.target.exists() and round(one.share * 11) == 2
    assert one.fill()
    assert asked[2:4] == [8000, 9000]  # first what is going to be seen
    assert one.target.read_bytes() == film
    assert one.read(10_400) == film[10_400:]
    assert [path.name for path in one.target.parent.iterdir()] == ["a.mp4"]


def test_two_that_want_the_same_piece_bring_it_once(film, tmp_path):
    asked = []
    ask = _asker(film, asked, 0.05)
    one = Arriving(tmp_path / "a.mp4", ask(0), ask)
    all_ = [threading.Thread(target=one.read, args=(3000,)) for _ in range(5)]
    [thread.start() for thread in all_]
    [thread.join() for thread in all_]
    assert asked == [0, 3000]


def test_if_the_other_computer_goes_it_says_so(film, tmp_path):
    first = Piece(film[:1000], len(film), True)
    one = Arriving(tmp_path / "a.mp4", first, lambda at: None)
    assert not one.fill()
    with pytest.raises(ConnectionError):
        one.read(5000)
    one.forget()
    assert not list(tmp_path.iterdir())
