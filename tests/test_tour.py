"""The tutorial says what is in the program, and nothing else."""

import re
from pathlib import Path

import pytest

from facefinder.tour import SCREENS

SOURCES = Path("src/facefinder")


@pytest.mark.parametrize("screen", SCREENS, ids=lambda screen: screen[0])
def test_each_number_has_its_line(screen):
    _, _, drawing, items = screen
    numbers = sorted(int(number) for number in re.findall(r'data-t="(\d+)"', drawing))
    assert numbers == list(range(1, len(items) + 1))


def test_the_buttons_drawn_are_in_the_program():
    program = "".join(
        file.read_text("utf-8")
        for kind in ("*.py", "static/*.js", "static/*.html")
        for file in SOURCES.glob(kind)
        if file.name != "tour.py"
    )
    drawn = "".join(drawing for _, _, drawing, _ in SCREENS)
    texts = re.findall(r'class="btn[^>]*>(?:<span class="label">)?(?:<svg.*?</svg>)?([^<]+)', drawn)
    names = {text.strip() for text in texts} - {"Volver", "Primos", ""}
    assert len(names) > 25
    assert not {name for name in names if name not in program}
