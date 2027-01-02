from datetime import date

import pytest

from facefinder import db, feasts
from facefinder.pace import Pace, say


@pytest.mark.parametrize(
    ("year", "month", "day"), [(2008, 3, 23), (2011, 4, 24), (2023, 4, 9), (2024, 3, 31)]
)
def test_easter(year, month, day):
    assert feasts.easter(year) == date(year, month, day)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Nochebuena 2023", ("nochebuena", 2023, "")),
        ("noche de Reyes de 2010", ("reyes", 2010, "noche")),
        ("semana santa", ("semana-santa", None, "")),
        ("Fin de año 2019", ("nochevieja", 2019, "")),
        ("nieve en invierno", ("invierno", None, "nieve")),
        ("Navidades 2012 en Burgos", ("navidades", 2012, "Burgos")),
        ("playa 2012", ("", None, "playa 2012")),
    ],
)
def test_what_is_said_in_a_search(text, found):
    assert feasts.split(text) == found


def add(con, path, taken, hour=None, stack=None):
    con.execute("INSERT OR IGNORE INTO folders(id, path) VALUES (1, '/nowhere')")
    photo = con.execute(
        "INSERT INTO photos(year, taken, hash, stack) VALUES (?, ?, ?, ?)",
        (int(taken[:4]), taken, path.encode(), stack),
    ).lastrowid
    con.execute(
        "INSERT INTO files(folder_id, path, size, photo_id, state) VALUES (1, ?, 9, ?, ?)",
        (path, photo, db.DONE),
    )
    if hour is not None:
        con.execute("INSERT INTO hours VALUES (?, ?)", (photo, hour))
    con.commit()
    return photo


def sort_out(con, key):
    sure, maybe = feasts.sort_out(con, key, db.all_photos(con, waiting=True))
    return {p.path: p.year for p in sure}, {p.path: p.year for p in maybe}


def test_a_night_goes_on_after_midnight(con):
    add(con, "cena.jpg", "2012-12-24")
    add(con, "copas.jpg", "2012-12-25", hour=2)
    add(con, "comida.jpg", "2012-12-25", hour=14)
    add(con, "unknown.jpg", "2012-12-25", hour=feasts.NONE)
    assert sort_out(con, "nochebuena") == ({"cena.jpg": 2012, "copas.jpg": 2012}, {})
    assert len(sort_out(con, "navidad")[0]) == 4


def test_what_was_sent_the_day_after_is_asked_and_remembered(con):
    add(con, "IMG-20121225-WA0003.jpg", "2012-12-25")
    add(con, "IMG-20121229-WA0004.jpg", "2012-12-29")
    sent = "IMG-20121225-WA0003.jpg"
    assert sort_out(con, "nochebuena") == ({}, {sent: 2012})
    _, maybe = feasts.sort_out(con, "nochebuena", db.all_photos(con, waiting=True))
    feasts.tell(con, "nochebuena", maybe, True)
    assert sort_out(con, "nochebuena") == ({sent: 2012}, {})
    feasts.tell(con, "nochebuena", maybe, False)
    assert sort_out(con, "nochebuena") == ({}, {})
    feasts.forget(con, maybe)
    assert sort_out(con, "nochebuena") == ({}, {sent: 2012})


def test_what_was_sent_has_the_date_of_the_same_photo_of_the_camera(con):
    camera = add(con, "DSC1.jpg", "2012-12-24")
    con.execute("UPDATE photos SET stack = id")
    add(con, "IMG-20121226-WA0003.jpg", "2012-12-26", stack=camera)
    assert len(sort_out(con, "nochebuena")[0]) == 2


def test_the_new_year_is_still_of_the_christmas_of_before(con):
    for day in ("2012-12-26", "2013-01-05", "2013-01-07", "2013-01"):
        add(con, f"{day}.jpg", day)
    assert sort_out(con, "navidades")[0] == {"2012-12-26.jpg": 2012, "2013-01-05.jpg": 2012}
    winter = sort_out(con, "invierno")[0]
    assert len(winter) == 4 and set(winter.values()) == {2012}


def test_a_day_is_also_a_feast(con):
    add(con, "a.jpg", "2012-12-30")
    add(con, "b.jpg", "2013-12-30")
    assert sort_out(con, "2012-12-30") == ({"a.jpg": 2012}, {})
    assert feasts.write("2012-12-30") == "30 de diciembre de 2012"
    assert feasts.name_day(date(2012, 12, 24)) == "nochebuena"
    assert feasts.name_day(date(2012, 12, 30)) == "2012-12-30"
    assert not feasts.find("2012-13-30") and not feasts.find("nothing")


def test_the_hours_are_read_only_of_the_days_after_a_night(con, tmp_path):
    con.execute("INSERT INTO folders(id, path) VALUES (1, ?)", (str(tmp_path),))
    night = add(con, "20121225_013000.jpg", "2012-12-25")
    add(con, "20120725_013000.jpg", "2012-07-25")
    (tmp_path / "20121225_013000.jpg").write_bytes(b"")
    assert feasts.read_hours(con) == 1 and feasts.read_hours(con) == 0
    assert con.execute("SELECT * FROM hours").fetchall() == [(night, 1)]


def test_how_long_is_left_goes_by_what_was_done_lately():
    at = 0.0
    pace = Pace(lambda: at)
    assert say(0, 100e9, pace).startswith("Preparándolo")
    for second in range(0, 61):
        at = float(second)
        pace.note(second * 100e6)
    assert pace.speed == pytest.approx(100e6)
    assert say(6e9, 66e9, pace) == "9 %. Quedan 10 minutos, a 100 MB por segundo. 6,0 GB de 66 GB"
    assert "Queda menos de un minuto" in say(65e9, 66e9, pace)
    assert "Acabando" in say(66e9, 66e9, pace)
    assert "Calculando" in say(1e9, 66e9, Pace())


def test_a_long_video_hardly_changes_how_long_is_left():
    at = 0.0
    pace = Pace(lambda: at, recent=600)
    for done in range(60):
        at = done * 10.0
        pace.note(done)
    before = pace.left(60, 120)
    at += 110  # nothing ends meanwhile
    assert pace.left(60, 120) < 1.3 * before
