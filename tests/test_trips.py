"""The trips and days out, their page, and how the screensaver uses them."""

import random
import time
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import add_photo, unit

from facefinder import db, labels
from facefinder.dates import folder_date
from facefinder.metadata import written_date
from facefinder.pages import Search, choose_best
from facefinder.saver import KINDS, Chooser, Photo, Saver
from facefinder.trips import (
    Trips,
    choose_covers,
    find_again,
    find_trips,
    free_photos,
    is_about_a_place,
    keep_covers,
    make_trip,
    put_back,
    put_photos,
    rename,
    set_cover,
    set_wrong,
    who_went,
)
from facefinder.trips_page import Filter, _All, _choose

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
    media.get = lambda kind, item, hurry=False: tmp_path / "copy.jpg"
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
    assert known["title"] == "Escapada a Roma" and not known["on"]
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


def see(con, photos, label=""):
    """Say what is seen in some photos. Without a label, something ordinary."""
    names = [*labels.LABELS, *labels.ORDINARY]
    with np.load(labels.FILE) as known:
        # Something that is only like that one, and not like the others
        vector = np.linalg.pinv(known["vectors"].astype(np.float32))[
            :, names.index(label or "a car")
        ]
    vector /= np.linalg.norm(vector)
    con.executemany(
        "INSERT INTO looks VALUES (?, NULL, ?)", [(i, db.to_blob(vector)) for i in photos]
    )
    con.commit()


def test_the_labels_say_what_tells_a_trip_from_others(lived) -> None:
    con = lived
    see(con, [photo.id for photo in db.all_photos(con)])
    rome, segovia = shoot(con, "2018-08-10", ROME, 9), shoot(con, "2018-10-20", SEGOVIA, 9)
    see(con, rome[:4], "Ruinas")
    see(con, rome[4:6], "Nieve")  # too few
    see(con, rome[6:])
    see(con, segovia)
    trips, made = find_trips(con), labels.Labels()
    day, trip = trips
    assert made.of(con, trips) == {trip.key: ["Escapada", "Ruinas"], day.key: ["Escapada"]}
    labels.set_labels(con, day, ["Con los primos"], trips)
    labels.set_labels(con, trip, [], trips)
    assert made.of(con, trips) == {trip.key: [], day.key: ["Con los primos"]}
    # They stay when there are more photos of it
    more = shoot(con, "2018-10-21", SEGOVIA, 6)
    see(con, more)
    trips = find_trips(con)
    assert made.of(con, trips)[trips[0].key] == ["Con los primos"]
    labels.set_labels(con, trips[1], None, trips)
    assert made.of(con, trips)[trips[1].key] == ["Escapada", "Ruinas"]


def test_who_is_in_a_single_photo_also_went(lived) -> None:
    con = lived
    ana, ben = (db.person_id(con, name, create=True) for name in ("Ana", "Ben"))
    rome = shoot(con, "2018-08-10", ROME, 30)
    for i, photo in enumerate(rome):
        con.execute("INSERT INTO faces(photo_id, person_id) VALUES (?, ?)", (photo, ana))
        if i < 2:
            con.execute("INSERT INTO faces(photo_id, person_id) VALUES (?, ?)", (photo, ben))
    con.commit()
    trips = find_trips(con)
    went = who_went(con, trips)
    assert went == {trips[0].key: [ana, ben]}

    class Lib:
        def people(self):
            return db.list_people(con)

    known = _All(trips, {}, [], {trips[0].key: ["Ruinas"]}, went)

    def found(**query) -> int:
        return len(_choose(Lib(), known, Filter.read(Lib(), query)))

    assert found() == found(p=str(ana)) == found(p=str(ben)) == 1
    assert found(e="Nieve") == found(dias="no") == found(q="roma nieve") == 0
    assert found(q="ruinas ROMA 2018 ana") == found(e="Ruinas", dias="si") == 1
    chosen = Filter("con espacio", "Ruinas", ana, False)
    assert "e=Ruinas" in chosen.address() and "dias=no" in chosen.address()


def test_the_user_puts_photos_in_another_trip_or_in_none(lived) -> None:
    con, kept = lived, Trips()
    rome, outing = shoot(con, "2018-08-10", ROME, 6), shoot(con, "2018-10-20", SEGOVIA, 8)
    old = shoot(con, "2011-01-01", None, 1)  # a camera with a wrong date
    day, trip = kept.list(con)
    near = shoot(con, "2018-08-20", HOME, 1)
    before = put_photos(con, [*outing[:2], *old, *near], trip.key)
    put_photos(con, outing[2:3], "")
    now, more = kept.list(con)
    assert now.key == day.key and more.key == trip.key
    assert now.photos == tuple(outing[3:])
    assert more.photos == (*old, *rome, *near, *outing[:2])
    assert more.when == "10 al 20 de agosto de 2018"  # not since 2011, nor until October
    assert find_again(trip.key, [now, more]) == more
    rename(con, more, "Verano", [now, more])
    shoot(con, "2018-08-11", ROME, 5)  # and there are more photos later
    more = kept.list(con)[1]
    assert more.title == "Verano" and len(more.photos) == 15
    put_back(con, before)
    now, more = kept.list(con)
    assert len(now.photos) == 7 and len(more.photos) == 11
    put_photos(con, now.photos, "")
    assert [one.title for one in kept.list(con)] == ["Verano"]  # the other one is empty


def test_those_almost_equal_go_together(lived) -> None:
    rome = shoot(lived, "2018-08-10", ROME, 8)
    lived.execute("UPDATE photos SET stack = ? WHERE id IN (?, ?)", (rome[0], *rome[:2]))
    put_photos(lived, rome[:1], "")
    assert Trips().list(lived)[0].photos == tuple(rome[2:])


def test_a_trip_made_by_hand(lived) -> None:
    con, kept = lived, Trips()
    rome = shoot(con, "2018-08-10", ROME, 6)
    home = shoot(con, "2018-04-02", HOME, 2) + shoot(con, "2018-04-03", HOME, 1)
    unknown = shoot(con, "2018-04-02", HOME, 1)
    con.execute("UPDATE photos SET taken = NULL, year = NULL WHERE id = ?", unknown)
    con.commit()
    trips = kept.list(con)
    assert free_photos(con, trips, "2018-04-01", "2018-08-30") == [
        photo for photo in free_photos(con, [], "2018-04-01", "2018-08-30") if photo not in rome
    ]
    key = make_trip(con, "  En  casa ")
    assert len(kept.list(con)) == 1  # it has no photos yet
    before = put_photos(con, [*home, rome[0]], key)
    first, made = kept.list(con)
    assert (made.title, made.photos, made.key) == ("En casa", (*home, rome[0]), key)
    assert first.photos == tuple(rome[1:])
    rename(con, made, "Obras", [first, made])
    assert find_again(key, kept.list(con)).title == "Obras"
    set_wrong(con, key)  # its photos are again where they were
    assert [trip.photos for trip in kept.list(con)] == [tuple(rome)]
    assert [trip.key for trip in kept.list(con, wrong=True)] == [key]
    set_wrong(con, key, wrong=False)
    put_back(con, before)
    assert len(kept.list(con)) == 1 and db.read_setting(con, "trips_made", {}) == {}
    # Nothing says when
    put_photos(con, unknown, make_trip(con, "Antiguo"))
    old = kept.list(con)[-1]
    assert (old.title, old.when, old.year, old.is_day) == ("Antiguo", "Sin fecha", 0, False)
    # Another trip that is not there any more is never taken for one of these
    assert find_again("2018-04-02|2018-04-02|Roma", [old]) is None


def test_after_seeing_a_whole_trip_everything_comes_back(travelled) -> None:
    saver, *_ = travelled
    saver.change(trips=[saver.list_trips()[0]["key"]])
    _usable(saver)
    saver._end_trips()
    assert saver.settings.trips  # some have not been seen since it was chosen
    for photo in saver._chooser.photos:
        saver._chooser.shown[photo] = time.time() + 1
    saver._end_trips()
    assert not saver.settings.trips


def test_nobody_waits_for_the_trips_to_be_found_again(lived) -> None:
    trips = Trips()
    trips.calm = True
    assert trips.list(lived) == []  # the first time there is nothing else to show
    shoot(lived, "2018-08-10", ROME, 6)
    trips.list(lived)  # those that there were, unless they have already been found
    end = time.monotonic() + 10
    while not trips.list(lived) and time.monotonic() < end:
        time.sleep(0.05)
    assert [trip.title for trip in trips.list(lived)] == ["Roma"]


def test_the_trip_is_said_over_its_photos_without_repeating_the_place(travelled) -> None:
    from facefinder.saver import rest_of_place

    saver, trip, ana, _ = travelled
    _usable(saver)
    assert saver.tell_place(saver._known(trip[0])) == {"trip": "Roma", "place": ""}
    assert rest_of_place("Funchal, Portugal", "Madeira") == "Funchal, Portugal"
    assert rest_of_place("Nueva York, Estados Unidos", "Estados Unidos") == "Nueva York"
    assert rest_of_place("Roma, Italia", "Roma") == ""
    assert rest_of_place("Roma, Italia", "") == "Roma, Italia"
    saver.settings.guests, saver.settings.since = [ana], time.time() - 1
    saver.settings.until = time.time() + 3600
    (known,) = saver.list_trips()
    assert known["guests"] and known["title"] == "Escapada a Roma"


def test_the_first_page_shows_people_and_some_landscapes(con) -> None:
    lib = SimpleNamespace(con=con, labels=labels.Labels(), people=lambda: [])
    days = [shoot(con, f"2018-05-{day:02}")[0] for day in range(1, 29)]
    photos = db.all_photos(con, waiting=True)
    con.execute("UPDATE photos SET hash = randomblob(32)")
    assert choose_best(lib, photos) == photos  # nobody is known yet
    ana, unseen = (db.person_id(con, name, create=True) for name in ("Ana", "Grupo 01"))
    con.execute("UPDATE people SET hidden = 1 WHERE id = ?", (unseen,))

    def put(photo, person, size=20):
        con.execute(
            "INSERT INTO faces (photo_id, x, y, w, h, person_id) VALUES (?, 0, 0, 90, ?, ?)",
            (photo, size, person),
        )

    hers, seas, others = days[:14], days[14:24], days[24:]
    for photo in hers:
        put(photo, ana)
    see(con, seas, "Mar")
    see(con, others)
    put(others[0], unseen)
    put(seas[0], None)  # a stranger, far away on the beach
    mixed = [*seas[:2], *hers[:7], *seas[2:4], *others, *hers[7:], *seas[4:]]
    known = {photo.id: photo for photo in photos}
    best = [p.id for p in choose_best(lib, [known[i] for i in mixed])]
    assert best == [*hers[:7], seas[2], *hers[7:], seas[4]]
    con.execute("UPDATE photos SET hash = NULL WHERE id = ?", (others[1],))  # not looked at yet
    assert others[1] in [p.id for p in choose_best(lib, photos)]
    put(others[2], None, 300)  # a portrait of somebody without a name
    assert others[2] in [p.id for p in choose_best(lib, photos)]
    everything = Search.read(lib, {"ver": "todas"})
    assert everything.every and everything.is_empty and "ver=todas" in everything.address()
    assert not Search.read(lib, {}).every


def test_a_label_can_be_called_in_another_way(lived) -> None:
    con = lived
    shoot(con, "2018-08-10", ROME, 9)
    shoot(con, "2018-08-12", ROME, 9)
    shoot(con, "2018-10-20", SEGOVIA, 9)
    trips, made = find_trips(con), labels.Labels()
    assert [made.of(con, trips)[trip.key] for trip in trips] == [["Escapada"], ["Viaje"]]
    labels.set_labels(con, trips[1], ["Viaje", "Con amigos", "Sol", "Vino"], trips)
    labels.rename_label(con, "Escapada", "Excursión")
    labels.rename_label(con, "Con amigos", "Amigos")
    labels.rename_label(con, "Excursión", "Salida")
    now = made.of(con, trips)
    assert [now[trip.key] for trip in trips] == [["Salida"], ["Viaje", "Amigos", "Sol", "Vino"]]


def test_the_user_chooses_the_photo_of_a_trip(lived) -> None:
    con = lived
    rome = shoot(con, "2018-08-10", ROME, 6) + shoot(con, "2018-08-12", ROME, 6)
    con.execute("UPDATE photos SET hash = randomblob(32)")
    trips = find_trips(con)
    first = choose_covers(con, trips)
    before = set_cover(con, trips[0], rome[4], trips)
    assert choose_covers(con, trips) == {trips[0].key: rome[4]} != first
    shoot(con, "2018-08-13", FLORENCE, 6)  # the trip grows, and keeps it
    longer = find_trips(con)
    assert longer[0].key != trips[0].key
    assert choose_covers(con, longer) == {longer[0].key: rome[4]}
    set_cover(con, longer[0], rome[5], longer)
    assert len(db.read_setting(con, "trip_covers", {})) == 1
    con.execute("UPDATE photos SET hash = NULL WHERE id = ?", (rome[5],))  # it is not here
    assert choose_covers(con, longer)[longer[0].key] in longer[0].photos
    keep_covers(con, before)
    assert choose_covers(con, trips) == first


def test_the_most_important_trips_go_first(lived) -> None:
    con = lived
    shoot(con, "2018-10-20", SEGOVIA, 9)  # one day with many photos
    for day in range(10, 14):
        shoot(con, f"2018-08-{day}", ROME, 2)
    trips = find_trips(con)
    assert [trip.title for trip in trips] == ["Segovia", "Roma"]
    known = _All(trips, {}, [], {t.key: [] for t in trips}, {t.key: [] for t in trips})

    class Lib:
        def people(self):
            return []

    chosen = Filter.read(Lib(), {"orden": "importancia"})
    assert Filter.read(Lib(), {}).best is False and "orden=importancia" in chosen.address()
    assert [trip.title for trip in _choose(Lib(), known, chosen)] == ["Roma", "Segovia"]


def test_what_is_sent_during_a_trip_may_be_of_anywhere(lived) -> None:
    there = shoot(lived, "2018-08-10", ROME, 3) + shoot(lived, "2018-08-12", ROME, 3)
    mine = shoot(lived, "2018-08-11", None, 1)
    sent = shoot(lived, "2018-08-11", None, 2, "movil Ines")
    with lived:
        for i, photo in enumerate(sent):
            lived.execute(
                "UPDATE files SET path = ? WHERE photo_id = ?",
                (f"movil Ines/IMG-20180811-WA00{i}.jpg", photo),
            )
    (trip,) = find_trips(lived)
    assert set(trip.photos) == {*there, *mine}


def test_a_weekend_after_a_far_trip_is_another_one(lived) -> None:
    far = shoot(lived, "2018-08-10", ROME, 4) + shoot(lived, "2018-08-12", ROME, 4)
    after = shoot(lived, "2018-08-14", SEGOVIA, 8)
    last, first = find_trips(lived)
    assert set(first.photos) == set(far) and set(last.photos) == set(after)
