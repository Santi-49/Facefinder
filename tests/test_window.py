"""The bar of the window has the colours of the page."""

import ctypes
import re
import sys
from pathlib import Path

import pytest

from facefinder import window

STYLE = Path(window.__file__).parent / "static" / "style.css"


def test_the_bar_has_the_colours_of_the_page():
    found = re.findall(r"--shell: (#\w+);.*?--ink: (#\w+);", STYLE.read_text("utf-8"))
    assert found[:2] == [window.LIGHT, window.DARK]
    assert window.to_number("#1b211e") == 0x1E211B


@pytest.mark.skipif(sys.platform != "win32", reason="it needs Windows")
def test_windows_paints_the_bar():
    user = ctypes.windll.user32
    user.CreateWindowExW.restype = ctypes.c_void_p
    ours = user.CreateWindowExW(0, "STATIC", "bar", 0xCF0000, 0, 0, 90, 90, None, None, None, None)
    try:
        assert ours
        for dark in (False, True):
            assert window.paint(ours, dark) == (sys.getwindowsversion().build >= 22000)
        window.is_dark()
        window.find_ours()
    finally:
        user.DestroyWindow(ctypes.c_void_p(ours))
