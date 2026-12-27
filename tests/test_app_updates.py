"""The app of the televisions is brought up to date by any computer that sees them."""

import pytest

from facefinder import televisions
from facefinder.television import VERSION, Television


class Fake:
    """A television, with what is done to it."""

    def __init__(self, version: int, showing: bool = False) -> None:
        self.version, self.showing, self.done = version, showing, []

    def installed(self) -> int:
        self.done.append("asked")
        return self.version

    def is_showing(self) -> bool:
        return self.showing

    def update(self) -> None:
        self.done.append("updated")
        self.version = VERSION

    def start(self) -> None:
        self.done.append("started")


@pytest.fixture
def on(con, monkeypatch):
    """The addresses of the televisions that are on. This computer knows one."""
    some = {"192.168.1.35"}
    monkeypatch.setattr(televisions, "is_there", lambda ip: ip in some)
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('tv_ip', '192.168.1.35')")
    televisions.note_let(con, "192.168.1.35")
    return some


@pytest.mark.parametrize(
    ("version", "showing", "done"),
    [
        (VERSION - 1, False, ["asked", "updated"]),  # somebody may be watching something
        (VERSION - 1, True, ["asked", "updated", "started"]),
        (VERSION, True, ["asked"]),
        (VERSION + 1, True, ["asked"]),  # another computer has a newer program
        (0, False, ["asked"]),  # it was taken out
    ],
)
def test_only_an_old_app_is_changed(con, on, version, showing, done):
    television = Fake(version, showing)
    televisions.Updates(lambda ip: television).look(con)
    assert television.done == done


def test_it_is_asked_once_each_time_that_it_is_turned_on(con, on):
    television = Fake(VERSION)
    updates = televisions.Updates(lambda ip: television)
    updates.look(con)
    updates.look(con)
    assert television.done == ["asked"]
    on.clear()
    updates.look(con)
    on.add("192.168.1.35")
    updates.look(con)
    assert television.done == ["asked", "asked"]


def test_one_that_has_not_accepted_this_computer_is_left_in_peace(con, on):
    with con:
        con.execute("DELETE FROM settings WHERE key = 'tv_let'")
    television = Fake(VERSION - 1)
    televisions.Updates(lambda ip: television).look(con)
    assert television.done == []


@pytest.mark.parametrize(
    ("told", "showing"),
    [
        ("  mCurrentFocus=Window{1 u0 es.facefinder.tv/es.facefinder.tv.MainActivity}", True),
        ("  mCurrentDreamName=ComponentInfo{es.facefinder.tv/es.facefinder.tv.PhotosDream}", True),
        ("  mCurrentFocus=Window{1 u0 com.netflix/.Main}\n  mCurrentDream=null\n"
         "  mDefault=ComponentInfo{es.facefinder.tv/es.facefinder.tv.PhotosDream}", False),
    ],
)  # fmt: skip
def test_who_watches_something_is_not_interrupted(monkeypatch, tmp_path, told, showing):
    television = Television(tmp_path / "adb", "192.168.1.35")
    monkeypatch.setattr(television, "_run", lambda *_, **__: told)
    assert television.is_showing() is showing
