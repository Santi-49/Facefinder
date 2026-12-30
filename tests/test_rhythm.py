import threading
import time

import pytest

from facefinder import backup, rhythm
from facefinder.rhythm import Rhythm


def run(speeds: dict[int, float], first: int = 2, seconds: int = 200) -> Rhythm:
    """Copy for a while in a disk that goes at some speed with each number of files at once."""
    at = 0.0
    one = Rhythm(first, lambda: at)
    for second in range(seconds):
        at = float(second)
        one.note(int(speeds[one.level] * 1e6), 3)
        one.look()
    return one


@pytest.mark.parametrize(
    ("speeds", "best"),
    [
        ({1: 20, 2: 38, 4: 70, 8: 90}, 8),  # a good disk, that only waited
        ({1: 20, 2: 38, 4: 70, 8: 71}, 4),
        ({1: 100, 2: 60, 4: 30, 8: 20}, 1),  # one that spins
        ({1: 39, 2: 40, 4: 40, 8: 40}, 1),  # the cable is the limit
        ({1: 20, 2: 40, 4: 41, 8: 90}, 2),
    ],
)
def test_it_finds_how_many_at_once_suit_each_disk(speeds, best):
    found = run(speeds)
    assert found.level == found.best == best


def test_it_looks_again_as_other_things_may_use_the_disk():
    speeds = {1: 20.0, 2: 40.0, 4: 70.0, 8: 60.0}
    at = 0.0
    one = Rhythm(2, lambda: at)
    levels = set()
    for second in range(1200):
        at = float(second)
        if second == 300:
            speeds |= {1: 50.0, 2: 30.0, 4: 10.0, 8: 5.0}
        one.note(int(speeds[one.level] * 1e6), 3)
        one.look()
        levels.add(one.level)
    assert one.best == 1 and levels == {1, 2, 4, 8}


def test_what_the_list_says_may_be_anything():
    assert Rhythm("many").level == rhythm.FIRST and Rhythm(8).level == 8


def test_several_go_at_once_and_all_arrive(con, index, photos, tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "FREE", 0)
    for number in range(40):
        (photos / "2012" / f"n{number}.png").write_bytes(b"%d" % number * 1000)
    index()
    together = threading.Barrier(2, timeout=5)
    copy, first = backup._copy, []

    def slow(*args):
        if len(first) < 2:
            first.append(1)
            together.wait()  # it goes on only if there are two
        return copy(*args)

    monkeypatch.setattr(backup, "_copy", slow)
    drive = tmp_path / "drive"
    drive.mkdir()
    plan = backup.look(con, drive)
    many = len(plan.missing)
    assert backup.fill(plan, con) == 0
    again = backup.look(con, drive)
    assert not again.missing and again.there == many
    assert backup._read_list(plan.folder)["rhythm"]["at_once"] in rhythm.LEVELS
    assert len(backup._read_list(plan.folder)["files"]) == many


def test_stopping_leaves_nothing_in_half(con, index, photos, tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "FREE", 0)
    for number in range(30):
        (photos / "2012" / f"n{number}.png").write_bytes(b"%d" % number * 1000)
    index()
    drive, copied = tmp_path / "drive", []
    drive.mkdir()

    def stop(size: int) -> None:
        copied.append(size)
        time.sleep(0.002)
        if len(copied) >= 10:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        backup.fill(backup.look(con, drive), con, stop)
    assert not list(drive.rglob("*.part"))
    plan = backup.look(con, drive)
    assert 0 < len(plan.missing) < 33
    assert backup.fill(plan, con) == 0 and not backup.look(con, drive).missing
