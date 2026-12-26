"""The trips and days out, their page, and how the screensaver uses them."""

import random
import time

import numpy as np
import pytest
from conftest import add_photo, unit

from facefinder import db
from facefinder.dates import folder_date
from facefinder.metadata import written_date
from facefinder.saver import KINDS, Chooser, Photo, Saver
from facefinder.trips import Trips, find_again, find_trips, is_about_a_place, set_wrong

HOME = (40.42, -3.70, "Madrid, Madrid, España")
ROME = (41.90, 12.48, "Roma, Lacio, Italia")
FLORENCE = (43.77, 11.25, "Florencia, Toscana, Italia")
SEGOVIA = (40.95, -4.12, "Segovia, Segovia, España")


def shoot(con, taken, where=None, times=1, folder="movil"):
    """Add some photos of a day."""
    ids = []
    for i in range(times):
        photo = add_photo(con, f"{folder}/{taken}-{where and where[2]}-{i}.jpg", int(taken[:4]))
        lat, lon, place = where or (None, None, None)
        con.execute(
            "UPDATE photos SET taken = ?, lat = ?, lon = ?, place = ? WHERE id = ?",
            (taken, lat, lon, place, photo),
        )
        ids.append(photo)
    con.commit()
    return ids


@pytest.fixture
def lived(con):
    """Photos at home in every month of a year."""
    for month in range(1, 13):
        shoot(con, f"2018-{month:02}-05", HOME, 2)
    return con


def test_finds_the_days_far_from_home(lived) -> None:
    con = lived
    rome = shoot(con, "2018-08-10", ROME, 6) + shoot(con, "2018-08-11", None, 2)
    rome += shoot(con, "2018-08-12", ROME, 6) + shoot(con, "2018-08-13", FLORENCE, 3)
    shoot(con, "2018-08-14", None, 3)  # nobody knows where: they may be at home already
    shoot(con, "2018-08-13", HOME, 1)  # someone who did not go
    outing = shoot(con, "2018-10-20", SEGOVIA, 6)
    shoot(con, "2018-11-20", SEGOVIA, 2)  # just passing by
    day, trip = find_trips(con)
    assert day.photos == tuple(outing) and day.is_day
    assert (day.title, day.when) == ("Segovia", "20 de octubre de 2018")
    assert sorted(trip.photos) == sorted(rome) and not trip.is_day
    assert (trip.title, trip.place, trip.when) == ("Roma", "Italia", "10 al 13 de agosto de 2018")


def test_a_trip_at_the_turn_of_the_year(lived) -> None:
    shoot(lived, "2018-12-30", ROME, 3)
    shoot(lived, "2019-01-02", FLORENCE, 3)
    (trip,) = find_trips(lived)
    assert trip.when == "30 de diciembre de 2018 al 2 de enero de 2019"
    assert trip.title == "Italia" and trip.place == ""


def test_without_knowing_where_the_house_is_there_are_no_trips(con) -> None:
    assert find_trips(con) == []
    shoot(con, "2018-08-10", ROME, 6)
    assert find_trips(con) == []


def test_the_grandparents_and_a_new_house_are_not_a_trip(lived) -> None:
    for year in (2020, 2021):  # they moved
        for month in range(1, 13):
            shoot(lived, f"{year}-{month:02}-05", SEGOVIA, 5)
            if month % 3 == 0:
                shoot(lived, f"{year}-{month:02}-12", HOME, 5)
    assert find_trips(lived) == []


def test_the_name_of_the_folder_tells_where_the_old_photos_are(con) -> None:
    db.person_id(con, "Lucena", create=True)
    trip = shoot(con, "2014-05", None, 6, "2014/1405 MARRAKECH")
    shoot(con, "2016-05", None, 6, "2016/1605 MARRAKECH")  # another time
    shoot(con, "2014-06", None, 6, "2014/1406 CUMPLEAÑOS LUCENA")
    shoot(con, "2014-07", None, 6, "2014/1407 Navidad")
    shoot(con, "2014-08", None, 2, "2014/1408 PARIS")  # too few
    last, first = find_trips(con)
    assert first.photos == tuple(trip) and first.title == "Marrakech"
    assert (first.when, last.when) == ("mayo de 2014", "mayo de 2016")
    assert is_about_a_place("Fin de semana en Burgos")
    assert not is_about_a_place("Cole de Ana")


def test_the_folder_names_the_trip_and_completes_it(lived) -> None:
    known = shoot(lived, "2018-08-10", ROME, 6, "2018/1808 VACACIONES EN ITALIA")
    more = shoot(lived, "2018-08", None, 2, "2018/1808 VACACIONES EN ITALIA")
    (trip,) = find_trips(lived)
    assert trip.title == "Vacaciones en Italia" and sorted(trip.photos) == known + more


def test_a_trip_is_found_again_with_more_photos(lived) -> None:
    shoot(lived, "2018-08-10", ROME, 6)
    trips = Trips()
    (before,) = trips.list(lived)
    assert trips.list(lived) is not trips._found
    extra = shoot(lived, "2018-08-12", ROME, 6)
    (now,) = trips.list(lived)
    assert now.key != before.key and find_again(before.key, [now]) is now
    assert set(extra) <= trips.photos(lived, [before.key])
    assert find_again("2017-01-01|2017-01-03|Roma", [now]) is None
    assert find_again("nonsense", [now]) is None
    set_wrong(lived, before.key)
    assert trips.list(lived) == []
    set_wrong(lived, before.key, wrong=False)
    assert trips.list(lived) == [now]


def _photo(i, who=(), nobody=False, day=10):
    return Photo(i, frozenset(who), 2018, f"2018-08-{day}", "", "Roma", nobody=nobody)


def test_shows_a_place_after_some_photos_of_the_same_trip() -> None:
    random.seed(1)
    people = [_photo(i, {1}, day=10 + i % 3) for i in range(1, 13)]
    places = [_photo(i, nobody=True, day=10 + i % 3) for i in range(100, 103)]
    chooser = Chooser({p.id: p for p in people}, [1], {}, scenery=[people + places])
    shown = [chooser.choose(calm).photos[0].id for calm in (True, False) * 8]
    where = [n for n, i in enumerate(shown) if i >= 100]
    assert where[:3] == [3, 7, 11] and len(where) == 3  # and none of them twice


@pytest.fixture
def travelled(lived, tmp_path):
    """A trip with photos of Ana, of nobody, and of a family that lives in Madrid."""
    con = lived
    trip = shoot(con, "2018-08-10", ROME, 14)
    ana = db.person_id(con, "Ana", create=True)
    ben = db.person_id(con, "Ben", create=True)
    for photo, who in ((trip[0], ana), (trip[1], ana), (trip[2], ana), (trip[3], None)):
        con.execute(
            "INSERT INTO faces(photo_id, embedding, person_id, source, quality) VALUES (?,?,?,?,?)",
            (photo, db.to_blob(unit(1)), who, "manual" if who else None, 25),
        )
    for i, (photo,) in enumerate(con.execute("SELECT id FROM photos WHERE place LIKE 'Madrid%'")):
        con.execute(
            "INSERT INTO faces(photo_id, embedding, person_id, source) VALUES (?, ?, ?, 'manual')",
            (photo, db.to_blob(unit(2)), ana if i % 2 else ben),
        )
    con.commit()
    media = type("M", (), {})()
    media.get = lambda kind, item: tmp_path / "copy.jpg"
    media.path = lambda kind, item: tmp_path / kind / f"{item}.jpg"
    made = Saver(tmp_path / "faces.db", media)
    yield made, trip, ana, ben
    made.settings.on = False


def _usable(saver):
    saver._loaded = 0
    saver._look_again()
    saver._for = saver._wanted()
    return set(saver._chooser.photos)


def test_the_screensaver_can_show_only_a_trip(travelled) -> None:
    saver, trip, ana, ben = travelled
    assert not _usable(saver) & set(trip[3:])
    assert saver._chooser.places == set(trip[4:])  # not the one with a stranger
    (known,) = saver.list_trips()
    assert known["title"] == "Roma" and not known["on"]
    saver.change(trips=[known["key"]])
    assert saver.list_trips()[0]["on"]
    assert _usable(saver) == set(trip)
    saver.change(trips=["2001-01-01|2001-01-02|Nada"])  # it does not exist any more
    assert _usable(saver) and not _usable(saver) & set(trip[3:])
    with pytest.raises(ValueError):
        saver.change(trips=[3])


def test_the_guests_only_see_photos_of_theirs_also_in_a_trip(travelled) -> None:
    saver, trip, ana, ben = travelled
    key = saver.list_trips()[0]["key"]
    saver.change(trips=[key], everything=True)
    saver.settings.since, saver.settings.until = time.time() - 1, time.time() + 3600
    saver.settings.guests = [ana]
    assert _usable(saver) == set(trip[:3]) and not saver._chooser.places
    saver.settings.guests = [ben]  # Ben was not there: any of the photos of Ben
    assert _usable(saver) and not saver._chooser.places
    assert all(p.who == {ben} for p in saver._chooser.photos.values())
    # The landscapes come too if they are wanted, but only where the guests were
    saver.change(guest_scenery=True)
    assert _usable(saver) and not saver._chooser.places
    assert all(p.who == {ben} for p in saver._chooser.photos.values())
    saver.settings.guests = [ana]
    assert _usable(saver) == set(trip[:3]) and saver._chooser.places == set(trip[4:])


def test_the_screens_and_papers_of_a_trip_are_not_shown(travelled) -> None:
    saver, trip, *_ = travelled
    kinds = np.load(KINDS)
    con = db.connect(saver.database)
    for photo, kind in ((trip[4], "plain"), (trip[5], "good")):
        vector = kinds[kind][0].astype(np.float16).tobytes()
        con.execute("INSERT INTO looks VALUES (?, NULL, ?)", (photo, vector))
    con.execute("UPDATE files SET path = 'Screenshot_1.jpg' WHERE photo_id = ?", (trip[6],))
    con.commit()
    con.close()
    _usable(saver)
    assert not {trip[4], trip[6]} & saver._chooser.places and trip[5] in saver._chooser.places


def test_a_place_goes_on_after_opening_the_program_again(travelled) -> None:
    saver, trip, *_ = travelled
    _usable(saver)
    saver._place = {"photos": [trip[7]]}
    saver._resumed = False
    saver._resume()
    assert saver._first.photos[0].id == trip[7]


def test_an_impossible_date_stops_nothing(lived) -> None:
    assert folder_date("2018/20180230_120000.jpg") == "2018-02"
    assert written_date("2018:02:30 10:00:00") == "2018-02"
    rome = shoot(lived, "2018-08-10", ROME, 6)
    shoot(lived, "2018-02-30", HOME, 1)  # as it was kept by older versions
    (trip,) = find_trips(lived)
    assert set(trip.photos) == set(rome)


def test_the_last_day_without_a_position_is_not_another_trip():
    from facefinder.trips import _join_halves, _Shot

    def shot(day, place="", name="", item=[0]):  # noqa: B006
        item[0] += 1
        return _Shot(item[0], day, 36.5 if place else None, 29.1 if place else None, place, name)

    there = [shot("2023-08-06", "Ölüdeniz, Muğla, Turquía"), shot("2023-08-11", name="Turquia")]
    last = [shot("2023-08-12", name="Turquia")]
    other = [shot("2023-08-14", name="Cadaques")]
    later = [shot("2023-08-20", name="Turquia")]
    found = _join_halves([last, there, later, other])
    assert [len(trip) for trip in found] == [3, 1, 1]


def test_a_trip_keeps_the_name_that_it_is_given(monkeypatch, tmp_path):
    from facefinder import db
    from facefinder import trips as module

    con = db.connect(tmp_path / "faces.db")
    one = module.Trip("Turquía", "", "2023-08-01", "2023-08-12", (1, 2))
    monkeypatch.setattr(module, "find_trips", lambda con: [one])
    trips = module.Trips()
    module.rename(con, one, "  Turquía en  familia ", trips.list(con))
    [named] = trips.list(con)
    assert named.title == "Turquía en familia" and named.key == one.key
    grown = module.Trip("Turquía", "", "2023-08-01", "2023-08-13", (1, 2, 3))
    monkeypatch.setattr(module, "find_trips", lambda con: [grown])
    [now] = module.Trips().list(con)
    assert now.title == "Turquía en familia"
    module.rename(con, now, "Otro", [now])
    assert [t.title for t in module.Trips().list(con)] == ["Otro"]
    module.rename(con, now, "", [now])
    assert [t.title for t in module.Trips().list(con)] == ["Turquía"]


def test_a_trip_says_who_went_only_if_it_means_something(lived) -> None:
    import json

    from facefinder.trips import with_whom

    people = {}
    with lived:
        for name in ("Santi", "Elena Ruiz", "Ana", "Ben", "Carla", "Dani"):
            people[name] = lived.execute("INSERT INTO people(name) VALUES (?)", (name,)).lastrowid
        groups = [
            {"name": "De casa", "people": [people["Santi"]], "home": True},
            {"name": "Amigos Santi", "people": [people[n] for n in ("Ana", "Ben", "Carla")]},
        ]
        lived.execute(
            "INSERT OR REPLACE INTO settings VALUES ('families', ?)", (json.dumps(groups),)
        )

    def title(*names, folder="movil"):
        photos = shoot(lived, title.day, ROME, 10, folder)
        with lived:
            lived.executemany(
                "INSERT INTO faces(photo_id, x, y, w, h, person_id) VALUES (?, 0, 0, 9, 9, ?)",
                [(photo, people[name]) for photo in photos for name in names],
            )
        trips = with_whom(lived, find_trips(lived))
        return next(trip.title for trip in trips if set(photos) <= set(trip.photos))

    for year in (2019, 2022, 2025):
        for month in range(1, 13):
            shoot(lived, f"{year}-{month:02}-05", HOME, 2)
    title.day = "2018-08-10"
    assert title("Santi", "Elena Ruiz") == "Roma con Elena"
    title.day = "2018-10-10"
    assert title("Santi", "Ana", "Ben", "Carla") == "Roma con amigos de Santi"
    title.day = "2019-08-10"
    assert title("Santi") == "Roma"
    title.day = "2022-08-10"
    assert title("Elena Ruiz", "Dani", "Ana", "Ben") == "Roma"  # of everywhere
    title.day = "2025-08-10"
    assert title("Elena Ruiz", folder="2025/2508 ROMA ABUELOS") == "Roma Abuelos"
