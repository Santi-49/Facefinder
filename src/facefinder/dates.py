"""Dates that may lack the day or the month: '2005-02-20', '2005-02' or '2005'."""

import re
from datetime import date

# Names given by phones: 20181231_132402, 20181231132402 or 2018-12-31
FULL_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d\d)-?(0[1-9]|1[0-2])-?(0[1-9]|[12]\d|3[01])(?=\d{6}\D|\D|$)"
)
MONTHS = (
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"
).split()


def without_impossible_day(value: str) -> str:
    """Leave only the month of dates such as 2018-02-30, which some cameras and names have."""
    try:
        date.fromisoformat(value)
    except ValueError:
        return value[:7]
    return value


def folder_date(path: str) -> str | None:
    """Read the date from names such as '2018/1812 LAPONIA (3).JPG' or 'IMG-20220730-WA5.jpg'."""
    named = FULL_DATE.search(path.rsplit("/", 1)[-1])
    if named:
        return without_impossible_day("-".join(named.groups()))
    year = re.match(r"(19|20)\d\d", path)
    if not year:
        return None
    for part in reversed(path.split("/")[1:]):
        month = re.match(r"(\d\d)(0[1-9]|1[0-2])(?!\d)", part)
        # A folder may hold photos of the months around New Year
        if month and abs(int(month[1]) - int(year[0]) % 100) <= 1:
            return f"{year[0][:2]}{month[1]}-{month[2]}"
    return year[0]


def best_date(folder: str | None, camera: str | None) -> str | None:
    """Trust the folder, and the camera only when it agrees: its clock may be wrong."""
    return camera if camera and (not folder or camera.startswith(folder)) else folder


def parse(text: str) -> str | None:
    """Read a date as people write it: 20/02/2005, 20 de febrero de 2005,
    2/2005 or 2005. None if it is not one, or has
    not come yet."""
    text = text.lower().replace(" de ", " ").replace(" del ", " ")
    for number, name in enumerate(MONTHS, 1):
        text = text.replace(name, str(number))
    match = re.fullmatch(r"(?:(?:(\d\d?)[/.\- ])?(\d\d?)[/.\- ])?((?:19|20)\d\d)", text.strip())
    if not match:
        return None
    day, month, year = match.groups()
    try:
        if date(int(year), int(month or 1), int(day or 1)) > date.today():
            return None
    except ValueError:
        return None
    return "-".join([year, *(f"{int(part):02}" for part in (month, day) if part)])


def write(value: str) -> str:
    """Write a date in Spanish."""
    year, *rest = value.split("-")
    if not rest:
        return f"en {year}"
    month = MONTHS[int(rest[0]) - 1]
    return f"el {int(rest[1])} de {month} de {year}" if len(rest) > 1 else f"en {month} de {year}"


def ages(born: str, taken: str) -> tuple[int, int]:
    """Return the youngest and oldest someone may be in a photo, as dates may be partial."""

    def limits(value: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
        parts = tuple(int(part) for part in value.split("-"))
        return (*parts, 1, 1)[:3], (*parts, *(12, 31)[len(parts) - 1 :])[:3]

    def years(start: tuple[int, ...], end: tuple[int, ...]) -> int:
        return end[0] - start[0] - (end[1:] < start[1:])

    (first_born, last_born), (first_taken, last_taken) = limits(born), limits(taken)
    return years(last_born, first_taken), years(first_born, last_taken)


def write_age(born: str, taken: str) -> str:
    """Write someone's age in a photo, or nothing if they were not born."""
    low, high = ages(born, taken)
    if high < 0:
        return ""
    low = max(low, 0)
    if low == high:
        return "menos de 1 año" if low == 0 else "1 año" if low == 1 else f"{low} años"
    return f"{low} o {high} años"
