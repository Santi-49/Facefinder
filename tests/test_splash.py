"""Check what is seen while the program opens."""

import json
import sys
import time

import pytest

from facefinder import splash

TIMES = {"program": 8.0, "prepared": 14.0, "bar": 22.0, "drawn": 24.0}


def test_it_never_goes_back_nor_ends_before_time():
    before, done = 0.0, {}
    ends = {"program": 12.0, "prepared": 13.0, "bar": 40.0}  # some quicker and others slower
    for tenth in range(600):
        seconds = tenth / 10
        done |= {step: at for step, at in ends.items() if at <= seconds}
        text, share = splash.tell(TIMES, done, seconds)
        assert text and share < 1
        assert share >= before - 0.02
        before = max(before, share)
    assert before > 0.9


def test_it_learns_how_long_it_took_the_last_time(tmp_path):
    assert splash.read_times(tmp_path)["drawn"] == splash.USUAL
    steps = {"program": 1.0, "prepared": 2.0, "bar": 3.0, "photos": 4.0}
    told = [{"hidden": False, "steps": steps}, {"hidden": True, "steps": {"program": 9.0}}]
    (tmp_path / "starts.json").write_text(json.dumps(told), "utf-8")
    found = splash.read_times(tmp_path)
    assert (found["program"], found["bar"], found["drawn"]) == (1.0, 3.0, 4.0)


def test_a_time_that_went_wrong_does_not_make_it_slow(tmp_path):
    told = [
        {"hidden": False, "steps": {"program": 1.0, "prepared": 2.0, "bar": bar, "photos": bar + 1}}
        for bar in (4.0, 8.0, 6.0, 265.0)
    ]
    (tmp_path / "starts.json").write_text(json.dumps(told), "utf-8")
    assert splash.read_times(tmp_path)["drawn"] == 7.0
    (tmp_path / "starts.json").write_text(json.dumps(told[-1:]), "utf-8")
    assert splash.read_times(tmp_path)["drawn"] == splash.USUAL


@pytest.mark.skipif(sys.platform != "win32", reason="it is a window of Windows")
def test_the_window_comes_and_goes(tmp_path):
    import ctypes

    def is_there() -> bool:
        return bool(ctypes.windll.user32.FindWindowW("FacefinderSplash", None))

    splash.show(tmp_path)
    end = time.monotonic() + 10
    while not is_there() and time.monotonic() < end:
        time.sleep(0.05)
    assert is_there()
    splash.close()
    while is_there() and time.monotonic() < end:
        time.sleep(0.05)
    assert not is_there()
