"""Name the places where photos were taken, without asking anyone on the internet."""

import gzip
import re
import unicodedata
from functools import cache
from pathlib import Path

import numpy as np

TOWNS = Path(__file__).parent / "static" / "places.tsv.gz"  # GeoNames, CC BY 4.0
FARTHEST = 60  # kilometres to the closest town
SAME = {
    "girona": "gerona", "lleida": "lerida", "eivissa": "ibiza", "alacant": "alicante",
    "donostia": "san sebastian", "bizkaia": "vizcaya", "gipuzkoa": "guipuzcoa",
    "andorra la vella": "andorra la vieja",
}  # fmt: skip


def fold(text: str) -> str:
    """Simplify a text for comparing: 'NI@OS', which some old names have, is 'niños'."""
    plain = unicodedata.normalize("NFD", text.lower().replace("@", "n"))
    if plain.isascii():
        return plain
    return "".join(letter for letter in plain if not unicodedata.combining(letter))


@cache
def _towns() -> tuple[np.ndarray, list[tuple[str, str, str]]]:
    with gzip.open(TOWNS, "rt", encoding="utf-8") as file:
        rows = [line.rstrip("\n").split("\t") for line in file]
    return np.array([row[:2] for row in rows], np.float32), [tuple(row[2:]) for row in rows]


def town_names() -> list[tuple[str, str, str]]:
    """Return every town with its region and its country, the largest ones first."""
    return _towns()[1]


def name_place(latitude: float, longitude: float) -> str | None:
    """Return the closest town, its region and its country."""
    points, names = _towns()
    dy = points[:, 0] - latitude
    dx = ((points[:, 1] - longitude + 180) % 360 - 180) * np.cos(np.radians(latitude))
    distance = dx * dx + dy * dy
    closest = int(distance.argmin())
    if distance[closest] ** 0.5 * 111 > FARTHEST:
        return None  # the open sea
    town, region, country = names[closest]
    return ", ".join(dict.fromkeys(part for part in (town, region, country) if part))


def find_town(text: str) -> tuple[float, float] | None:
    """Return where a town is. When several share a name, the largest one."""
    wanted = SAME.get(fold(text.strip()), fold(text.strip()))
    points, names = _towns()
    for index, (town, region, country) in enumerate(names):
        if wanted in (fold(town), fold(f"{town}, {region}"), fold(f"{town}, {country}")):
            return float(points[index, 0]), float(points[index, 1])
    return None


def locate(towns: set[str]) -> dict[str, tuple[float, float]]:
    """Return where some towns are, by their simplified names: the largest one of each."""
    wanted = {SAME.get(town, town): town for town in towns}
    found: dict[str, tuple[float, float]] = {}
    sizes = {len(name) for name in wanted}
    points, names = _towns()
    for index, (town, *_) in enumerate(names):
        if len(town) not in sizes:  # simplifying all of them takes seconds
            continue
        if (name := wanted.get(fold(town))) and name not in found:
            found[name] = float(points[index, 0]), float(points[index, 1])
            if len(found) == len(wanted):
                break
    return found


def matches(text: str, words: list[str]) -> bool:
    """Tell whether a text has all the words. Long ones may be incomplete."""
    folded = fold(text)
    return all(
        re.search(rf"(?<![^\W\d_]){re.escape(word)}" + ("" if len(word) > 3 else r"(?![^\W\d_])"),
                  folded)
        for word in words
    )  # fmt: skip


def words_of(text: str) -> list[str]:
    """Split a search into words that can be looked for with matches."""
    folded = fold(text.strip())
    folded = SAME.get(folded, folded)
    small = {"de", "la", "el", "los", "las", "en", "un", "una", "y", "con", "del"}
    words = re.findall(r"\w+", folded)
    return [word for word in words if word not in small] or words
