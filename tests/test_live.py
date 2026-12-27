"""What is sent by hand to the television: the queue, and what somebody opens while live."""

from types import SimpleNamespace

import pytest

from facefinder import saver as saver_module
from facefinder.live import HERE, Live
from facefinder.share import OLD, ShareError


def photos_of(saver) -> list[int]:
    return [i for (i,) in saver._con.execute("SELECT id FROM photos WHERE hash NOTNULL")]


class Other:
    """Another computer of the house, which has the television."""

    def __init__(self) -> None:
        self.told, self.problem, self.there = [], None, ("big", "Grande")

    def elsewhere(self):
        return self.there

    def tell(self, computer, path, message):
        if self.problem:
            raise self.problem
        self.told.append((computer, path, message))
        return {"had": len(message.get("photos", [])) - 1}


def make(saver, sharing=None, wake=lambda: "") -> Live:
    sharing = sharing or SimpleNamespace(elsewhere=lambda: None)
    return Live(saver, sharing, saver._media, lambda: "Este", wake)


def test_what_is_opened_is_seen_until_who_is_live_leaves(saver):
    live, (first, second, *_) = make(saver), photos_of(saver)
    saver.watch()
    assert live.open(first) == "" and not saver.state()["live"]  # nobody is live yet
    live.on = True
    for photo in (first, second):
        assert live.open(photo) == ""
        assert saver.state()["current"]["photos"][0]["id"] == photo
    assert saver.state()["live"] == "Este"
    saver._since -= 3600
    saver.watch()
    assert saver.state()["current"]["photos"][0]["id"] == second  # it does not go on by itself
    with pytest.raises(ValueError, match="Este está en directo"):
        saver.show_live("other big", "Grande", first)
    live.stop()
    assert not saver.state()["live"] and not live.on


def test_the_television_goes_on_if_who_was_live_is_gone(saver, monkeypatch):
    live, (first, *_) = make(saver), photos_of(saver)
    saver.watch()
    live.on = True
    live.open(first)
    live.beat()
    monkeypatch.setattr(saver_module, "LIVE_FOR", -1)
    saver.watch()
    assert not saver.state()["live"]
    live.beat()
    assert not live.on  # and here it is known


def test_what_goes_to_the_queue_waits_for_its_turn(saver):
    live, some = make(saver), photos_of(saver)[:2]
    saver.watch()
    before = saver.state()["current"]
    assert live.queue(some) == ("", 0)
    now = saver.state()
    assert now["current"] == before
    assert [s["photos"][0]["id"] for s in now["next"][:2]] == some
    live.queue(some)
    assert [s.photos[0].id for s in saver._queue if s.asked] == some  # only once


def test_it_goes_to_the_computer_that_has_the_television(saver):
    other = Other()
    saver._media.get("preview", 0).write_bytes(b"\xff\xd8picture")
    live, (first, second, *_) = make(saver, other), photos_of(saver)
    live.on = True
    assert live.open(first) == ""
    computer, path, message = other.told[-1]
    assert (computer, path) == ("big", "live") and message["hash"] and message["picture"]
    assert live.queue([first, second]) == ("", 1)
    live.stop()
    assert other.told[-1][2] == {"off": True}
    other.problem = ShareError(OLD)
    live.on = True
    assert live.open(first) == "Actualiza Facefinder en Grande."


def test_a_photo_that_is_not_here_is_only_borrowed(saver):
    here, there = make(saver), Other()
    saver._media.get("preview", 0).write_bytes(b"\xff\xd8picture")
    make(saver, there).show(photos_of(saver)[0])
    message = there.told[-1][2] | {"hash": "ab" * 20}
    with pytest.raises(ValueError):
        here.hear("small", "Pequeño", message)  # there is no television here
    saver.watch()
    here.hear("small", "Pequeño", message)
    number = saver.state()["current"]["photos"][0]["id"]
    assert saver.borrowed(number).read_bytes().startswith(b"\xff\xd8")
    assert saver.state()["live"] == "Pequeño"
    here.hear("small", "Pequeño", {"off": True})
    assert not saver.state()["live"]
    with pytest.raises(ValueError):
        here.hear("small", "Pequeño", message | {"picture": "aGVsbG8="})
    assert HERE == "here"


def test_what_is_in_the_queue_comes_as_soon_as_it_is_ready_and_nothing_instead(saver):
    saver.watch()
    before, photo = saver.state()["current"], photos_of(saver)[-1]
    with saver._lock:
        saver._ready.discard(photo)
        saver._loading.add(photo)  # as if the disk were slow
        saver.queue([photo])
    saver.next()
    saver.next()
    now = saver.state()
    assert now["current"] == before and now["preparing"] and saver.hungry
    with saver._lock:
        saver._loading.discard(photo)
        saver._ready.add(photo)
    saver.watch()
    now = saver.state()
    assert now["current"]["photos"][0]["id"] == photo and not now["preparing"]


def test_the_television_does_not_wait_for_ever_for_what_was_asked_for(saver, monkeypatch):
    saver.watch()
    photo = photos_of(saver)[-1]
    monkeypatch.setattr(saver_module, "ASKED_FOR", 0)
    with saver._lock:
        saver._ready.discard(photo)
        saver._loading.add(photo)
        saver.queue([photo])
        before = saver._current
        saver.next()
        assert saver._current is not before and saver._queue[0].photos[0].id == photo


def test_the_television_goes_on_with_its_disk_until_somebody_wants_it(saver):
    assert saver.hear("192.0.2.9", 20) and not saver.goes_alone
    saver.leave_alone()
    assert saver.goes_alone and saver.state()["alone"] and not saver.wants("192.0.2.9")
    saver.hear("192.0.2.9", 20)  # it still asks once or twice
    assert saver.state()["alone"]
    saver.call_back(["192.0.2.9"])
    assert saver.wants("192.0.2.9") and not saver.wants("192.0.2.8")
    assert not saver.goes_alone and not saver.state()["alone"]
    saver.leave_alone()
    saver._goes_alone -= 100
    saver.hear("192.0.2.9", 20)  # another one put it here
    assert not saver.state()["alone"]
