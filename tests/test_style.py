"""The measures of the interface: see the top of style.css."""

import re
from pathlib import Path

import pytest

from facefinder.app import STATIC

STYLE = (STATIC / "style.css").read_text("utf-8")
HAIR = {"1px"}  # what keeps two bars apart
SPACE = re.compile(r"(?<![\w-])(padding|margin|gap|row-gap|column-gap)(?:-[a-z-]+)?:([^;}]+)")


def test_the_spaces_are_those_of_the_scale():
    spaces = dict(re.findall(r"(--space-\d): (\d+)px", STYLE))
    assert list(spaces.values()) == ["4", "8", "12", "16", "24", "32", "48", "64"]
    loose = {
        size
        for _, value in SPACE.findall(STYLE)
        for size in re.findall(r"(?<![\w-])\d*\.?\d+(?:px|em|rem)\b", value)
    }
    assert loose <= HAIR, f"out of the scale: {sorted(loose - HAIR)}"


@pytest.mark.parametrize("path", sorted(STATIC.parent.glob("*.py")), ids=lambda path: path.name)
def test_no_page_writes_its_own_spaces(path: Path):
    if path.name == "tour.py":  # they are drawings
        return
    for style in re.findall(r"\.style\((.+?)\)|style=\"(.+?)\"", path.read_text("utf-8")):
        assert not SPACE.search("".join(style)), "".join(style)


def test_the_phone_and_the_program_have_one_title():
    for name in ("phone.html", "pin.html", "explore.html"):
        assert (STATIC / name).read_text("utf-8").count("<h1") <= 1
