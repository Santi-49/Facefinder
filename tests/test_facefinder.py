import dataclasses
import hashlib
import io
import json
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from collections import Counter, deque
from dataclasses import replace
from datetime import date
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import av
import cv2
import numpy as np
import pytest
import uvicorn
from conftest import (
    PNG,
    FakeEngine,
    FakeLooker,
    add_face,
    add_photo,
    person_of,
    unit,
    wait_for_photos,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from facefinder import app as app_module
from facefinder import (
    cast,
    config,
    dates,
    db,
    engine,
    families,
    fetch,
    metadata,
    move,
    nearby,
    people,
    places,
    startup,
    update,
    video,
)
from facefinder.absorb import absorb, candidates
from facefinder.arriving import PART, Piece
from facefinder.duplicates import fingerprint, set_main, stack_photos
from facefinder.fetch import Fetcher
from facefinder.folders import (
    add_folder,
    check_new,
    find_moved,
    list_folders,
    list_ignored,
    list_subfolders,
    move_folder,
    remove_folder,
    set_ignored,
)
from facefinder.group import cluster, group_unnamed
from facefinder.identify import identify, recognise, similar_photos
from facefinder.index import index_photos, progress, scan_folders
from facefinder.media import Media, thumbnail
from facefinder.model import Model, explain
from facefinder.nearby import Doors, Nearby
from facefinder.pack import pack
from facefinder.pages import Search, find_with, month_of
from facefinder.processing import Processor
from facefinder.saver import (
    STEP,
    WATCHING,
    Chooser,
    Saver,
    Slide,
    event_name,
    is_screenshot,
    is_sharp,
    load_photos,
    short_place,
)
from facefinder.saver import Photo as SaverPhoto
from facefinder.saver_web import Network, network_app
from facefinder.search import TextSearch, split_people
from facefinder.settings import question
from facefinder.suggest import next_pair, suggest
from facefinder.television import Television, TelevisionError, find_serial, find_televisions
from facefinder.upgrade import upgrade


def test_index_is_incremental_and_skips_broken_files(con, index):
    assert index() == 3
    rows = con.execute(
        "SELECT path, year FROM album WHERE hash IS NOT NULL ORDER BY path"
    ).fetchall()
    assert rows == [("2012/a.png", 2012), ("2012/b.png", 2012)]
    assert progress(con) == {db.PENDING: 0, db.DONE: 2, db.UNREADABLE: 1}
    assert index() == 0


def test_moved_and_renamed_photos_keep_everything_known(con, photos, index):
    index()
    ana = db.person_id(con, "Ana", create=True)
    con.execute("UPDATE faces SET person_id = ?, source = 'manual'", (ana,))
    before = con.execute("SELECT id, photo_id FROM faces ORDER BY id").fetchall()

    (photos / "otra").mkdir()
    (photos / "2012" / "a.png").rename(photos / "otra" / "a.png")
    scan_folders(con)
    assert progress(con)[db.PENDING] == 0  # same name, size and date: it was only moved

    (photos / "2012" / "b.png").rename(photos / "otra" / "nuevo nombre.png")
    scan_folders(con)
    assert progress(con)[db.PENDING] == 1  # its content will tell
    assert index() == 1
    assert con.execute("SELECT id, photo_id FROM faces ORDER BY id").fetchall() == before
    assert {p.path for p in db.find_photos(con, [ana])} == {"otra/a.png", "otra/nuevo nombre.png"}


def test_copies_are_processed_once(con, photos, index):
    (photos / "2012" / "copia.png").write_bytes((photos / "2012" / "a.png").read_bytes())
    index()
    assert con.execute("SELECT COUNT(*) FROM faces").fetchone()[0] == 2
    photo = con.execute("SELECT photo_id FROM files WHERE path = '2012/a.png'").fetchone()[0]
    assert {f.name for f in db.files_of(con, photo)} == {"a.png", "copia.png"}
    # The copy takes over when the first file goes
    (photos / "2012" / "a.png").unlink()
    scan_folders(con)
    assert [f.name for f in db.files_of(con, photo)] == ["copia.png"]
    # Editing one of two copies makes it a different photo
    (photos / "2012" / "a.png").write_bytes((photos / "2012" / "copia.png").read_bytes())
    index()
    (photos / "2012" / "a.png").write_bytes(PNG(200))
    index()
    assert con.execute("SELECT COUNT(*) FROM album WHERE hash IS NOT NULL").fetchone()[0] == 3
    assert [f.name for f in db.files_of(con, photo)] == ["copia.png"]


def test_scan_survives_missing_drives_and_failing_folders(con, photos, index, monkeypatch):
    index()
    real = os.scandir

    def failing(folder):
        if str(folder).endswith("2012"):
            raise OSError("bad sector")
        return real(folder)

    (photos / "2013").mkdir()
    (photos / "2013" / "c.png").write_bytes(PNG(200))
    monkeypatch.setattr("facefinder.index.os.scandir", failing)
    scan_folders(con)
    assert progress(con) == {db.PENDING: 1, db.DONE: 2, db.UNREADABLE: 1}
    monkeypatch.undo()

    away = photos.rename(photos.with_name("otro sitio"))
    scan_folders(con)
    assert progress(con)[db.DONE] == 2
    folder = list_folders(con)[0]
    assert not folder.found
    move_folder(con, folder.id, away)
    assert index() == 1


def test_folders_can_be_added_removed_and_found_again(con, photos, index, tmp_path, monkeypatch):
    index()
    with pytest.raises(ValueError):
        add_folder(con, photos / "2012")
    with pytest.raises(ValueError):
        add_folder(con, tmp_path / "no existe")
    phone = tmp_path / "movil"
    phone.mkdir()
    (phone / "IMG-20220730-WA0005.png").write_bytes(PNG(200))
    (phone / "copia de a.png").write_bytes((photos / "2012" / "a.png").read_bytes())
    add_folder(con, phone)
    index()
    assert con.execute("SELECT year, taken FROM album WHERE path LIKE 'IMG%'").fetchall() == [
        (2022, "2022-07-30")
    ]
    assert con.execute("SELECT COUNT(*) FROM album WHERE hash IS NOT NULL").fetchone()[0] == 3

    remove_folder(con, list_folders(con)[0].id)
    assert {r[0] for r in con.execute("SELECT path FROM album WHERE hash IS NOT NULL")} == {
        "IMG-20220730-WA0005.png", "copia de a.png"}  # fmt: skip
    add_folder(con, photos)
    assert index() == 0

    # The drive has another letter: the photos are still next to the program
    con.execute("UPDATE folders SET path = 'E:\\fotos por años' WHERE path = ?", (str(photos),))
    monkeypatch.setattr("facefinder.folders.ROOT", tmp_path / "Facefinder")
    find_moved(con)
    assert str(photos) in {str(f.path) for f in list_folders(con)}


@pytest.mark.parametrize(
    ("source", "embedding", "kept"),
    [("reference", None, False), ("reference", b"", True), ("manual", None, True)],
)
def test_names_of_the_old_program_are_dropped_when_processing(
    con, photos, index, source, embedding, kept
):
    scan_folders(con)
    ana = db.person_id(con, "Ana", create=True)
    photo = con.execute("SELECT id FROM album WHERE path = '2012/a.png'").fetchone()[0]
    con.execute(
        "INSERT INTO faces(id, photo_id, x, y, w, h, embedding, person_id, source)"
        " VALUES (7, ?, 12, 8, 44, 44, ?, ?, ?)", (photo, embedding, ana, source),
    )  # fmt: skip
    index()
    rows = con.execute("SELECT id, person_id FROM faces WHERE photo_id = ?", (photo,)).fetchall()
    assert rows == [(7, ana if kept else None)]


def test_media_is_saved_while_indexing_and_made_on_demand(con, index):
    index()
    media = index.media
    photo, face = con.execute("SELECT photo_id, id FROM faces").fetchone()
    assert media.path("thumb", photo).exists() and media.path("face", face).exists()
    media.path("face", face).unlink()
    assert media.get("face", face).exists()
    assert media.get("preview", photo).exists()
    broken = con.execute("SELECT id FROM album WHERE path LIKE '%broken%'").fetchone()[0]
    assert media.get("thumb", broken) is None
    assert media.get("thumb", 999) is None


def test_identify_names_similar_faces_only(con):
    ana, ben = (db.person_id(con, n, create=True) for n in ("Ana", "Ben"))
    for i in range(5):
        add_face(con, f"ana{i}.jpg", unit(1, 0.5, i), ana, "reference")
        add_face(con, f"ben{i}.jpg", unit(2, 0.5, 10 + i), ben, "reference")
    new = add_face(con, "new.jpg", unit(1, 0.5, 20))
    stranger = add_face(con, "stranger.jpg", unit(3))
    identify(con)
    assert person_of(con, new) == ana
    assert person_of(con, stranger) is None


def test_identify_names_a_person_once_per_photo_and_respects_manual(con):
    ana, ben = (db.person_id(con, n, create=True) for n in ("Ana", "Ben"))
    for i in range(5):
        add_face(con, f"ana{i}.jpg", unit(1, 0.5, i), ana, "reference")
        add_face(con, f"ben{i}.jpg", unit(2, 0.5, 10 + i), ben, "reference")
    near = add_face(con, "group.jpg", unit(1, 0.3, 20))
    far = add_face(con, "group.jpg", unit(1, 0.7, 21))
    manual = add_face(con, "fixed.jpg", unit(1, 0.3, 22), ben, "manual")
    identify(con)
    assert (person_of(con, near), person_of(con, far)) == (ana, None)
    assert person_of(con, manual) == ben


def test_find_photos(con):
    ana, ben = (db.person_id(con, n, create=True) for n in ("Ana", "Ben"))
    add_face(con, "both.jpg", unit(1), ana, "auto", 2010)
    add_face(con, "both.jpg", unit(2), ben, "auto", 2010)
    add_face(con, "ana.jpg", unit(1), ana, "auto", 2015)

    def found(*args, **kwargs):
        return [photo.path for photo in db.find_photos(con, *args, **kwargs)]

    assert found([ana, ben]) == ["both.jpg"]
    assert found([ana, ben], match_any=True) == ["ana.jpg", "both.jpg"]
    assert found([ana], year_from=2012) == ["ana.jpg"]


def test_similar_photos(con):
    add_face(con, "a.jpg", unit(1))
    add_face(con, "b.jpg", unit(2))
    assert similar_photos(con, unit(1), limit=1)[0][0].path == "a.jpg"


def test_unknown_faces_are_grouped_by_person(con):
    first = [add_face(con, f"a{i}.jpg", unit(1, 0.5, i)) for i in range(5)]
    second = [add_face(con, f"b{i}.jpg", unit(2, 0.5, 10 + i)) for i in range(5)]
    loner = add_face(con, "c.jpg", unit(3))
    con.execute("UPDATE faces SET w = 80")
    assert group_unnamed(con) == 2
    assert len({person_of(con, f) for f in first}) == len({person_of(con, f) for f in second}) == 1
    assert person_of(con, first[0]) != person_of(con, second[0])
    assert person_of(con, loner) is None
    assert cluster(np.zeros((0, 512), np.float32)) == []


def state(con):
    return [con.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall()
            for t in ("people", "faces", "rejections", "different")]  # fmt: skip


def test_removed_face_never_returns_to_the_same_person(con, family):
    ana, _ = family
    face = con.execute("SELECT MIN(id) FROM faces WHERE person_id = ?", (ana,)).fetchone()[0]
    people.remove(con, ana, [face])
    identify(con)
    assert person_of(con, face) is None


def test_moved_and_separated_faces_stay_where_the_user_put_them(con, family):
    ana, ben = family
    ids = [r[0] for r in con.execute("SELECT id FROM faces WHERE person_id = ?", (ana,))]
    people.move(con, ids[:1], "ben")
    group = people.separate(con, ids[1:3]).person
    assert people.move(con, ids[3:4], "Carla").person not in (ana, ben, group)
    identify(con)
    assert [person_of(con, i) for i in ids[:3]] == [ben, group, group]
    # Moving a face back forgets the rejection
    people.move(con, ids[:1], "Ana")
    assert person_of(con, ids[0]) == ana
    assert (ids[0], ana) not in con.execute("SELECT * FROM rejections").fetchall()


def test_naming_a_group_like_someone_merges_them(con, family):
    ana, ben = family
    assert people.rename(con, ana, "BEN").person == ben
    assert con.execute("SELECT COUNT(*) FROM faces WHERE person_id = ?", (ben,)).fetchone()[0] == 10
    assert con.execute("SELECT name FROM people").fetchall() == [("Ben",)]


@pytest.mark.parametrize(
    "action", ["move", "new", "separate", "remove", "merge", "rename", "hide", "apart"]
)
def test_undo_restores_everything(con, family, action):
    ana, ben = family
    ids = [r[0] for r in con.execute("SELECT id FROM faces WHERE person_id = ?", (ana,))]
    people.remove(con, ben, [ids[4]])  # an earlier rejection must survive
    people.move(con, [ids[4]], "Ana")
    people.tell_apart(con, ana, people.separate(con, [ids[3]]).person)
    before = state(con)
    change = {
        "move": lambda: people.move(con, ids[:2], "Ben"),
        "new": lambda: people.move(con, ids[:2], "Carla"),
        "separate": lambda: people.separate(con, ids[:2]),
        "remove": lambda: people.remove(con, ana, ids[:2]),
        "merge": lambda: people.merge(con, ana, ben),
        "rename": lambda: people.rename(con, ana, "Anna"),
        "hide": lambda: people.hide(con, ana),
        "apart": lambda: people.tell_apart(con, ana, ben),
    }[action]()
    assert state(con) != before
    people.undo(con, change)
    assert state(con) == before


def test_background_processing(con, photos, tmp_path, monkeypatch):
    con.commit()
    monkeypatch.setattr("facefinder.processing.Engine", lambda models: FakeEngine())
    monkeypatch.setattr("facefinder.processing.Looker", lambda models: FakeLooker())
    add_folder(con, photos)
    path = tmp_path / "faces.db"
    work = Processor(path, tmp_path, Media(path, tmp_path / "cache"))
    work.check_folder()
    work.wait()
    assert work.counts[db.PENDING] == 3 and work.seconds_left is None
    work.start()
    work.wait()
    assert work.error == "" and work.state == "idle"
    assert work.counts == {db.PENDING: 0, db.DONE: 2, db.UNREADABLE: 1}
    assert work.seconds_left == 0


def test_photos_that_arrive_go_before_the_videos(con, photos, tmp_path, monkeypatch) -> None:
    con.commit()
    order = []

    class Noting(FakeEngine):
        def detect(self, image):
            order.append("video" if image.shape[1] == 64 else "photo")
            if order.count("video") == 1 and not (photos / "late.jpg").exists():
                shutil.copy(late, photos / "late.jpg")
            return super().detect(image)

    late = tmp_path / "late.jpg"
    Image.new("RGB", (300, 200), "red").save(late)
    for name in ("one", "two", "three"):
        film(photos / f"{name}.mp4", [0, 100, len(name) * 20])
    monkeypatch.setattr("facefinder.processing.Engine", lambda models: Noting())
    monkeypatch.setattr("facefinder.processing.Looker", lambda models: FakeLooker())
    monkeypatch.setattr("facefinder.processing.LOOK_EVERY", 0)
    add_folder(con, photos)
    path = tmp_path / "faces.db"
    work = Processor(path, tmp_path, Media(path, tmp_path / "cache"))
    work.check_folder()
    work.wait()
    work.start()
    work.wait()
    assert work.error == "" and work.counts[db.PENDING] == 0
    first = order.index("video")
    assert "photo" in order[first:] and order[-1] == "video"


def test_learns_from_the_corrections_without_ending_the_work(con, photos, tmp_path, monkeypatch):
    con.commit()
    rounds = []

    class Correcting(FakeEngine):
        def detect(self, image):
            if image.shape[1] == 64:
                work.recognise()  # the user corrects something while there are videos left
            return super().detect(image)

    for name in ("one", "two", "three"):
        film(photos / f"{name}.mp4", [0, 100, len(name) * 20])
    monkeypatch.setattr("facefinder.processing.Engine", lambda models: Correcting())
    monkeypatch.setattr("facefinder.processing.Looker", lambda models: FakeLooker())
    monkeypatch.setattr("facefinder.processing.LEARN_EVERY", 0)
    monkeypatch.setattr(
        "facefinder.processing.identify", lambda con, going: rounds.append(work.counts[db.PENDING])
    )
    add_folder(con, photos)
    path = tmp_path / "faces.db"
    work = Processor(path, tmp_path, Media(path, tmp_path / "cache"))
    work.check_folder()
    work.wait()
    work.start()
    work.wait()
    assert work.error == "" and work.counts[db.PENDING] == 0
    assert any(left > 0 for left in rounds) and rounds[-1] == 0


def test_the_best_photos_are_chosen_when_not_all_fit() -> None:
    random.seed(4)
    photos = {
        i: SaverPhoto(
            i, frozenset({7, 8, 9} if i % 20 == 0 else {7 + i % 3}),
            2005 + i % 19, f"{2005 + i % 19}-06", "", str(i), quality=26 if i % 2 else 19,
        )
        for i in range(2000)
    }  # fmt: skip
    start = time.time()
    chooser = Chooser(
        photos, {1, 7, 8, 9}, {}, guests={7, 8, 9}, until=start + 7200, seconds=60, since=start
    )
    best = [photos[i] for i in chooser._picked]
    assert 118 <= len(best) <= 120
    assert sum(len(p.who) == 3 for p in best) > 0.4 * len(best)  # and they are one in twenty
    assert len({p.year for p in best}) == 19
    assert min(Counter(g for p in best for g in p.who).values()) > 50


def test_recognises_what_was_left_when_the_computer_was_switched_off(con, family, tmp_path):
    con.execute("INSERT INTO settings VALUES ('unrecognised', 1)")
    face = add_face(con, "new.jpg", unit(1, 0.5, 20))
    con.commit()
    path = tmp_path / "faces.db"
    work = Processor(path, tmp_path, Media(path, tmp_path / "cache"))
    work.check_folder()
    work.wait()
    assert work.error == "" and person_of(con, face) == family[0]
    assert con.execute("SELECT value FROM settings WHERE key = 'unrecognised'").fetchall() == [(0,)]


def test_pausing_in_the_middle_of_a_video_leaves_it_pending(con, photos, index):
    film(photos / "2012" / "fiesta.mp4", [0, 100, 0])
    stop = threading.Event()

    class Pausing(FakeEngine):
        def detect(self, image):
            if image.shape[1] == 64:  # the video
                stop.set()
            return super().detect(image)

    scan_folders(con)
    list(index_photos(con, Pausing(), FakeLooker(), index.media, stop=stop))
    # The photos may or may not be saved by then, but nothing is left half done
    states = dict(con.execute("SELECT path, state FROM files"))
    assert states["2012/fiesta.mp4"] == db.PENDING
    index()
    assert progress(con) == {db.PENDING: 0, db.DONE: 3, db.UNREADABLE: 1}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("2018/1812 LAPONIA (3).JPG", "2018-12"),
        ("2017/1706-Casa rural (15).jpg", "2017-06"),
        ("2012/1303 PALMAS (4).JPG", "2013-03"),
        ("2006/0606 COMUNION/DSC05445.JPG", "2006-06"),
        ("2016/1605/NOA 1999.jpg", "2016-05"),
        ("2015/IMG_1234.jpg", "2015"),
        ("sueltas/1812.jpg", None),
        ("movil/IMG-20220730-WA0005.jpg", "2022-07-30"),
        ("20181231132402_IMG_3368.JPG", "2018-12-31"),
        ("20181231_132402.jpg", "2018-12-31"),
    ],
)
def test_folder_dates(path, expected):
    assert dates.folder_date(path) == expected


def test_dates_as_people_write_them():
    assert dates.parse("20/2/2005") == "2005-02-20"
    assert dates.parse("2-2005") == "2005-02"
    assert dates.parse(" 2006 ") == "2006"
    assert dates.parse("31/02/2005") is dates.parse("hola") is dates.parse("20/02") is None
    assert dates.write("2005-02-20") == "el 20 de febrero de 2005"
    assert dates.best_date("2018-12", "2018-12-26") == "2018-12-26"
    assert dates.best_date("2018-12", "2001-01-01") == "2018-12"


def test_ages_allow_for_partial_dates():
    assert dates.ages("2005-02-20", "2010-02-19") == (4, 4)
    assert dates.ages("2005-02-20", "2010-02-20") == (5, 5)
    assert dates.ages("2005-02-20", "2010-02") == (4, 5)
    assert dates.ages("2006", "2010") == (3, 4)
    assert dates.write_age("2005-02-20", "2004") == ""
    assert dates.write_age("2005-02-20", "2005-12") == "menos de 1 año"


def test_alone_ignores_the_background_and_unprocessed_photos(con):
    ana, ben = (db.person_id(con, n, create=True) for n in ("Ana", "Ben"))
    for path, others in (("alone", []), ("far", [10]), ("near", [90]), ("old", [])):
        add_face(con, path, unit(1), ana, "auto")
        con.execute("UPDATE faces SET w = 100 WHERE id = last_insert_rowid()")
        for width in others:
            add_face(con, path, unit(5))
            con.execute("UPDATE faces SET w = ? WHERE id = last_insert_rowid()", (width,))
    con.execute("UPDATE photos SET hash = NULL WHERE hash = CAST('old' AS BLOB)")
    assert {p.path for p in db.find_photos(con, [ana], alone=True)} == {"alone", "far"}
    assert db.find_photos(con, [ana, ben], alone=True) == []


def picture(seed, change=0):
    noise = np.random.default_rng(seed).integers(0, 255, (16, 17, 3), np.uint8)
    image = cv2.resize(noise, (680, 640), interpolation=cv2.INTER_NEAREST)
    image[:, : change * 40] = 0
    return image


def test_copies_are_stacked_behind_the_largest(con):
    small = cv2.resize(picture(1), None, fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)
    for i, (image, size) in enumerate(
        [(small, 10), (picture(1), 90), (picture(1, 2), 50), (picture(2), 40)], start=1
    ):
        assert add_photo(con, f"{i}.jpg", 2012, size) == i
        con.execute(
            "UPDATE photos SET fingerprint = ? WHERE id = ?", (fingerprint(thumbnail(image)), i)
        )
    stack_photos(con)
    assert [r[0] for r in con.execute("SELECT stack FROM photos ORDER BY id")] == [2, 2, 2, 4]
    assert db.copies(con, 3) == [2, 1, 3]
    assert db.stack_sizes(con) == {2: 3}

    found = [db.Photo(*r) for r in con.execute(
        f"SELECT {db.PHOTO} FROM album ORDER BY id")]  # fmt: skip
    assert [p.id for p in db.group_copies(found)] == [2, 4]
    assert [p.id for p in db.group_copies([p for p in found if p.id != 2])] == [3, 4]

    set_main(con, 1)
    stack_photos(con)  # the user's choice stays
    assert db.copies(con, 3) == [1, 2, 3]


def test_suggests_groups_of_the_same_person(con, family):
    ana, ben = family
    group = people.new_group(con)
    for i in range(5):
        add_face(con, f"more{i}.jpg", unit(1, 1.4, 30 + i), group, "reference")
    assert suggest(con) == 1
    assert next_pair(con, set()) == (group, ana)
    assert next_pair(con, {(group, ana)}) is None
    people.tell_apart(con, group, ana)
    assert next_pair(con, set()) is None and suggest(con) == 0


def test_does_not_suggest_people_seen_together(con, family):
    ana, _ = family
    group = people.new_group(con)
    for i in range(5):
        add_face(con, f"ana{i}.jpg", unit(1, 1.4, 30 + i), group, "reference")
    assert suggest(con) == 0


def test_recognises_the_faces_of_a_new_photo(con, family):
    ana, ben = family
    vectors = np.stack([unit(2, 0.4, 50), unit(9), unit(1, 0.4, 51)])
    assert recognise(con, vectors) == [ben, None, ana]
    assert recognise(con, vectors[:0]) == []


def test_small_groups_survive_recognition(con):
    faces = [add_face(con, f"{i}.jpg", unit(1, 0.7, i)) for i in range(4)]
    con.execute("UPDATE faces SET w = 80")
    assert group_unnamed(con) == 1
    group = person_of(con, faces[0])
    identify(con)
    assert {person_of(con, face) for face in faces} == {group}
    assert group_unnamed(con) == 0


def test_learns_from_certain_faces_to_follow_someone_growing(con):
    ana = db.person_id(con, "Ana", create=True)
    start, end = unit(1), unit(2)

    def at(step):  # someone who changes little by little into somebody else
        vector = start * np.cos(step * 0.3) + end * np.sin(step * 0.3)
        return vector / np.linalg.norm(vector)

    for i in range(5):
        add_face(con, f"first{i}.jpg", at(0) + 0.02 * unit(50 + i), ana, "reference", 2000)
    later = [add_face(con, f"{i}.jpg", at(i), year=2000 + i) for i in range(1, 5)]
    assert at(0) @ at(4) < 0.5
    identify(con)
    assert [person_of(con, face) for face in later] == [ana] * 4


def test_portraits_are_recent_and_clear_unless_the_user_chooses(con):
    ana = db.person_id(con, "Ana", create=True)
    faces = {}
    for name, year, width, quality in (
        ("old", 2005, 300, 30), ("blurred", 2023, 300, 10), ("clear", 2022, 200, 25),
        ("tiny", 2023, 40, 28),
    ):  # fmt: skip
        faces[name] = add_face(con, name, unit(1), ana, "auto", year)
        con.execute(
            "UPDATE faces SET w = ?, quality = ? WHERE id = ?", (width, quality, faces[name])
        )
    con.commit()

    def cover():
        db.choose_covers(con)
        return con.execute("SELECT cover_id FROM people WHERE id = ?", (ana,)).fetchone()[0]

    assert cover() == faces["clear"]
    assert db.portraits(con, ana, 9)[0] == faces["blurred"]
    people.set_cover(con, ana, faces["old"])
    assert cover() == faces["old"]
    people.remove(con, ana, [faces["old"]])
    assert cover() == faces["clear"]


def test_upgrade_keeps_names_and_corrections(tmp_path):
    path = tmp_path / "faces.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, hidden INT, cover_id INT,
                             born TEXT);
        CREATE TABLE photos (id INTEGER PRIMARY KEY, path TEXT, year INT, size INT, mtime INT,
                             indexed INT, taken TEXT, fingerprint BLOB, stack INT);
        CREATE TABLE faces (id INTEGER PRIMARY KEY, photo_id INT, x INT, y INT, w INT, h INT,
                            embedding BLOB, person_id INT, source TEXT, score REAL);
        CREATE TABLE rejections (face_id INT, person_id INT);
        INSERT INTO people VALUES (3, 'Ana', 0, 7, '2005-02-20');
        INSERT INTO photos VALUES (5, '2018/1812 LAPONIA.jpg', 2018, 10, 20, 1, NULL, NULL, NULL);
        INSERT INTO faces VALUES (7, 5, 1, 2, 3, 4, NULL, 3, 'manual', 0.7);
        INSERT INTO rejections VALUES (7, 3);
    """)
    old.close()
    (tmp_path / ".env").write_text("PHOTOS_DIR=E:\\Fotos por Años\n", encoding="utf-8")
    upgrade(path, tmp_path / ".env")
    upgrade(path, tmp_path / ".env")  # nothing left to do
    con = db.connect(path)
    photo = db.find_photos(con, [3])[0]
    assert (photo.id, photo.folder, photo.path) == (
        5,
        "E:\\Fotos por Años",
        "2018/1812 LAPONIA.jpg",
    )
    assert photo.taken == "2018-12"
    assert db.list_people(con)[0].born == "2005-02-20"
    assert con.execute("SELECT * FROM rejections").fetchall() == [(7, 3)]
    assert progress(con)[db.PENDING] == 1
    con.close()
    assert (tmp_path / "faces-v1.db").exists()


def film(path, colours, seconds=2, every=10):
    """Record a video that shows one colour after another."""
    with av.open(str(path), "w") as container:
        container.metadata["creation_time"] = "2018-12-28T10:00:00Z"
        stream = container.add_stream("mpeg4", rate=10)
        codec = stream.codec_context
        codec.width, codec.height, codec.pix_fmt = 64, 48, "yuv420p"
        codec.gop_size = every
        for i in range(len(colours) * seconds * 10):
            image = np.full((48, 64, 3), colours[i // (seconds * 10)], np.uint8)
            container.mux(stream.encode(av.VideoFrame.from_ndarray(image, "bgr24")))
        container.mux(stream.encode())


@pytest.mark.parametrize(("every", "seconds"), [(10, 1), (1000, 4)])
def test_reads_about_a_frame_per_second(tmp_path, every, seconds):
    path = tmp_path / "vídeo ñ.mp4"
    film(path, [0, 100, 200], seconds, every)
    seen = list(video.frames(path))
    assert [round(second) for second, _ in seen] == list(range(3 * seconds))
    colours = [colour for colour in (0, 1, 2) for _ in range(seconds)]
    assert [round(int(image[0, 0, 0]) / 100) for _, image in seen] == colours
    assert round(int(video.frame_at(path, 1.5 * seconds)[0, 0, 0]) / 100) == 1
    info = video.read_info(path)
    assert round(info.duration) == 3 * seconds and info.taken == "2018-12-28"


def test_videos_keep_each_person_once_with_their_moments(con, photos, index):
    film(photos / "2012" / "fiesta.mp4", [0, 100, 0])
    (photos / "2012" / "roto.mov").write_bytes(b"nada")
    index()
    item = con.execute("SELECT id, duration FROM album WHERE path LIKE '%fiesta%'").fetchone()
    assert round(item[1]) == 6
    faces = con.execute("SELECT seconds FROM faces WHERE photo_id = ?", (item[0],)).fetchall()
    assert sorted(len(json.loads(f[0])) for f in faces) == [1, 2]
    assert con.execute(
        "SELECT COUNT(*) FROM looks WHERE photo_id = ?", (item[0],)).fetchone()[0] == 3  # fmt: skip
    assert index.media.path("thumb", item[0]).exists()
    assert progress(con)[db.UNREADABLE] == 2


def test_together_in_a_video_means_at_the_same_moment(con):
    ana, ben, eva = (db.person_id(con, n, create=True) for n in ("Ana", "Ben", "Eva"))
    photo = add_photo(con, "v.mp4")
    con.execute("UPDATE photos SET duration = 60 WHERE id = ?", (photo,))
    for person, seconds in ((ana, [1, 5]), (ben, [6]), (eva, [40])):
        con.execute(
            "INSERT INTO faces(photo_id, person_id, source, seconds) VALUES (?, ?, 'auto', ?)",
            (photo, person, json.dumps(seconds)),
        )
    assert len(db.find_photos(con, [ana, ben])) == 1
    assert db.find_photos(con, [ana, eva]) == []
    assert len(db.find_photos(con, [ana, eva], match_any=True)) == 1


def test_reads_positions():
    assert metadata.valid(0, 0) is None
    assert metadata.read_video({"location": "+41.4710+002.0860/"}) == (None, (41.471, 2.086))
    apple = {"com.apple.quicktime.creationdate": "2022-07-30T12:00:00+0200"}
    assert metadata.read_video(apple) == ("2022-07-30", None)
    image = Image.new("RGB", (8, 8))
    exif = Image.Exif()
    exif[306] = "2019:02:03 10:00:00"
    exif[0x8825] = {1: "N", 2: (42.0, 19.0, 55.0), 3: "W", 4: (3.0, 32.0, 50.0)}
    file = io.BytesIO()
    image.save(file, "JPEG", exif=exif)
    taken, position = metadata.read_photo(file.getvalue())
    assert taken == "2019-02-03" and position == (42.331944, -3.547222)
    assert metadata.read_photo(PNG(3)) == (None, None)


def test_names_places_in_spanish():
    assert places.name_place(41.4710, 2.0860) == "Sant Cugat del Vallès, Barcelona, España"
    assert places.name_place(51.5, -0.12).startswith("Londres")
    assert places.name_place(35, -45) is None
    assert places.find_town("burgos") == pytest.approx((42.341, -3.702), abs=0.01)
    assert places.find_town("no existe tal sitio") is None


@pytest.mark.parametrize(
    ("text", "path", "expected"),
    [
        ("niños", "2013/1304 NI@OS CON IRENE (3).JPG", True),
        ("comunion noa", "2015/1505 COMUNION NOA I BLANCA (66).JPG", True),
        ("comunión de blanca", "2015/1505 COMUNION NOA I BLANCA (66).JPG", True),
        ("navid", "2005/0512  NAVIDAD 055.jpg", True),
        ("mar", "2019/1905-Comunion Martin (6).jpg", False),
        ("girona", "Alp, Gerona, España", True),
        ("paris", "Londres, Inglaterra", False),
    ],
)
def test_words_in_names(text, path, expected):
    assert places.matches(path, places.words_of(text)) is expected


def test_searches_by_place_name_and_look(con, photos, index, tmp_path, monkeypatch):
    for i, colour in enumerate((0, 0, 0, 0, 250)):
        (photos / "2012" / f"x{i}.png").write_bytes(PNG(colour + i))
    index()
    con.execute("UPDATE photos SET place = 'Alp, Gerona, España' WHERE id ="
                " (SELECT photo_id FROM files WHERE path = '2012/x4.png')")  # fmt: skip
    text = TextSearch(tmp_path)
    monkeypatch.setattr(text, "_words", SimpleNamespace(
        describe=lambda _: FakeLooker().describe(np.full((1, 1, 3), 100))))  # fmt: skip
    found = {
        g.reason: [p.path for p in g.photos] for g in text.find(con, "alp", db.all_photos(con))
    }
    assert found == {"Por el lugar": ["2012/x4.png"]}
    found = text.find(con, "algo", db.all_photos(con))
    assert [(g.reason, [p.path for p in g.photos]) for g in found] == [
        ("Por lo que se ve", ["2012/b.png"])
    ]
    found = text.find(con, "x1", db.all_photos(con))
    assert [p.path for p in found[0].photos] == ["2012/x1.png"]


def test_the_model_falls_back_when_the_card_fails(monkeypatch):
    class Session:
        def __init__(self, path, options, providers):
            self.gpu = providers[0] == "DmlExecutionProvider"

        def get_providers(self):
            return ["DmlExecutionProvider" if self.gpu else "CPUExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="x")]

        def run(self, _, inputs):
            if self.gpu and (fails["now"] or inputs["x"].sum() > 5):
                raise UnicodeDecodeError(
                    "utf-8", "80070057 El parámetro".encode("latin-1"), 14, 15, ""
                )
            return [inputs["x"] * (1 if not self.gpu or not wrong["now"] else [[0, 1]])]

    monkeypatch.setattr("facefinder.model.ort.InferenceSession", Session)
    monkeypatch.setattr(
        "facefinder.model.ort.get_available_providers", lambda: ["DmlExecutionProvider"]
    )
    fails, wrong = {"now": False}, {"now": False}
    sample = np.array([1.0, 1.0])
    model = Model(Path("m"), {}, sample)
    assert model.uses_gpu and model.run(sample).tolist() == [1, 1]
    assert model.run(sample * 9).tolist() == [9, 9]  # it fails in the middle of the work
    assert not model.uses_gpu and "parámetro" in model.problem
    fails["now"] = True
    assert not Model(Path("m"), {}, sample).uses_gpu
    fails["now"], wrong["now"] = False, True
    assert "incorrectos" in Model(Path("m"), {}, sample).problem
    assert explain(ValueError("hola")) == "hola"


def test_adds_the_new_columns_to_version_2(tmp_path):
    path = tmp_path / "faces.db"
    con = db.connect(path)
    con.execute("DROP VIEW house")
    con.execute("DROP VIEW album")
    con.execute("DROP TABLE looks")
    con.execute("DROP INDEX faces_light")
    for table, columns in db.NEW_COLUMNS.items():
        for column in columns:
            con.execute(f"ALTER TABLE {table} DROP COLUMN {column.split()[0]}")
    con.execute("CREATE VIEW album AS SELECT * FROM photos")
    con.execute("PRAGMA user_version = 2")
    con.close()
    con = db.connect(path)
    assert db.all_photos(con) == []
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    con.close()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("blanca tarta", ([1], "tarta")),
        ("Noa y Blanca en la playa", ([1, 2], "playa")),
        ("abuela rosa", ([3], "")),
        ("tarta con Julián", ([4], "tarta")),
        ("agua blanca", ([1], "agua")),
        ("un perro en la nieve", ([], "un perro en la nieve")),
        ("JULIAN y noa", ([2, 4], "")),
        ("victor", ([5], "")),  # the first of those called like that
        ("Víctor y blanca", ([1, 5], "")),
        ("flor rosa", ([], "flor rosa")),
    ],
)
def test_takes_the_people_out_of_a_search(text, expected):
    names = {1: "Blanca", 2: "Noa", 3: "Abuela Rosa", 4: "Julián"}
    names |= {5: "Víctor Nardo", 6: "Victor Marlo", 7: "Rosa Tilde"}
    people_found, rest = split_people(text, names)
    assert (sorted(people_found), rest) == expected


def test_opening_the_second_version_keeps_everything(tmp_path):
    path = tmp_path / "faces.db"
    con = db.connect(path)
    face = add_face(con, "a.jpg", unit(1), db.person_id(con, "Ana", create=True), "manual")
    con.execute("DROP VIEW house")
    con.execute("DROP VIEW album")
    con.execute("DROP TABLE looks")
    con.execute("DROP INDEX faces_light")
    for table, columns in db.NEW_COLUMNS.items():
        for column in columns:
            con.execute(f"ALTER TABLE {table} DROP COLUMN {column.split()[0]}")
    con.execute("CREATE VIEW album AS SELECT * FROM photos")
    con.execute("PRAGMA user_version = 2")
    con.commit()
    con.close()

    upgrade(path, tmp_path / ".env")  # only for the first version
    assert not (tmp_path / "faces-v1.db").exists()
    con = db.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert person_of(con, face) == 1 and db.list_people(con)[0].name == "Ana"
    con.close()


def test_jumps_over_the_damaged_part_of_a_disk(con, photos, index, monkeypatch):
    (photos / "2013").mkdir()
    for n in range(60):
        (photos / "2013" / f"{n:02}.png").write_bytes(PNG(n + 1))
    order, damaged = [], {f"{n:02}.png" for n in range(8, 14)}
    monkeypatch.setattr("facefinder.index.SLOW", 0.05)
    real = Path.open

    def read(path, *args, **kwargs):
        if args == ("rb",) and path.name[:2].isdigit():
            order.append(path.name)
            if path.name in damaged:
                time.sleep(0.06)
                raise OSError(5, "Input/output error")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", read)
    index()
    assert order.index("59.png") < order.index("13.png")  # the rest does not wait
    assert len(set(order)) == 60 == len(order)  # and everything is tried once
    assert progress(con)[db.UNREADABLE] == 1 + len(damaged)
    assert progress(con)[db.PENDING] == 0


def test_goes_on_when_the_disk_does_not_even_tell_whether_a_photo_exists(
    con, photos, index, monkeypatch, tmp_path
):
    (photos / "2013").mkdir()
    for n in range(6):
        (photos / "2013" / f"{n:02}.png").write_bytes(PNG(n + 1))
    real, opens = Path.exists, Path.open

    def fail(what):
        def wrapped(path, *args, **kwargs):
            if path.name == "03.png":
                raise OSError(5, "Data error (cyclic redundancy check)")
            return what(path, *args, **kwargs)

        return wrapped

    monkeypatch.setattr(Path, "exists", fail(real))
    monkeypatch.setattr(Path, "open", fail(opens))
    index()
    assert progress(con)[db.PENDING] == 0
    bad = con.execute("SELECT path FROM files WHERE state = ?", (db.UNREADABLE,)).fetchall()
    assert ("2013/03.png",) in bad
    photo = con.execute("SELECT photo_id FROM files WHERE path = '2013/03.png'").fetchone()[0]
    media = Media(tmp_path / "faces.db", tmp_path / "cache")
    assert media.original(photo) is None and media.get("preview", photo) is None


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("2014/1405 MARRAKECH (7).jpg", "Marrakech"),
        ("2014/1404 DELTA DEL EBRO (149).JPG", "Delta del Ebro"),
        ("2022/2207 CRUCERO G/IMG_1234.jpg", "Crucero G"),
        ("2009/0909 NI@OS (23).JPG", ""),
        ("Favoritas/IMG-20220528-WA0006.jpg", ""),
    ],
)
def test_names_an_event_after_its_folder(path, name):
    assert event_name(path) == name


def saver_photos(groups):
    photos = [who for who, many in groups for _ in range(many)]
    return {
        i: SaverPhoto(i, frozenset(who), 2000 + i % 20, "", "", f"event {i % 40}")
        for i, who in enumerate(photos)
    }


def test_the_screensaver_is_fair_and_does_not_repeat():
    random.seed(1)
    photos = saver_photos([({1, 2}, 100), ({1}, 900), ({2}, 300), ({3}, 60), ({1, 3}, 60)])
    chooser = Chooser(photos, {1, 2, 3}, {})
    shown = [p for _ in range(150) for p in chooser.choose(calm=False).photos]
    assert len({p.id for p in shown}) == 150
    times = [sum(person in p.who for p in shown) for person in (1, 2, 3)]
    assert max(times) < 1.5 * min(times)


@pytest.mark.parametrize("known", [0, 1])
@pytest.mark.parametrize("calm", [True, False])
def test_few_photos_with_nobody_known_repeat_instead_of_stopping(known, calm):
    random.seed(1)
    photos = {i: replace(p, nobody=True) for i, p in saver_photos([((), 12)]).items()}
    for i in range(known):
        photos[i] = replace(photos[i], who=frozenset({1}), nobody=False)
    chooser = Chooser(photos, {1}, dict.fromkeys(photos, time.time() - 60), everyone=True)
    came = Counter(chooser.choose(calm=calm).photos[0].id for _ in range(48))
    assert came.keys() == photos.keys() and max(came.values()) <= 8


def test_then_and_now_shows_the_same_people_years_apart():
    chooser = Chooser(saver_photos([({1, 2}, 40)]), {1, 2}, {})
    pairs = [s.photos for s in (chooser.choose(pair=True) for _ in range(20)) if len(s.photos) == 2]
    assert pairs and all(b.year - a.year >= 6 and a.who == b.who for a, b in pairs)


def test_then_and_now_needs_somebody_known():
    chooser = Chooser(saver_photos([((), 40)]), {1}, {}, everyone=True)
    assert chooser.choose(pair=True)


def test_guests_leave_after_their_hours(saver, monkeypatch):
    usual = saver.people()
    saver.show_people(usual[:1])
    assert saver.people() == usual[:1] and saver.state()["visitors"]
    now = time.time()
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now + 8 * 3600 + 1)
    assert saver.people() == usual and not saver.state()["visitors"]


def test_an_unwanted_photo_never_comes_back_unless_it_is_allowed(con, saver):
    photo = saver.watch()["slide"]["photos"][0]["id"]
    saver.reject(photo)
    assert photo not in load_photos(con, saver.people())
    assert photo not in [p["id"] for s in saver.state()["next"] for p in s["photos"]]
    saver.reject(photo, unwanted=False)
    assert photo in load_photos(con, saver.people())


def test_other_devices_need_the_key_and_only_reach_the_screensaver(saver):
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    assert client.get("/secret/tv/state").json()["slide"]
    assert client.post("/secret/saver/next", json={}).status_code == 200
    assert client.post("/secret/saver/change", json={"value": {"key": "x"}}).status_code == 400
    for address in ("/", "/other/saver/state", "/secret/personas"):
        assert client.get(address).status_code in (404, 422)
    assert client.post("/secret/saver/on", json={"value": False}).status_code == 404


def test_who_leaves_the_house_loses_the_addresses_and_the_television_does_not(saver) -> None:
    saver.settings.key = "secret"
    app = network_app(saver, saver._media, TextSearch(Path()))
    other, screen = TestClient(app, client=("192.168.1.9", 1)), saver.settings.screen_key
    television = TestClient(app, client=("192.168.1.35", 1))
    with saver._con:
        saver._con.execute("INSERT INTO settings VALUES ('tv_ip', '192.168.1.35')")
    assert other.get("/secret/tv").status_code == 200
    saver.change_keys()
    for address in ("/secret/tv", "/secret/saver/state", f"/pantalla/{screen}/"):
        assert other.get(address).status_code == 404
    assert television.get("/secret/tv").status_code == 200
    now = f"{saver.settings.gate_key}/tv"
    assert other.get(f"/{now}").status_code == 200
    assert other.get(f"/{now.removesuffix('tv')}static/tv.html").status_code == 200


def test_phones_write_the_pin_once(saver, monkeypatch) -> None:
    monkeypatch.setattr("facefinder.saver_web.time.sleep", lambda seconds: None)
    saver.settings.key = "secret"
    app = network_app(saver, saver._media, TextSearch(Path()))
    place = f"/ajustes/{saver.settings.phone_key}"
    phone = TestClient(app)
    assert phone.get(f"{place}/saver/state").status_code == 200  # there is no number yet
    with pytest.raises(ValueError):
        saver.set_pin("12")
    saver.set_pin("4821")
    assert saver.state()["pin"] is True
    assert "saver.js" not in phone.get(f"{place}/").text
    for address in ("saver/state", "saver/qr.svg", "media/thumb/1"):
        assert phone.get(f"{place}/{address}").status_code == 403
    assert phone.post(f"{place}/pin", json={"value": "0000"}).status_code == 403
    assert phone.post(f"{place}/pin", json={"value": "4821"}).status_code == 200
    assert "saver.js" in phone.get(f"{place}/").text
    assert phone.get(f"{place}/saver/state").status_code == 200
    assert TestClient(app).get(f"{place}/saver/state").status_code == 403  # another phone
    assert phone.get("/secret/saver/state").status_code == 200  # the television
    saver.set_pin("9999")
    assert phone.get(f"{place}/saver/state").status_code == 403


def test_only_shows_the_chosen_years(con, saver):
    con.execute("UPDATE photos SET year = 2000 + id % 3")
    con.commit()
    saver.change(years=[2001])
    end = time.monotonic() + 10
    while {p.year for p in saver._chooser.photos.values()} != {2001} and time.monotonic() < end:
        time.sleep(0.02)
    assert {photo.year for photo in saver._chooser.photos.values()} == {2001}
    saver.change(years=[1990])
    while not saver.state()["nothing"] and time.monotonic() < end:
        time.sleep(0.05)
    assert saver.state()["nothing"] and saver.state()["all_years"] == [2002, 2001, 2000]


def test_waits_for_the_user_to_accept_on_the_television(monkeypatch):
    monkeypatch.setattr("facefinder.television.answers", lambda *where: True)
    said = iter(["failed to authenticate to 1.2.3.4:5555", "unauthorized", "connected", "device"])
    monkeypatch.setattr(Television, "_run", lambda *args, **kwargs: next(said))
    monkeypatch.setattr("facefinder.television.time.sleep", lambda seconds: None)
    Television("adb", "1.2.3.4").connect()
    said = iter(["cannot connect to 1.2.3.4:5555"])
    with pytest.raises(TelevisionError, match="No encuentro la tele"):
        Television("adb", "1.2.3.4").connect()
    with pytest.raises(TelevisionError):
        Television("adb", "1.2.3.4; reboot")


def test_a_video_shows_the_piece_with_most_faces() -> None:
    from facefinder.saver import CLIP, Photo

    long = Photo(1, frozenset({1}), 2020, "", "", "", 200, (5, 90, 95, 100))
    assert long.clip == (89, CLIP)
    short = Photo(2, frozenset({1}), 2020, "", "", "", 8, (6,))
    assert short.clip == (0, 8)


def test_videos_come_from_time_to_time() -> None:
    from facefinder.saver import Chooser, Photo

    photos = {i: Photo(i, frozenset({1}), 2020, "", "", str(i)) for i in range(50)}
    photos[99] = Photo(99, frozenset({1}), 2020, "", "", "v", 30, (3,))
    chooser = Chooser(photos, [1], {})
    slides = [chooser.choose(video=i % 7 == 6) for i in range(14)]
    # Only one, as there is only one and photos are left
    assert [i for i, s in enumerate(slides) if s.photos[0].duration] == [6]


def test_goes_little_by_little_through_the_years() -> None:
    random.seed(2)
    photos = {
        i: SaverPhoto(
            i, frozenset({i % 3}), 2000 + i // 60, f"{2000 + i // 60}-{i // 5 % 12 + 1:02}", "",
            f"event {i // 5}",
        )
        for i in range(1200)
    }  # fmt: skip
    chooser = Chooser(photos, {0, 1, 2}, {})
    shown = [chooser.choose().photos[0] for _ in range(300)]
    assert max(abs(b.day - a.day) for a, b in zip(shown, shown[1:], strict=False)) <= 240
    assert len({p.year for p in shown}) >= 8  # and it does not stay in the same place
    assert len({p.id for p in shown}) >= 270  # it may go back to the same place
    times = [sum(person in p.who for p in shown) for person in (0, 1, 2)]
    assert max(times) < 1.5 * min(times)


def test_a_birthday_has_one_photo_for_each_year_and_ends() -> None:
    photos = {i: SaverPhoto(i, frozenset({1}), 2010 + i % 4, "", "", str(i)) for i in range(40)}
    born = {1: "2000" + date.today().isoformat()[4:]}
    chooser = Chooser(photos, {1}, {}, born, congratulated=[(1, 2010)])
    slides = [chooser.choose(birthday=True) for _ in range(10)]
    assert [s.photos[0].year for s in slides if s.birthday] == [2011, 2012, 2013]


@pytest.mark.parametrize(
    ("place", "short"),
    [
        ("Sant Cugat del Vallès, Barcelona, España", "Sant Cugat del Vallès"),
        ("Cork, Munster, Irlanda", "Cork, Irlanda"),
        ("Mónaco", "Mónaco"),
        (None, ""),
    ],
)
def test_writes_places_shortly(place, short) -> None:
    assert short_place(place) == short


def test_reads_and_changes_the_times_of_the_television(monkeypatch) -> None:
    said = []
    answers = {
        "screen_off_timeout": "900000",
        "sleep_timeout": "null",
        "components": "es.facefinder.tv/x",
    }

    def shell(self, command):
        said.append(command)
        return next((v for k, v in answers.items() if k in command), "")

    monkeypatch.setattr(Television, "_shell", shell)
    tv = Television("adb", "1.2.3.4")
    assert tv.look() == {"ours": True, "start": 15, "off": None}
    tv.set_times(start=5, off=0)
    assert said[-2:] == [
        "settings put system screen_off_timeout 300000", "settings put secure sleep_timeout -1"
    ]  # fmt: skip


def test_a_computer_without_photos_of_the_house_shows_those_that_it_has(con, saver) -> None:
    from conftest import wait_for_photos

    lost = db.person_id(con, "Clara", create=True)  # known from another computer
    con.commit()
    saver.set_usual([lost])
    wait_for_photos(saver)
    assert len(saver._chooser.photos) == 12
    ana = db.person_id(con, "Ana")
    saver.set_usual([ana])
    wait_for_photos(saver)
    assert len(saver._chooser.photos) == 6
    saver.set_usual([lost])
    assert not saver.usual_photos(now=True)  # but nothing else goes to the disk of the house


def test_the_usual_people_can_change_while_there_are_guests(saver) -> None:
    ana, ben = saver.people()
    saver.show_people([ana])
    saver.set_usual([ben])
    assert saver.people() == [ana]
    saver.show_people([])
    assert saver.people() == [ben]
    saver.set_usual([])  # nobody in particular: everyone
    assert set(saver.people()) == {ana, ben} and saver.state()["chosen"] == []


def test_with_nobody_chosen_everyone_is_seen() -> None:
    random.seed(2)
    photos = {
        i: SaverPhoto(
            i, frozenset({1, 2, 3, 4} if i % 5 else {5 + i // 5 % 4}),
            2010 + i % 10, f"{2010 + i % 10}-{i % 12 + 1:02}", "", str(i // 3),
        )
        for i in range(3000)
    }  # fmt: skip
    chooser = Chooser(photos, range(1, 9), {}, everyone=True)
    shown = [chooser.choose().photos[0] for _ in range(300)]
    seen = Counter(person for photo in shown for person in photo.who)
    assert min(seen[person] for person in (5, 6, 7, 8)) >= 8


def test_starts_the_screensaver_or_the_app_if_it_cannot(monkeypatch) -> None:
    said = []

    def shell(self, command):
        said.append(command)
        return "Error type 3" if "Somnambulator" in command else ""

    monkeypatch.setattr(Television, "_shell", shell)
    Television("adb", "1.2.3.4").start()
    assert "MainActivity" in said[-1]


def test_photos_of_the_same_moment_do_not_come_together() -> None:
    random.seed(4)
    rng = np.random.default_rng(1)
    scenes = [rng.normal(size=768) for _ in range(40)]
    photos, looks = {}, {}
    for i in range(160):  # four of each moment, all in the same few events
        photos[i] = SaverPhoto(i, frozenset({1}), 2020, "2020-05", "", f"event {i // 40}")
        vector = scenes[i // 4] + 0.1 * rng.normal(size=768)
        looks[i] = (vector / np.linalg.norm(vector)).astype(np.float16)
    chooser = Chooser(photos, {1}, {}, looks=looks)
    shown = [chooser.choose().photos[0].id // 4 for _ in range(40)]
    assert len(set(shown)) == 40


def test_guests_repeat_before_the_family_comes_alone() -> None:
    random.seed(5)
    photos = {
        i: SaverPhoto(i, frozenset({1} if i % 20 else {9}), 2010 + i % 10, "", "", str(i))
        for i in range(2000)
    }
    chooser = Chooser(photos, {1, 9}, {}, guests={9})
    shown = [chooser.choose().photos[0] for _ in range(300)]
    assert all(9 in photo.who for photo in shown)
    assert len({photo.id for photo in shown[:100]}) > 97  # all of theirs, before any again


def test_one_of_each_event_while_they_are_not_processed() -> None:
    photos = {
        i: SaverPhoto(i, frozenset({1}), 2020, "2020-05", "", f"event {i // 20}")
        for i in range(200)
    }
    chooser = Chooser(photos, {1}, {}, looks={})
    shown = [chooser.choose().photos[0].event for _ in range(10)]
    assert len(set(shown)) == 10


def test_leaves_out_the_hidden_folders(con, saver) -> None:
    everyone = load_photos(con, saver.people())
    folder = saver.state()["folders"][0]["id"]
    assert everyone and not load_photos(con, saver.people(), hidden=[folder])
    # A photo that is also in another folder stays
    photo = min(everyone)
    con.execute("INSERT INTO folders(id, path) VALUES (50, '/other')")
    con.execute(
        "INSERT INTO files(folder_id, path, photo_id, state) VALUES (50, 'copy.jpg', ?, 1)",
        (photo,),
    )
    con.commit()
    assert list(load_photos(con, saver.people(), hidden=[folder])) == [photo]


@pytest.mark.parametrize(
    "path",
    [
        "2020/Screenshot_20200314-101500_WhatsApp.jpg",
        "2020/Screen Shot 2020-03-14 at 10.15.00.png",
        "Simulator Screenshot - iPhone 15.png",
        "2020/Captura de pantalla (12).png",
        "2020/Captura de Pantalla 2020-03-14 a las 10.15.00.png",
        "2020/Captura3.PNG",
        "2020/IMG_1234.PNG",
        "Pictures/Screenshots/20200314.jpg",
        "Capturas de pantalla/a.jpg",
        "Captures de pantalla/a.jpg",
        "C:\\Users\\me\\Screenshots/a.jpg",
    ],
)
def test_knows_the_names_of_the_screenshots(path) -> None:
    assert is_screenshot(path)


@pytest.mark.parametrize(
    "path",
    [
        "2020/IMG_1234.JPG",
        "2020/IMG_20200314_101500.png",
        "2020/Captura del pulpo.jpg",
        "2020/Captura.jpg",
        "2020/Recapturada.png",
        "Capturas/a.jpg",
        "2020/Pantalla de cine.jpg",
        "2020/Fotos y capturas de pantalla/a.jpg",
        "2020/Screen.png",
    ],
)
def test_other_photos_are_not_screenshots(path) -> None:
    assert not is_screenshot(path)


def test_screenshots_only_come_when_someone_asks(con, saver) -> None:
    people = saver.people()
    renamed, shot, version, missing = sorted(load_photos(con, people))[:4]
    copy = "INSERT INTO files(folder_id, path, photo_id, state) VALUES (9, ?, ?, ?)"
    con.execute(copy, ("Screenshot_1.jpg", renamed, db.DONE))
    con.execute("UPDATE files SET path = 'Screenshot_2.jpg' WHERE photo_id = ?", (shot,))
    con.execute("UPDATE photos SET stack = ? WHERE id IN (?, ?)", (shot, shot, version))
    con.execute(copy, ("Screenshot_3.jpg", missing, db.MISSING))  # the user gave it another name
    con.commit()
    left = load_photos(con, people)
    assert renamed not in left and shot not in left
    assert version in left and missing in left  # the photo that was on the screen stays
    assert shot in [photo.id for photo in db.all_photos(con)]
    saver.ask(shot)
    assert saver.asked() == [shot]
    saver.play([renamed])
    assert saver._queue[0].photos[0].id == renamed


def test_changes_at_once_when_the_people_change(saver) -> None:
    saver.watch()
    ana = saver.people()[0]
    saver.show_people([ana])
    end = time.monotonic() + 10
    while not saver._chooser or saver._chooser.people != [ana] and time.monotonic() < end:
        time.sleep(0.02)
    while not saver.state()["next"] and time.monotonic() < end:
        time.sleep(0.02)
    time.sleep(0.2)
    now = saver._current
    assert saver.watch() and saver._current is now  # the one on the television ends its time
    saver.next()
    assert saver._current.photos[0].who == {ana}


def test_changing_the_settings_does_not_cut_the_photo_short(saver, monkeypatch) -> None:
    saver.change(seconds=60)
    saver.watch()
    saver.next()
    now, start = saver._current, saver._since
    saver.change(seconds=15, years=[2015])
    monkeypatch.setattr("facefinder.saver.time.time", lambda: start + 50)
    saver.watch()
    assert saver._current is now


def test_guests_are_expected_at_a_time(saver, monkeypatch) -> None:
    usual, now = saver.people(), time.time()
    saver.change(seconds=60)
    ana = usual[:1]
    saver.expect_guests(ana, now + 3600, now + 7200, {"seconds": 15})
    state = saver.state()
    assert state["expected"] and not state["visitors"]
    assert saver.people() == usual and saver.settings.seconds == 60
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now + 3601)
    saver._welcome()
    assert saver.people() == ana and saver.state()["visitors"] and saver.settings.seconds == 15
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now + 7201)
    assert saver.people() == usual


def test_expected_guests_can_be_cancelled_and_need_sense(saver) -> None:
    usual, now = saver.people(), time.time()
    for people_then, since, until in (([], 60, 90), (usual, 90, 60), (usual, -3600, 60)):
        with pytest.raises(ValueError):
            saver.expect_guests(people_then, now + since, now + until)
    with pytest.raises(ValueError):
        saver.expect_guests(usual[:1], now + 60, now + 90, {"pin": "1234"})
    saver.expect_guests(usual[:1], now + 60, now + 90)
    saver.show_people([])
    assert not saver.state()["expected"]


def test_choosing_again_keeps_when_the_guests_leave(saver) -> None:
    ana, ben = saver.people()
    saver.show_people([ana])
    saver.stay_until(time.time() + 3600)
    until = saver.settings.until
    saver.show_people([ben])
    assert saver.settings.until == until and saver.people() == [ben]
    with pytest.raises(ValueError):
        saver.stay_until(time.time() - 1)
    saver.show_people([])
    saver.show_people([ana])
    assert saver.settings.until > until  # new guests, new hours


def test_does_the_corrections_of_a_file_once(con, family, tmp_path) -> None:
    ana, ben = family
    faces = [r[0] for r in con.execute("SELECT id FROM faces WHERE person_id = ?", (ana,))]
    path = tmp_path / "corrections.json"
    group = people.new_group(con)
    face = add_face(con, "other.jpg", unit(3), group, "reference")
    con.commit()
    wanted = {"move": {"Ben": faces[:1]}, "release": faces[1:2], "name": {face: "Eva"}}
    path.write_text(json.dumps(wanted))
    assert people.apply_corrections(con, path)
    assert person_of(con, face) == db.person_id(con, "Eva")
    assert person_of(con, faces[0]) == ben
    assert con.execute("SELECT source FROM faces WHERE id = ?", (faces[1],)).fetchone() == (None,)
    assert not people.apply_corrections(con, path)


def test_guests_take_the_photos_kept_for_them(con, saver, tmp_path, monkeypatch) -> None:
    (tmp_path / "copy.jpg").write_bytes(b"small")
    (tmp_path / "original.jpg").write_bytes(b"large")
    saver._media.original = lambda photo: tmp_path / "original.jpg"

    def is_large(path: Path) -> bool:
        try:
            return path.read_bytes() == b"large"
        except PermissionError:  # Windows, at the very moment when it is being replaced
            return False

    first, second = sorted(load_photos(con, saver.people()))[:2]
    saver.keep([first])
    end = time.monotonic() + 5
    while not is_large(saver.kept()[first]) and time.monotonic() < end:
        time.sleep(0.02)
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    screen = f"/pantalla/{saver.settings.guest_key}"
    place = f"{screen}/fotos"
    found = client.get(f"{place}/find").json()
    assert (found["way"], found["ways"]) == ("guardadas", ["guardadas"])
    assert [p["id"] for group in found["groups"] for p in group["photos"]] == [first]
    assert client.get(f"{place}/media/file/{first}").content == b"large"
    assert client.get(f"{screen}/static/style.css").headers["cache-control"] == "no-cache"
    for address in (
        f"{place}/media/preview/{second}", f"{screen}/saver/state", "/pantalla/other/fotos/find"
    ):  # fmt: skip
        assert client.get(address).status_code in (404, 405, 422)

    saver.keep([first])  # again takes it out
    assert not saver.kept()
    saver.keep([first, second])
    end = time.monotonic() + 10
    while not all(map(is_large, saver.kept().values())):
        assert time.monotonic() < end
        time.sleep(0.02)
    path = saver.kept()[first]
    old = time.time() - 24 * 3600
    os.utime(path, (old, old))
    assert not saver.kept()  # the next day
    assert client.get(f"{place}/find").status_code == 404
    screen = f"/pantalla/{saver.settings.guest_key}"
    assert client.get(f"{screen}/tv/state").status_code == 200
    saver.settings.guest_since = old  # also when nothing was kept
    assert client.get(f"{screen}/tv/state").status_code == 404


def test_the_best_photos_last_until_the_guests_leave(monkeypatch) -> None:
    random.seed(6)
    photos = {
        i: SaverPhoto(
            i, frozenset({8, 9} if i % 10 == 0 else {9} if i % 3 == 0 else {1}),
            2010 + i % 10, f"{2010 + i % 10}-{i % 12 + 1:02}", "", str(i),
        )
        for i in range(3000)
    }  # fmt: skip
    # 360 slides, with 300 photos of the two guests and 900 of one
    start = time.time()
    chooser = Chooser(
        photos, {1, 8, 9}, {}, guests={8, 9}, until=start + 3 * 3600, seconds=30, since=start
    )
    shown = []
    for i in range(360):
        monkeypatch.setattr("facefinder.saver.time.time", lambda now=start + 30 * i: now)
        shown.append(chooser.choose().photos[0])
    together = [sum(p.id % 10 == 0 for p in shown[i : i + 120]) for i in range(0, 360, 120)]
    assert sum(together) > 240 and min(together) > 0  # they are one in ten


def test_goes_up_and_down_through_the_years_with_small_steps() -> None:
    random.seed(5)
    photos = {
        i: SaverPhoto(
            i, frozenset({9}), 2005 + i // 200,
            f"{2005 + i // 200}-{i // 20 % 10 + 1:02}-{i % 20 + 1:02}", "", str(i // 4),
        )
        for i in range(3600)
    }  # fmt: skip
    chooser = Chooser(photos, {9}, {}, seconds=30)
    days = [chooser.choose().photos[0].day for _ in range(500)]
    assert all(abs(b - a) <= STEP + 10 for a, b in pairwise(days))
    for part in (days[:250], days[250:]):  # in each half, most of the 18 years
        assert max(part) - min(part) > 10 * 365
    years = Counter(day // 365 for day in days)
    assert max(years.values()) < 0.2 * len(days)


def test_starting_over_forgets_what_was_shown(con, saver) -> None:
    wait_for_photos(saver)
    saver.watch()
    assert con.execute("SELECT COUNT(*) FROM shown").fetchone()[0]
    saver.start_over()
    assert not con.execute("SELECT COUNT(*) FROM shown").fetchone()[0]
    ana, _ = saver.people()
    con.execute("INSERT INTO shown VALUES (900, ?), (901, ?)", (time.time(), 1))
    con.commit()
    for people_now in ([ana], [], [ana]):  # to change the guests is not to start over
        saver.show_people(people_now)
        left = [r[0] for r in con.execute("SELECT photo_id FROM shown WHERE photo_id >= 900")]
        assert left == [900, 901]


def test_leaves_out_the_photos_with_someone_to_avoid(con, saver) -> None:
    ana, ben = saver.people()
    both = add_photo(con, "both.jpg")
    for person in (ana, ben):
        add_face(con, "both.jpg", unit(1), person, "manual")
    con.commit()
    assert both in load_photos(con, [ana])
    assert both not in load_photos(con, [ana], avoid=[ben])


def test_shows_someone_at_different_ages_the_latest_first(con, saver) -> None:
    ana, _ = saver.people()
    con.execute("UPDATE faces SET person_id = NULL")
    faces = {
        year: add_face(con, f"{year}.jpg", unit(1), ana, "manual", year)
        for year in range(2005, 2021)
    }
    con.execute("UPDATE faces SET w = 200, quality = 1")
    con.execute("UPDATE faces SET w = 20 WHERE id = ?", (faces[2020],))
    con.commit()
    shown = db.ages_of(con, ana)
    assert len(shown) == 4
    assert (shown[0], shown[-1]) == (faces[2019], faces[2005])


def test_counts_who_is_known_in_the_photos_of_the_groups_without_name(con) -> None:
    ana, ben, one, two = (
        db.person_id(con, n, create=True) for n in ("Ana", "Ben", "Grupo 1", "Grupo 2")
    )
    for photo, some in (("a.jpg", (ana, ben, one)), ("b.jpg", (ana, one, two)), ("c.jpg", (two,))):
        add_photo(con, photo)
        for person in some:
            add_face(con, photo, unit(1), person, "manual")
    assert db.in_company(con) == {one: 3, two: 1}


def test_a_zip_is_sent_in_pieces_with_the_first_copy_it_can_read(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("facefinder.pack.PIECE", 100_000)
    (tmp_path / "video.MP4").write_bytes(bytes(range(256)) * 4000)
    (tmp_path / "small.jpg").write_bytes(b"small")
    files = [
        ("one", [None, tmp_path / "lost.jpg", tmp_path / "small.jpg"]),
        ("two", [tmp_path / "video.MP4"]),
        ("none", [tmp_path / "lost.jpg"]),
    ]
    pieces = list(pack(files))
    assert max(map(len, pieces)) < 300_000
    with zipfile.ZipFile(io.BytesIO(b"".join(pieces))) as zipped:
        assert zipped.testzip() is None and zipped.namelist() == ["one.jpg", "two.mp4"]
        assert zipped.read("two.mp4") == (tmp_path / "video.MP4").read_bytes()


def test_a_pause_goes_on_where_it_was(saver) -> None:
    wait_for_photos(saver)
    saver.watch()
    saver._since -= 10
    saver.pause(True)
    saver._since -= 1000  # a long pause
    assert saver.watch()["paused"] and round(saver.watch()["gone"]) == 10
    now = saver.watch()["slide"]
    saver.pause(False)
    assert saver.watch()["slide"] == now and round(saver.watch()["gone"]) == 10


def test_the_queue_goes_first_in_order_and_survives_the_changes(con, saver) -> None:
    wait_for_photos(saver)
    ana, ben = saver.people()
    first, second = (add_photo(con, name) for name in ("one.jpg", "two.jpg"))
    for name in ("one.jpg", "two.jpg"):
        add_face(con, name, unit(1), ben, "manual")
    con.commit()
    now = saver.watch()["slide"]
    saver.show_people([ben])
    saver.ask(first)
    saver.ask(second)
    saver.ask(first)  # it is already there
    assert saver.asked() == [first, second]
    saver.show_people([ana, ben])
    saver.change(seconds=30)
    assert saver.asked() == [first, second] and saver.watch()["slide"] == now
    end = time.monotonic() + 10
    while not {first, second} <= saver._ready and time.monotonic() < end:
        time.sleep(0.02)
    while len(saver.state()["next"]) < 3 and time.monotonic() < end:
        time.sleep(0.02)
    assert [slide["asked"] for slide in saver.state()["next"]][:3] == [True, True, False]
    saver.next()
    assert saver.watch()["slide"]["photos"][0]["id"] == first
    assert saver.asked() == [second]
    saver.unask(second)
    saver.next()
    assert saver.asked() == [] and saver.watch()["slide"]["photos"][0]["id"] != second


def test_downloads_only_a_newer_version_that_arrives_whole(tmp_path, monkeypatch) -> None:
    setup = b"installer"
    release = {
        "tag_name": "v1.10.0",
        "assets": [{
            "name": "Facefinder-Setup-1.10.0.exe", "browser_download_url": "setup",
            "digest": f"sha256:{hashlib.sha256(setup).hexdigest()}", "size": len(setup),
        }],
    }  # fmt: skip
    asked, sent, cut = [], {"setup": setup}, set()

    class Answer(io.BytesIO):
        status = 206

    def open_(what, timeout):
        if what == update.LATEST:
            return Answer(json.dumps(release).encode())
        begin, end = map(int, what.get_header("Range")[6:].split("-"))
        asked.append(begin)
        if begin in cut:
            raise ConnectionResetError
        return Answer(sent["setup"][begin : end + 1])

    monkeypatch.setattr("facefinder.update.urllib.request.Request", _Request)
    monkeypatch.setattr("facefinder.update.urllib.request.urlopen", open_)
    monkeypatch.setattr("facefinder.update.time.sleep", lambda seconds: None)
    monkeypatch.setattr(update, "PIECE", 4)  # three pieces
    assert update.download_newer(tmp_path, "1.10.0") is None
    told = []
    name, path = update.download_newer(tmp_path, "1.9.3", lambda *done: told.append(done))
    assert name == "1.10.0" and path.read_bytes() == setup and told[-1] == ("1.10.0", 1.0)
    assert sorted(asked) == [0, 4, 8] and list(tmp_path.iterdir()) == [path]
    path.unlink()
    asked.clear()
    cut.add(8)
    with pytest.raises(ConnectionError):
        update.download_newer(tmp_path, "1.9.3")
    assert not list(tmp_path.glob("*.exe")) and asked.count(8) == update.TRIES
    asked.clear()
    cut.clear()
    assert update.download_newer(tmp_path, "1.9.3")[1].read_bytes() == setup
    assert asked == [8]  # only what was missing
    path.unlink()
    sent["setup"] = b"other one"
    with pytest.raises(ValueError):
        update.download_newer(tmp_path, "1.9.3")
    assert not list(tmp_path.glob("*.exe")) and not list(tmp_path.glob("*.part"))


class _Request:
    """An address and how it is asked for, although it is not a real one."""

    def __init__(self, address: str) -> None:
        self.address, self._said = address, {}

    def add_header(self, name: str, value: str) -> None:
        self._said[name] = value

    def get_header(self, name: str) -> str | None:
        return self._said.get(name)


def test_other_screens_only_search_among_the_photos_of_the_guests(
    con, saver, tmp_path, monkeypatch
) -> None:
    (tmp_path / "copy.jpg").write_bytes(b"copy")
    saver._media.get = lambda kind, item, hurry=False: tmp_path / "copy.jpg"
    ana, ben = saver.people()
    both, alone = add_photo(con, "both.jpg"), add_photo(con, "alone.jpg")
    for photo, person in (("both.jpg", ana), ("both.jpg", ben), ("alone.jpg", ana)):
        add_face(con, photo, unit(1), person, "manual")
    con.execute("UPDATE photos SET taken = '2012-05-01', place = 'Alp, Gerona, España'")
    con.commit()
    saver.turn_on(True)
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    place = f"/pantalla/{saver.settings.screen_key}/fotos"

    def find(query: str = "") -> tuple[list[int], set[int]]:
        found = client.get(f"{place}/find?{query}").json()
        photos = {photo["id"] for group in found["groups"] for photo in group["photos"]}
        return [person["id"] for person in found["people"]], photos

    assert find() == ([], set())  # without guests there is nothing to look at
    saver.change(all_photos=True)
    assert client.get(f"{place}/media/preview/{both}").status_code == 404
    saver.show_people([ben])
    people, photos = find()
    assert people == [ben] and both in photos and alone not in photos
    for query in (f"p={ana}", "q=ben", "q=alone", "q=alp", "a=2012-2012", "mes=5"):
        assert alone not in find(query)[1], query
    assert both in find("q=alp")[1] and both in find("q=ana+en+alp")[1]
    assert find("mes=6")[1] == find("tipo=videos")[1] == set()
    for kind in ("thumb", "preview", "video"):
        assert client.get(f"{place}/media/{kind}/{alone}").status_code == 404
    assert client.get(f"{place}/media/preview/{both}").content == b"copy"
    assert client.get(f"{place}/media/face/{ana}").status_code == 404
    screen = place.removesuffix("/fotos")
    assert client.post(f"{place}/queue", json={"value": both}).status_code == 403
    assert client.post(f"{screen}/saver/next").status_code == 403  # they only look
    saver.change(screens_control=True)
    assert set(client.post(f"{screen}/saver/next").json()) == {"current"}
    assert client.post(f"{screen}/saver/reject").status_code == 422
    asked = client.post(f"{place}/queue", json={"value": both}).json()
    assert asked["control"] and [photo["id"] for photo in asked["photos"]] == [both]
    assert client.post(f"{place}/queue", json={"value": alone}).status_code == 404
    assert client.delete(f"{place}/queue/{both}").json()["photos"] == []
    saver._media.original = lambda photo: None if photo == both else tmp_path / "gone.jpg"
    assert client.get(f"{place}/media/file/{both}").content == b"copy"  # the best that there is
    assert client.get(f"{place}/media/file/{alone}").status_code == 404
    assert client.post(f"{place}/zip", json={"value": [both, alone]}).status_code == 404
    key = client.post(f"{place}/zip", json={"value": [both, both]}).json()
    with zipfile.ZipFile(io.BytesIO(client.get(f"{place}/zip/{key}").content)) as zipped:
        assert zipped.testzip() is None and zipped.namelist() == [f"Foto {both}.jpg"]
        assert zipped.read(f"Foto {both}.jpg") == b"copy"
    assert client.get(f"{place}/zip/other").status_code == 404
    monkeypatch.setattr("facefinder.explore.time.sleep", lambda _: None)
    assert client.post(f"{place}/open", json={"value": ""}).status_code == 403  # there is no PIN
    saver.set_pin("4821")
    assert client.post(f"{place}/open", json={"value": "4820"}).status_code == 403
    assert alone not in find(f"p={ana}")[1]
    assert client.post(f"{place}/open", json={"value": "4821"}).status_code == 200
    people, photos = find()
    assert set(people) == {ana, ben} and photos == set()  # all of them would be too many
    assert alone in find(f"p={ana}")[1]
    seen = client.get(f"{place}/media/preview/{alone}")
    assert seen.status_code == 200 and seen.headers["cache-control"] == "no-store"
    con.execute("UPDATE people SET cover_id = 1")
    con.commit()
    assert client.get(f"{place}/media/face/{ana}").status_code == 200
    other = TestClient(client.app)  # another screen goes on without seeing them
    assert other.get(f"{place}/media/preview/{alone}").status_code == 404
    saver.set_pin("1111")  # changing it locks them all
    assert client.get(f"{place}/media/preview/{alone}").status_code == 404
    client.post(f"{place}/open", json={"value": "1111"})
    assert client.get(f"{place}/media/preview/{alone}").status_code == 200
    client.delete(f"{place}/open")
    assert client.get(f"{place}/media/preview/{alone}").status_code == 404
    saver.change(avoid=[ana])  # nor with someone who must not be seen
    assert both not in find()[1]
    assert client.get(f"{place}/media/preview/{both}").status_code == 404


def test_the_photos_seen_are_remembered_for_as_long_as_the_user_says(con, saver) -> None:
    ana, _ = saver.people()
    for name in ("old.jpg", "new.jpg"):
        add_photo(con, name)
        add_face(con, name, unit(1), ana, "manual")
    old, new = (i for (i,) in con.execute("SELECT id FROM photos ORDER BY id DESC LIMIT 2"))
    con.executemany(
        "INSERT INTO shown VALUES (?, ?)",
        [(old, time.time() - 3 * 86400), (new, time.time() - 3600)],
    )
    con.commit()
    for days, remembered in ((0, {old, new}), (1, {new}), (7, {old, new})):
        saver.change(memory=days)
        saver._look_again()
        assert saver._seen & {old, new} == remembered
    with pytest.raises(ValueError):
        saver.change(memory=-1)


def test_guests_see_those_kept_and_all_theirs_only_if_they_may(con, saver, tmp_path) -> None:
    (tmp_path / "copy.jpg").write_bytes(b"large")
    saver._media.original = lambda photo: None
    ana, ben = saver.people()
    both, alone = add_photo(con, "both.jpg"), add_photo(con, "alone.jpg")
    for photo, person in (("both.jpg", ana), ("both.jpg", ben), ("alone.jpg", ana)):
        add_face(con, photo, unit(1), person, "manual")
    con.execute("UPDATE people SET cover_id = 1")
    con.commit()
    saver._people_at = 0.0
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))

    def look(query: str = "") -> tuple[str, list[int], set[int]]:
        place = f"/pantalla/{saver.settings.guest_key}/fotos/find?{query}"
        found = client.get(place).json()
        photos = {photo["id"] for group in found["groups"] for photo in group["photos"]}
        return found["way"], [person["id"] for person in found["people"]], photos

    def code(address: str) -> int:
        return client.get(f"/pantalla/{saver.settings.guest_key}/fotos/{address}").status_code

    saver.keep([alone])
    assert look() == ("guardadas", [ana], {alone})
    assert code(f"media/face/{ana}") == 200 and code(f"media/face/{ben}") == 404
    saver.keep([both])
    assert look(f"p={ben}") == ("guardadas", [ana, ben], {both})
    saver.show_people([ben])
    assert look() == ("guardadas", [ben], {both})  # nothing of who was not chosen
    theirs = {i for i, *_ in saver.photos_to_take(ben)}
    other = min(theirs - {both})
    assert look("ver=invitados")[0] == "guardadas" and code(f"media/file/{other}") == 404
    assert look("ver=todas")[0] == "guardadas"
    saver.change(all_photos=True)
    assert look() == ("invitados", [ben], theirs)
    assert look("ver=guardadas")[2] == {both} and code(f"media/file/{other}") == 200
    for kind in ("file", "preview", "thumb"):
        assert code(f"media/{kind}/{alone}") == 404
    saver.show_people([])  # they have gone, but the link goes on for a while
    assert look() == ("invitados", [ben], theirs)
    families.save_family(con, "", families.Family("Los de casa", [ana, ben], home=True))
    assert look() == ("guardadas", [], set())  # those of the house are never shown
    families.save_family(con, "Los de casa", families.Family("Los de casa", [ana], home=True))
    saver.change(avoid=[ben])
    assert code(f"media/file/{both}") == 404


def test_the_link_of_the_guests_shows_nothing_new_once_they_have_gone(saver, monkeypatch) -> None:
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    wait_for_photos(saver)
    saver.show_people(saver.people()[:1])
    saver.change(screens_control=True)
    wait_for_photos(saver)
    ours = f"/pantalla/{saver.settings.screen_key}"
    assert not saver.watch()["code"]
    saver.show_code()
    assert saver.watch()["code"] == saver.settings.guest_key
    theirs = f"/pantalla/{saver.settings.guest_key}"
    assert client.get(f"{theirs}/tv/state").json()["slide"]
    now = time.time()
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now + 25)
    assert not saver.watch()["code"]  # it goes away by itself
    for leave in (lambda: setattr(saver.settings, "until", 0), lambda: saver.show_people([])):
        leave()
        state = client.get(f"{theirs}/tv/state").json()
        assert state["over"] and state["slide"] is None and not state["next"]
        assert client.get(f"{theirs}/tv/past").json() == []
        assert client.post(f"{theirs}/saver/next", json={}).status_code == 403
        shown = saver.watch()["slide"]["photos"][0]["id"]
        assert client.get(f"{theirs}/media/preview/{shown}").status_code == 404
        assert client.get(f"{ours}/tv/state").json()["slide"]


def test_automatic_time_shares_out_the_photos_and_always_has_a_guest() -> None:
    random.seed(3)
    photos = {
        i: SaverPhoto(
            i, frozenset({9} if i % 10 == 0 else {1, 2}),
            2010 + i % 10, f"{2010 + i % 10}-{i % 12 + 1:02}", "", str(i),
        )
        for i in range(3000)
    }  # fmt: skip
    until = time.time() + 3 * 3600
    chooser = Chooser(photos, {1, 2, 9}, {}, guests={9}, until=until, seconds=0)
    assert chooser.seconds == 36  # 300 photos in three hours
    slides = [chooser.choose(pair=i % 20 == 0) for i in range(350)]  # more than there are
    assert all(any(9 in photo.who for photo in slide.photos) for slide in slides)
    assert Chooser(photos, {1, 2}, {}, seconds=0).seconds == 30


def test_there_is_always_a_guest_however_short_each_photo_is() -> None:
    random.seed(3)
    photos = {
        i: SaverPhoto(i, frozenset({9} if i % 10 == 0 else {1, 2}), 2010, "2010-05", "", str(i))
        for i in range(3000)
    }
    until = time.time() + 3 * 3600  # 300 photos of the guest: 36 seconds for each one

    def alone(seconds: int) -> int:
        chooser = Chooser(photos, {1, 2, 9}, {}, guests={9}, until=until, seconds=seconds)
        slides = [chooser.choose(pair=i % 20 == 0) for i in range(180)]
        return sum(not any(9 in photo.who for photo in slide.photos) for slide in slides)

    assert alone(60) == alone(15) == 0  # better a photo of theirs again than the family alone


def test_no_photo_comes_twice_in_a_visit_while_there_are_others(monkeypatch) -> None:
    random.seed(3)
    photos = {
        i: SaverPhoto(i, frozenset({9}), 2005 + i % 19, f"{2005 + i % 19}-06", "", str(i // 3))
        for i in range(700)
    }
    now = start = 1.8e9
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now)
    shown: dict[int, float] = {}
    seen: list[int] = []
    for seconds in (30, 60, 15, 30):  # the settings change in the middle
        chooser = Chooser(photos, {9}, shown, guests={9}, until=start + 6 * 3600, seconds=seconds,
                          since=start)  # fmt: skip
        for i in range(170):
            seen += [photo.id for photo in chooser.choose(pair=i % 20 == 0).photos]
            now += 32
    assert len(seen) > 680 and len(set(seen[:690])) > 685


@pytest.mark.parametrize("calm", [True, False])
def test_what_was_seen_stays_seen_with_other_guests(monkeypatch, calm) -> None:
    random.seed(3)
    photos = {
        i: SaverPhoto(i, frozenset({8 + i % 2}), 2005 + i % 19, f"{2005 + i % 19}-06", "", str(i))
        for i in range(400)
    }
    now = 1.8e9
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now)
    shown = {i: now - 5 * 3600 for i in range(200)}  # before these guests were chosen
    chooser = Chooser(photos, {8, 9}, shown, guests={8, 9}, until=now + 4 * 3600, seconds=30,
                      since=now)  # fmt: skip
    seen = [chooser.choose(calm).photos[0].id for _ in range(200)]
    assert set(seen) == set(range(200, 400))
    # Now they repeat, and first those seen the longest ago
    now += 60
    assert all(chooser.choose(calm).photos[0].id < 200 for _ in range(30))


def test_photos_of_many_guests_come_more_than_those_of_one() -> None:
    random.seed(3)
    sizes = [{7}] * 6 + [{7, 8}] * 3 + [{7, 8, 9}] * 2 + [{7, 8, 9, 10}, {1, 2, 3, 7}]
    photos = {
        i: SaverPhoto(i, frozenset(sizes[i % 13]), 2005 + i % 19, f"{2005 + i % 19}-06", "", str(i))
        for i in range(2600)
    }
    start = time.time()
    chooser = Chooser(photos, range(1, 11), {}, guests={7, 8, 9, 10}, until=start + 5 * 3600,
                      seconds=60, since=start)  # fmt: skip
    guests = Counter(len(photos[i].who & chooser.guests) for i in chooser._picked)
    # Someone alone comes too, but less, and those of the house count much less than the guests
    assert 0 < guests[1] < guests[2] < guests[3] < guests[4]


def test_two_photos_years_apart_do_not_come_twice_in_a_visit() -> None:
    photos = {i: SaverPhoto(i, frozenset({9}), 2000 + 8 * i, "", "", str(i)) for i in range(3)}
    now = time.time()
    shown = dict.fromkeys(photos, now - 4 * 3600)
    chooser = Chooser(photos, {9}, shown, guests={9}, until=now + 3600, since=now - 5 * 3600)
    assert chooser._pair() is None


def test_the_screensaver_answers_again_when_its_server_is_lost(saver, monkeypatch) -> None:
    monkeypatch.setattr("facefinder.saver_web.CHECK", 0.1)
    taken = socket.create_server(("0.0.0.0", 0))
    port = taken.getsockname()[1]
    network = Network(saver, saver._media, TextSearch(Path()), port)

    def answers() -> bool:
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if network._server and network._server.started and network._answers():
                return True
            time.sleep(0.05)
        return False

    network.set(True)
    time.sleep(0.5)
    taken.close()  # the program that was closing
    assert answers()
    lost = network._server
    lost.servers[0].get_loop().call_soon_threadsafe(lost.servers[0].close)
    end = time.monotonic() + 10
    while network._server is lost and time.monotonic() < end:
        time.sleep(0.05)
    assert network._server is not lost and answers()
    network.set(False)
    network._watcher.join(10)
    assert not network._thread.is_alive()


def test_puts_together_those_who_appear_together(con) -> None:
    who = "Ana", "Ben", "Eva", "Leo"
    names = [people.rename(con, people.new_group(con), name).person for name in who]
    ana, ben, eva, leo = names
    for i in range(6):
        for person in (ana, eva) if i % 2 else (ben, leo):
            add_face(con, f"{i}.jpg", unit(person), person, "manual")
    con.commit()
    order = families.by_company(con, names)
    assert abs(order.index(ana) - order.index(eva)) == 1 == abs(order.index(ben) - order.index(leo))

    families.save_family(con, "", families.Family("Amigos", [leo, ana]))
    assert set(families.in_order(con, names)[:2]) == {leo, ana}
    families.save_family(con, "", families.Family("Primos", [ana, ben]))  # she can only be in one
    assert [(f.name, set(f.people)) for f in families.list_families(con)] == [
        ("Amigos", {leo}), ("Primos", {ana, ben}),
    ]  # fmt: skip
    families.save_family(con, "Primos", families.Family("Los primos", [ana]))
    families.save_family(con, "Amigos", families.Family("Amigos", []))
    assert [f.name for f in families.list_families(con)] == ["Los primos"]


def test_the_families_go_in_the_order_that_the_user_wants(con) -> None:
    who = [people.rename(con, people.new_group(con), name).person for name in ("Ana", "Ben", "Eva")]
    for name, person in zip(("Primos", "Vecinos", "Los de casa"), who, strict=True):
        family = families.Family(name, [person], home=name == "Los de casa")
        families.save_family(con, "", family)
    assert [f.name for f in families.list_families(con)] == ["Los de casa", "Primos", "Vecinos"]
    families.swap(con, "Vecinos", "Primos")
    assert [f.name for f in families.list_families(con)] == ["Los de casa", "Vecinos", "Primos"]
    assert families.in_order(con, who) == [who[2], who[1], who[0]]
    families.save_family(con, "Vecinos", families.Family("Del pueblo", [who[1]]))  # it stays there
    assert [f.name for f in families.list_families(con)] == ["Los de casa", "Del pueblo", "Primos"]


def test_those_of_the_house_go_first_and_in_no_other_family(con) -> None:
    who = "Ana", "Ben", "Eva"
    ana, ben, eva = (people.rename(con, people.new_group(con), name).person for name in who)
    families.save_family(con, "", families.Family("Primos", [ana, ben]))
    con.execute("INSERT INTO settings VALUES ('saver', ?)", (json.dumps({"family": [ben]}),))
    assert [(f.name, f.people) for f in families.list_families(con)] == [
        ("Los de casa", [ben]), ("Primos", [ana]),
    ]  # fmt: skip
    families.save_family(con, "Los de casa", families.Family("Los de casa", [ben, eva], home=True))
    con.execute("UPDATE settings SET value = '{}' WHERE key = 'saver'")  # it no longer matters
    first, second = families.list_families(con)
    assert first.home and first.people == [ben, eva] and second.people == [ana]
    assert families.in_order(con, [ana, ben, eva])[-1] == ana


def test_only_offers_who_is_in_the_folders_shown(con, saver, tmp_path) -> None:
    con.execute("INSERT INTO folders(id, path) VALUES (77, '/friends')")
    friend = people.rename(con, people.new_group(con), "Friend").person
    face = add_face(con, "party.jpg", unit(9), friend, "manual")
    con.execute("UPDATE files SET folder_id = 77 WHERE path = 'party.jpg'")
    con.commit()
    families.save_family(con, "", families.Family("Friends", [friend]))
    assert face and friend in [p["id"] for p in saver.state()["people"]]
    assert saver.state()["families"] == [
        {"name": "Friends", "home": False, "everyone": [friend], "people": [friend]}
    ]
    saver.change(hidden=[77])
    state = saver.state()
    assert friend not in [p["id"] for p in state["people"]] and not state["families"]


def test_does_not_group_what_is_hardly_a_face(con) -> None:
    def add(seed: int, quality: float) -> list[int]:
        faces = [add_face(con, f"{seed}-{i}.jpg", unit(seed, 0.3, i)) for i in range(5)]
        for face in faces:
            con.execute("UPDATE faces SET w = 90, quality = ? WHERE id = ?", (quality, face))
        return faces

    clear, bears = add(1, 21), add(2, 15)
    old = people.new_group(con)  # from before they were told apart
    con.executemany(
        "UPDATE faces SET person_id = ?, source = 'reference' WHERE id = ?",
        [(old, face) for face in bears],
    )
    assert group_unnamed(con) == 1
    assert person_of(con, clear[0]) and not any(person_of(con, face) for face in bears)
    assert con.execute("SELECT COUNT(*) FROM people").fetchone() == (1,)


def test_a_name_is_the_same_without_its_accents(con) -> None:
    first = people.rename(con, people.new_group(con), "Víctor Nardo").person
    second = people.rename(con, people.new_group(con), "victor nardo").person
    assert second == first
    assert people.rename(con, first, "Victor Nardo").person == first  # only written otherwise
    assert con.execute("SELECT name FROM people").fetchall() == [("Victor Nardo",)]


def test_who_left_a_family_stays_in_it_but_is_not_shown(con, saver) -> None:
    ana, ben = saver.people()
    both, alone = add_photo(con, "both.jpg"), add_photo(con, "alone.jpg")
    for photo, person in (("both.jpg", ana), ("both.jpg", ben), ("alone.jpg", ana)):
        add_face(con, photo, unit(1), person, "manual")
    con.commit()
    families.save_family(con, "", families.Family("Primos", [ana, ben], away=[ben]))
    saver.set_usual([ana])
    state = saver.state()
    assert state["away"] == [ben]
    home, cousins = state["families"]
    assert (home["everyone"], home["people"]) == ([ana], [ana])
    assert (cousins["everyone"], cousins["people"]) == ([ben], [])
    with saver._lock:
        saver._look_again()
        assert alone in saver._chooser.photos and both not in saver._chooser.photos
    assert families.in_order(con, [ben, ana])[-1] == ben
    saver.set_usual([ana, ben])  # chosen one by one
    with saver._lock:
        saver._look_again()
        assert both in saver._chooser.photos


def test_moves_someone_to_another_family(con) -> None:
    ana, ben = (people.rename(con, people.new_group(con), n).person for n in ("Ana", "Ben"))
    families.save_family(con, "", families.Family("Primos", [ana, ben], away=[ana]))
    families.save_family(con, "", families.Family("Amigos", [ben]))
    families.move(con, ana, "Amigos")
    (friends,) = families.list_families(con)
    assert (friends.name, friends.people, friends.away) == ("Amigos", [ben, ana], [])
    families.set_away(con, ana, True)
    assert families.list_families(con)[0].away == [ana]
    families.set_away(con, ana, False)
    families.move(con, ana, None)
    assert [(f.people, f.away) for f in families.list_families(con)] == [([ben], [])]


def test_many_names_are_cut_in_the_title(con) -> None:
    names = ["Ana", "Ben", "Eva", "Leo", "Mar", "Pau"]
    ids = [people.rename(con, people.new_group(con), name).person for name in names]
    families.save_family(con, "", families.Family("Primos", ids[:3], away=[ids[2]]))
    known = [SimpleNamespace(id=i, name=n) for i, n in zip(ids, names, strict=True)]
    parts = [(f, [p for p in known if p.id in f.people]) for f in families.list_families(con)]
    lib = SimpleNamespace(people=lambda: known, families=lambda: parts)
    assert Search(ids[:3]).names(lib) == "Ana, Ben y Eva"
    assert Search(ids).names(lib) == "Ana, Ben, Eva y 3 más"
    assert Search(ids[:2], match_any=True).names(lib) == "Primos"  # without who left it


def test_filters_by_kind_and_month(con) -> None:
    for name, taken, seconds in (("a", "2018-12-26", None), ("b", "2018-07", 9.0), ("c", None, 3)):
        photo = add_photo(con, f"{name}.jpg")
        con.execute("UPDATE photos SET hash = ?, taken = ?, duration = ?, year = 2018 WHERE id = ?",
                    (name, taken, seconds, photo))  # fmt: skip
    lib = SimpleNamespace(con=con, people=list, families=list)

    def found(**query: str) -> tuple[str, list[str]]:
        search = Search.read(lib, query)
        assert (
            Search.read(lib, dict(p.split("=") for p in search.address()[2:].split("&"))) == search
        )
        return search.title(lib), sorted(p.path for p in find_with(lib, search))

    assert found(tipo="videos") == ("Vídeos", ["b.jpg", "c.jpg"])
    assert found(tipo="fotos", mes="12") == ("Fotos de diciembre", ["a.jpg"])
    assert found(mes="7", a="2018-2018") == ("Fotos y vídeos de julio de 2018", ["b.jpg"])
    assert Search([], kind="fotos").is_empty and not Search([], years=(2018, 2018)).is_empty


def test_copies_the_videos_that_the_window_cannot_play(con, tmp_path) -> None:
    path = tmp_path / "vieja.avi"
    film(path, [0, 100, 200])
    copy = tmp_path / "copia.mp4"
    shares: list[float] = []
    assert not video.plays_anywhere(path)
    assert video.make_film(path, copy, lambda share: not shares.append(share))
    assert video.plays_anywhere(copy) and round(video.read_info(copy).duration) == 6
    assert shares == sorted(shares) and 0.9 < shares[-1] <= 1
    assert not video.make_film(path, copy, lambda share: share < 0.5)


def damaged_film(path) -> None:
    """Record a video with sound, and spoil some pieces of its sound as an old disk does."""
    with av.open(str(path), "w") as container:
        sound = container.add_stream("aac", rate=48000, layout="stereo")
        picture = container.add_stream("libx264", rate=10)
        codec = picture.codec_context
        codec.width, codec.height, codec.pix_fmt = 64, 48, "yuv420p"
        for _ in range(60):
            image = np.zeros((48, 64, 3), np.uint8)
            container.mux(picture.encode(av.VideoFrame.from_ndarray(image, "bgr24")))
            noise = np.random.default_rng(1).normal(0, 0.1, (2, 4800)).astype(np.float32)
            frame = av.AudioFrame.from_ndarray(noise, "fltp", "stereo")
            frame.sample_rate = 48000
            container.mux(sound.encode(frame))
        container.mux(picture.encode())
        container.mux(sound.encode())
    with av.open(str(path)) as container:
        packets = [(one.pos, one.size) for one in container.demux(audio=0) if one.size]
    with path.open("rb+") as file:
        for at, size in packets[100:140]:
            file.seek(at)
            file.write(b"\xff" * size)


def test_a_video_with_damaged_sound_is_copied_without_it(tmp_path) -> None:
    path, copy = tmp_path / "vieja.mp4", tmp_path / "copia.mp4"
    damaged_film(path)
    with av.open(str(path)) as container, pytest.raises(av.FFmpegError):
        list(container.decode(audio=0))
    assert video.make_film(path, copy, lambda share: True)
    with av.open(str(copy)) as container:
        heard = [frame.time + frame.samples / 48000 for frame in container.decode(audio=0)]
        size = container.streams.video[0].codec_context
        assert (size.width, size.height) == (64, 48)  # although its sound comes first
    assert heard[-1] == pytest.approx(6, abs=0.1)  # what is after the damage is not heard early


def test_what_fails_in_the_window_is_brought_whole_and_copied(con, tmp_path) -> None:
    source = tmp_path / "vieja.mp4"
    damaged_film(source)
    data = source.read_bytes()
    with con:
        con.execute("INSERT INTO folders(id, path) VALUES (1, 'Z:/fotos')")
        con.execute("INSERT INTO photos(id, hash) VALUES (5, x'05')")
        con.execute("INSERT INTO files VALUES (1, 1, 'vieja.mp4', 9, 0, 5, ?, 0)", (db.DONE,))
    media = Media(Path(con.execute("PRAGMA database_list").fetchone()[2]), tmp_path / "cache")
    media.piece = lambda _, at: Piece(data[at : at + PART], len(data), True)
    shares: list[float] = []
    copy = media.film(5, lambda share: not shares.append(share), fails=True)
    assert copy and copy.name == "5.mp4" and media.film(5, lambda share: False) == copy
    assert shares == sorted(shares) and shares[0] < 0.5 < shares[-1] <= 1


def squeezed_copy(path) -> None:
    """Leave a copy as those of the versions that did not know the size in time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), "w", format="mp4") as container:
        picture = container.add_stream("libx264", rate=10)
        codec = picture.codec_context
        codec.width, codec.height, codec.pix_fmt = 640, 480, "yuv420p"
        image = np.zeros((480, 640, 3), np.uint8)
        container.mux(picture.encode(av.VideoFrame.from_ndarray(image, "bgr24")))
        container.mux(picture.encode())


def wide_video(con, tmp_path) -> Media:
    """Know a wide video, number 5, that the window cannot play."""
    source = tmp_path / "vieja.avi"
    with av.open(str(source), "w") as container:
        picture = container.add_stream("mpeg4", rate=10)
        codec = picture.codec_context
        codec.width, codec.height, codec.pix_fmt = 320, 180, "yuv420p"
        image = np.zeros((180, 320, 3), np.uint8)
        for _ in range(20):
            container.mux(picture.encode(av.VideoFrame.from_ndarray(image, "bgr24")))
        container.mux(picture.encode())
    with con:
        con.execute("INSERT INTO folders(id, path) VALUES (1, ?)", (str(tmp_path),))
        con.execute("INSERT INTO photos(id, hash, duration) VALUES (5, x'05', 2)")
        con.execute("INSERT INTO files VALUES (1, 1, 'vieja.avi', 9, 0, 5, ?, 0)", (db.DONE,))
    media = Media(tmp_path / "faces.db", tmp_path / "cache")
    media.save("thumb", 5, thumbnail(image))
    return media


def height_of(path) -> int:
    with av.open(str(path)) as container:
        return container.streams.video[0].codec_context.height


def test_the_copies_that_were_squeezed_are_made_again(con, tmp_path) -> None:
    media = wide_video(con, tmp_path)
    saver = Saver(tmp_path / "faces.db", media)
    film, clip = media.path("film", 5).with_suffix(".mp4"), saver.clip_path(5)
    squeezed_copy(film)
    squeezed_copy(clip)
    (tmp_path / "vieja.avi").rename(tmp_path / "out.avi")  # without it, better that than nothing
    assert media.film(5, lambda _: True) == film and height_of(film) == 480
    assert saver._load(saver._photo(5)) and height_of(clip) == 480
    (tmp_path / "out.avi").rename(tmp_path / "vieja.avi")
    assert media.film(5, lambda _: True) == film and height_of(film) == 180
    assert saver._load(saver._photo(5)) and height_of(clip) == 180
    moment = film.stat().st_mtime_ns
    assert media.film(5, pytest.fail) == film and film.stat().st_mtime_ns == moment
    media.save("thumb", 5, thumbnail(np.zeros((480, 640, 3), np.uint8)))
    squeezed_copy(film)  # this one has always had that shape
    assert media.film(5, pytest.fail) == film


def test_a_television_that_cannot_go_on_with_a_video_gets_a_copy(con, tmp_path) -> None:
    media = wide_video(con, tmp_path)
    damaged_film(tmp_path / "vieja.mp4")
    with con:
        con.execute("UPDATE files SET path = 'vieja.mp4'")
    saver = Saver(tmp_path / "faces.db", media)
    saver.settings.key = saver.settings.phone_key = "key"
    client = TestClient(network_app(saver, media, None))
    address = f"/{saver.settings.key}/media/film/5"
    assert client.get(f"{address}?copy=1").status_code == 404  # nobody is watching it
    saver.settings.on = True
    assert saver._load(saver._photo(5, whole=True))
    original = (tmp_path / "vieja.mp4").read_bytes()
    assert client.get(address).content == original
    copy = client.get(f"{address}?copy=1").content
    assert copy != original and client.get(address).content == copy  # also from now on


def test_the_guests_come_about_as_often_as_each_other() -> None:
    random.seed(2)
    guests = [7] * 900 + [8] * 700 + [9] * 90 + [10] * 80 + [11] * 4
    photos = {
        i: SaverPhoto(i, frozenset({who}), 2005 + i % 19, f"{2005 + i % 19}-06", "", str(i))
        for i, who in enumerate(guests)
    }
    start = time.time()
    chooser = Chooser(photos, {1, *guests}, {}, guests=set(guests), until=start + 5 * 3600,
                      seconds=60, since=start)  # fmt: skip
    times = Counter(who for i in chooser._picked for who in photos[i].who)
    # Whoever has few comes with all of them, and the others about the same
    assert times[11] == 4 and max(times.values()) < 1.9 * min(times[g] for g in (7, 8, 9, 10))


def test_someone_with_few_photos_does_not_repeat_them_all_the_time() -> None:
    random.seed(2)
    photos = {
        i: SaverPhoto(i, frozenset({7 if i < 5 else 8}), 2010, "", "", str(i)) for i in range(99)
    }
    chooser = Chooser(photos, {7, 8}, {}, guests={7, 8}, seconds=60)
    times = Counter(slide.photos[0].id for _ in range(95) if (slide := chooser.choose(calm=False)))
    assert max(times.values()) <= 3


def test_videos_do_not_repeat_while_there_are_photos() -> None:
    random.seed(4)
    photos = {i: SaverPhoto(i, frozenset({9}), 2015, "2015-06", "", str(i)) for i in range(60)}
    photos |= {
        i: SaverPhoto(i, frozenset({9}), 2015, "2015-06", "", str(i), duration=20.0)
        for i in range(60, 65)
    }
    chooser = Chooser(photos, {9}, {}, guests={9})
    seen = [chooser.choose(video=i % 3 == 0).photos[0].id for i in range(65)]
    assert sorted(seen) == list(range(65))


def test_goes_back_and_forward_through_the_same_slides(saver) -> None:
    wait_for_photos(saver)
    first = saver.watch()["slide"]
    after = []
    for _ in range(4):
        saver.next()
        after.append(saver.watch()["slide"])
    back = []
    for _ in range(4):
        saver.previous()
        back.append(saver.watch()["slide"])
    assert back == [*after[-2::-1], first]
    saver.previous()  # there is nothing before the first one
    assert saver.watch()["slide"] == first
    again = []
    for _ in range(4):
        saver.next()
        again.append(saver.watch()["slide"])
    assert again == after


def test_a_video_whose_copy_was_deleted_is_prepared_again(saver, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("facefinder.saver.MOST_CLIPS", 1)
    monkeypatch.setattr(
        "facefinder.saver.make_clip", lambda _, target, *__: target.write_bytes(b"")
    )
    monkeypatch.setattr(saver._media, "original", lambda photo: tmp_path / "a.avi")
    for item in (901, 902):
        assert saver._load(SaverPhoto(item, frozenset(), 2015, "", "", "", duration=9.0))
        saver._ready.add(item)
        time.sleep(0.02)
    assert 901 not in saver._ready and not saver.clip_path(901).exists()
    assert saver.clip_path(902).exists()


def test_a_copy_that_appears_later_counts_as_seen() -> None:
    looks = {i: unit(i) for i in range(6)}
    looks[5] = looks[0]  # the same photo, in another folder and with another date
    photos = {i: SaverPhoto(i, frozenset({9}), 2010 + i, "", "", str(i)) for i in range(1, 6)}
    chooser = Chooser(photos, {9}, {0: 100.0}, looks=looks)  # 0 is not here any more
    assert chooser.shown == {0: 100.0, 5: 100.0}
    seen = [chooser.choose().photos[0].id for _ in range(5)]
    assert sorted(seen[:4]) == [1, 2, 3, 4]


def test_photos_without_a_date_come_with_the_oldest() -> None:
    random.seed(1)
    photos = {
        i: SaverPhoto(i, frozenset({9}), 0 if i < 3 else 2000 + i % 10, "", "", str(i))
        for i in range(60)
    }
    chooser = Chooser(photos, {9}, {})
    seen = [chooser.choose().photos[0] for _ in range(60)]
    assert {0, 1, 2} <= {photo.id for photo in seen} and all(not p.taken for p in seen)


def test_counts_the_photos_for_some_guests(saver, monkeypatch) -> None:
    looks = {i: unit(i) for i in range(1, 100)}
    monkeypatch.setattr("facefinder.saver.load_looks", lambda con, photos: looks)
    ana, ben = saver.people()
    now = time.time()
    both = saver.estimate([ana, ben], now, now + 600)
    assert both["photos"] == 12 and both["seconds"] == 50  # ten minutes for twelve
    assert saver.estimate([ana], now, now + 600)["photos"] == 6
    assert saver.estimate([], now, now + 600)["photos"] == 0


def test_the_television_gets_the_next_photos_and_tells_which_it_showed(
    con, saver, monkeypatch
) -> None:
    looks = {i: unit(i) for i in range(1, 100)}
    monkeypatch.setattr("facefinder.saver.load_looks", lambda con, photos: looks)
    saver.start_over()
    time.sleep(0.6)
    wait_for_photos(saver)
    now = saver.watch()
    assert now["next"] and all(slide["photos"] for slide in now["next"]) and now["left"] > 0
    alone = [photo["id"] for slide in now["next"][:2] for photo in slide["photos"]]
    saver.saw(alone)
    wait_for_photos(saver)
    after = saver.watch()
    assert after["slide"] == now["next"][1]  # it goes on with what is on the screen
    left = {p["id"] for s in after["next"] for p in s["photos"]}
    assert not left & set(alone)
    known = {row[0] for row in con.execute("SELECT photo_id FROM shown")}
    assert set(alone) <= known


def test_another_visit_with_the_same_guests_has_other_photos() -> None:
    photos = {
        i: SaverPhoto(i, frozenset({9}), 2000 + i % 20, f"{2000 + i % 20}-06", "", str(i))
        for i in range(1500)
    }
    now = time.time()

    def picked(since: float) -> set[int]:
        until = now + 4 * 3600
        return Chooser(photos, {9}, {}, guests={9}, until=until, seconds=30, since=since)._picked

    assert picked(now) == picked(now)  # looking again during a visit does not change them
    assert len(picked(now) & picked(now - 1000)) < 0.8 * len(picked(now))


def test_then_and_now_has_nobody_else_if_possible() -> None:
    random.seed(1)
    photos = {
        i: SaverPhoto(i, frozenset({1, 2}), 2000 + i, "", "", str(i), extra=i % 3)
        for i in range(20)
    }
    chooser = Chooser(photos, {1, 2}, {})
    for _ in range(10):
        assert all(photo.extra == 0 for photo in chooser._pair().photos)
    with_others = {i: photo for i, photo in photos.items() if photo.extra}
    assert Chooser(with_others, {1, 2}, {})._pair()


def test_other_screens_only_look_at_what_the_television_shows(saver, monkeypatch) -> None:
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    place = f"/pantalla/{saver.settings.screen_key}"
    assert client.get(f"{place}/").status_code == 200
    assert client.get("/pantalla/other/").status_code in (404, 405)
    wait_for_photos(saver)
    tv = saver.watch()["slide"]
    start = saver._since
    monkeypatch.setattr("facefinder.saver.time.time", lambda: start + 5000)
    saver._watched = start + 4999
    state = client.get(f"{place}/tv/state").json()
    assert state["slide"] == tv and state["gone"] >= 5000  # the television goes first
    saver._watched = start
    assert client.get(f"{place}/tv/state").json()["paused"]  # it stops when the television is off
    saver.pause(False)
    saver._since = start
    shown = tv["photos"][0]["id"]  # with so few photos, the same one may be the next
    saver._queue = deque(s for s in list(saver._queue) if s.photos[0].id != shown)
    assert client.get(f"{place}/tv/state").json()["slide"] != tv  # but can go on without it
    assert saver._watched == start
    for action in ("next", "change", "people"):  # not even the first one, unless they are let
        assert client.post(f"{place}/saver/{action}", json={"value": {}}).status_code in (403, 422)
    assert client.get(f"{place}/saver/state").status_code in (404, 405)
    assert client.get(f"{place}/media/preview/123456").status_code in (
        404,
        405,
    )  # not on the screen
    assert "screen_key" not in saver.state()


def test_counts_what_has_been_seen_and_what_is_left(saver, monkeypatch) -> None:
    looks = {i: unit(i) for i in range(1, 100)}
    monkeypatch.setattr("facefinder.saver.load_looks", lambda con, photos: looks)
    saver.start_over()
    time.sleep(0.6)
    wait_for_photos(saver)
    saver.watch()
    before = saver.state()["count"]
    saver.next()
    after = saver.state()["count"]  # those that are coming do not count yet
    assert before["photos"] == after["photos"] == 12 and before["new"] - after["new"] == 1
    saver.show_people(saver.people()[:1])
    saver.start_over()
    assert saver.state()["count"]["new"] == saver.state()["count"]["photos"]


def test_other_screens_go_back_and_download_only_what_has_been_shown(saver, tmp_path) -> None:
    (tmp_path / "copy.jpg").write_bytes(b"photo")
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    place = f"/pantalla/{saver.settings.screen_key}"
    wait_for_photos(saver)
    first = saver.watch()["slide"]
    assert client.get(f"{place}/tv/past").json() == []
    saver.next()
    assert client.get(f"{place}/tv/past").json() == [first]
    item = first["photos"][0]["id"]
    answer = client.get(f"{place}/media/file/{item}")
    assert answer.status_code == 200 and "attachment" in answer.headers["content-disposition"]
    assert client.get(f"{place}/media/file/123456").status_code == 404
    pause = f"{place}/saver/pause"
    assert client.post(pause, json={"value": True}).status_code == 403
    saver.change(screens_control=True)
    assert client.post(pause, json={"value": True}).status_code == 200 and saver._paused


def test_guests_do_not_go_back_to_photos_from_before_they_came(saver, monkeypatch) -> None:
    wait_for_photos(saver)
    first = saver.watch()["slide"]["photos"][0]["id"]
    saver.next()
    assert saver.past() and saver.is_near(first)
    monkeypatch.setattr(saver, "_guests", lambda: True)
    monkeypatch.setattr(saver, "_takers", lambda: {1})
    monkeypatch.setattr(saver, "who_is_in", lambda photos: ({}, []))
    saver.turn_on(False)  # or it might be chosen again to come later
    for thread in saver._threads:
        thread.join()
    saver._queue.clear()
    saver._current = None  # with so few photos, it may be the same one again
    assert saver.past() == [] and not saver.is_near(first)


def test_subfolders_can_be_left_out_and_come_back(con, photos, index) -> None:
    (photos / "2012" / "WhatsApp" / "Enviadas").mkdir(parents=True)
    (photos / "2012" / "WhatsApp" / "c.png").write_bytes(PNG(200))
    (photos / "2012" / "WhatsApp" / "Enviadas" / "d.png").write_bytes(PNG(100))
    index()
    folder = list_folders(con)[0].id
    done = progress(con)[db.DONE]
    (top,) = [one for one in list_subfolders(con, folder) if one.path == "2012"]
    assert top.inside and not top.ignored
    set_ignored(con, folder, "2012/WhatsApp/Enviadas", True)
    assert progress(con)[db.DONE] == done - 1  # at once, without looking at the drive
    (top,) = [one for one in list_subfolders(con, folder) if one.path == "2012"]
    assert top.left_out == 1
    set_ignored(con, folder, "2012/WhatsApp", True)  # it takes the place of the one inside
    assert list_ignored(con, folder) == ["2012/WhatsApp"]
    scan_folders(con)
    assert progress(con)[db.DONE] == done - 2 and progress(con)[db.PENDING] == 0
    assert [one.ignored for one in list_subfolders(con, folder, "2012")] == [True]
    set_ignored(con, folder, "2012/WhatsApp", False)
    assert progress(con)[db.DONE] == done  # also at once
    lost = photos / "2012" / "WhatsApp" / "c.png"
    date = lost.stat().st_mtime
    lost.unlink()
    scan_folders(con)
    assert progress(con)[db.DONE] == done - 1  # it was gone
    lost.write_bytes(PNG(200))
    os.utime(lost, (date, date))  # the same file is back
    scan_folders(con)
    assert progress(con)[db.DONE] == done  # nothing is processed again


def test_finds_the_televisions_of_the_network(monkeypatch) -> None:
    class Line:
        def close(self) -> None:
            pass

    def connect(where: tuple[str, int], timeout: float) -> Line:
        if where != ("192.168.1.30", 5555):
            raise OSError
        return Line()

    monkeypatch.setattr("facefinder.television.socket.create_connection", connect)
    assert find_televisions("192.168.1.20") == ["192.168.1.30"]
    assert find_televisions("192.168.1.30") == []  # not this computer


def test_groups_that_are_clearly_somebody_known_are_given_to_them(con, family) -> None:
    ana, _ = family

    def group(spread: float, name: str, source: str = "reference") -> int:
        made = people.new_group(con)
        for i in range(6):
            add_face(con, f"{name}{i}.jpg", unit(1, spread, 60 + i), made, source)
        con.commit()
        return made

    clear, doubtful = group(0.5, "clear"), group(2.6, "doubtful")
    apart, by_hand = group(0.5, "apart"), group(0.5, "hand", "manual")
    people.tell_apart(con, apart, ana)
    before = con.execute("SELECT COUNT(*) FROM faces WHERE person_id = ?", (ana,)).fetchone()[0]
    assert absorb(con) == 1
    left = {p for (p,) in con.execute("SELECT DISTINCT person_id FROM faces")}
    assert clear not in left and {doubtful, apart, by_hand} <= left
    after = con.execute("SELECT COUNT(*) FROM faces WHERE person_id = ?", (ana,)).fetchone()[0]
    assert after == before + 6


def test_offers_to_put_away_those_who_go_with_people_of_no_interest(con) -> None:
    away, mate, friend, ana = (people.new_group(con) for _ in range(4))
    people.rename(con, ana, "Ana")
    for i in range(4):
        for person in (away, mate):
            add_face(con, f"class{i}.jpg", unit(person), person, "reference")
        for person in (friend, ana):
            add_face(con, f"party{i}.jpg", unit(person), person, "reference")
    con.commit()
    assert db.of_no_interest(con) == []
    people.hide(con, away)
    assert db.of_no_interest(con) == [mate]
    assert db.share_named(con) == 0.5


def test_looks_for_more_faces_of_a_person_until_they_are_refused(con, family) -> None:
    ana, _ = family
    group = people.new_group(con)
    for i in range(3):
        add_face(con, f"group{i}.jpg", unit(1, 0.8, 70 + i), group, "reference")
    alone = add_face(con, "alone.jpg", unit(1, 1.2, 80))
    add_face(con, "other.jpg", unit(7))
    con.execute("UPDATE faces SET w = 80")
    con.commit()
    found = candidates(con, ana)
    assert [(one.group, len(one.faces)) for one in found] == [(group, 3), (None, 1)]
    people.tell_apart(con, group, ana)
    change = people.refuse(con, ana, [alone])
    assert candidates(con, ana) == []
    people.undo(con, change)
    assert [one.faces for one in candidates(con, ana)] == [[alone]]


def test_the_phones_that_know_the_pin_always_control_the_television(saver, monkeypatch) -> None:
    monkeypatch.setattr("facefinder.saver_web.time.sleep", lambda _: None)
    saver.settings.key = "secret"
    saver.set_pin("4821")
    app = network_app(saver, saver._media, TextSearch(Path()))
    ours, other = TestClient(app), TestClient(app)
    settings = f"/ajustes/{saver.settings.phone_key}"
    assert ours.post(f"{settings}/pin", json={"value": "4821"}).status_code == 200
    screen = f"/pantalla/{saver.settings.screen_key}"
    for client, may in ((ours, True), (other, False)):
        assert client.get(f"{screen}/tv/state").json()["control"] is may
        assert client.get(f"{screen}/fotos/queue").json()["control"] is may
        code = client.post(f"{screen}/saver/next", json={}).status_code
        assert code == (200 if may else 403)
    search = f"{screen}/fotos"
    assert not ours.get(f"{search}/find").json()["locked"]  # nor does it ask in the search
    assert other.get(f"{search}/find").json()["locked"]
    other.post(f"{search}/open", json={"value": "4821", "keep": True})
    other.delete(f"{search}/open")
    assert not other.get(f"{search}/find").json()["locked"]
    saver.set_pin("")  # without a number, nobody has shown to be of the house
    assert not ours.get(f"{screen}/tv/state").json()["control"]


def test_finds_the_serial_number_of_cast_in_a_screen() -> None:
    screen = (
        '<node index="0" text="Google Cast" /><node text="Número de versión" />'
        '<node text="3.74.1015734857.04" /><node text="Número de serie" />'
        '<node text="aBc12dEf34GhI56jKl78" />'
    )
    assert find_serial(screen) == "aBc12dEf34GhI56jKl78"
    assert find_serial('<node text="Número de serie" /><node text="3.74.10" />') == ""


def test_reads_what_the_television_answers_about_cast(monkeypatch) -> None:
    said = []

    def talk(ip: str, question: dict):
        said.append(question["type"])
        yield {"type": "PING"}
        if question["type"] == "GET_APP_AVAILABILITY":
            yield {"responseType": question["type"], "availability": {"1A2B3C4D": "APP_AVAILABLE"}}
        elif question["type"] == "GET_STATUS":
            music = {"displayName": "Música", "appId": "CC", "isIdleScreen": False}
            yield {
                "type": "RECEIVER_STATUS",
                "status": {"applications": [music] if playing else []},
            }
        elif question["type"] == "LAUNCH":
            yield {"type": "LAUNCH_STATUS", "status": "USER_ALLOWED"}
            yield {"type": "RECEIVER_STATUS", "status": {"applications": [{"appId": "1A2B3C4D"}]}}

    playing = True
    monkeypatch.setattr(cast, "_talk", talk)
    assert cast.clean_id(" 1a2b3c4d ") == "1A2B3C4D"
    with pytest.raises(cast.CastError):
        cast.clean_id("1A2B")
    assert cast.is_ready("192.168.1.20", "1A2B3C4D")
    assert not cast.is_ready("192.168.1.20", "00000000")
    with pytest.raises(cast.CastError, match="Música"):
        cast.open_app("192.168.1.20", "1A2B3C4D")
    assert "LAUNCH" not in said  # it would stop the music
    playing = False
    cast.open_app("192.168.1.20", "1A2B3C4D")
    assert "LAUNCH" in said


def test_shows_what_was_sent_to_the_television_and_goes_on_as_before(saver) -> None:
    wait_for_photos(saver)
    saver.watch()
    first, second = [slide.photos[0].id for slide in list(saver._queue)[2:4]]
    saver.play([first, second])
    end = time.monotonic() + 10
    while saver.watch()["slide"]["photos"][0]["id"] != first:  # once it is read, without waiting
        assert time.monotonic() < end
        time.sleep(0.02)
    while second not in saver._ready and time.monotonic() < end:
        time.sleep(0.02)
    assert saver.state()["playing"] == {"at": 1, "of": 2}
    saver.next()
    assert saver.state()["playing"] == {"at": 2, "of": 2} and not saver.watch()["ended"]
    saver.next()
    assert saver.state()["playing"] is None and saver.watch()["ended"]

    saver.play([first, second])
    saver.stop_playing()
    assert not any(slide.picked for slide in saver._queue)


def test_a_whole_video_goes_on_where_the_television_says(saver, monkeypatch, tmp_path) -> None:
    video = dataclasses.replace(saver._photo(1), duration=3600.0, whole=True)
    monkeypatch.setattr(saver, "_photo", lambda photo, whole=False: video)
    film = tmp_path / "film.mp4"
    monkeypatch.setattr(saver._media, "film", lambda item, going: film)
    assert saver._load(video) and saver.film_path(1) == film
    saver.play([1])
    saver._ready.add(video.copy)
    slide = saver.watch()["slide"]
    assert slide["photos"][0]["whole"]
    assert saver.watch()["left"] > 3590
    saver.reached(1, 1800.0)
    assert 1700 < saver.watch()["left"] < 1820


def test_brings_everything_from_the_folder_used_before(installed, before) -> None:
    data = before / "data"
    was = {path: path.read_bytes() for path in data.rglob("*") if path.suffix in (".db", ".onnx")}
    assert (data / "faces.db-wal").stat().st_size  # the last changes are not in the file yet
    assert move.find_folder() == before
    move.bring(before)

    con = db.connect(config.DB_PATH)
    move.finish(con)
    old = db.connect(data / "faces.db")
    for table in ("people", "photos", "files", "faces", "folders", "settings"):
        everything = f"SELECT * FROM {table} ORDER BY 1"
        assert con.execute(everything).fetchall() == old.execute(everything).fetchall()
    assert db.library(con) == ""  # it goes on with the same small copies
    first = con.execute("SELECT MAX(id) FROM photos").fetchone()[0]
    assert add_photo(con, "new.jpg") > first + 1000  # and never writes on those of the folder
    old.close()
    con.close()
    assert {path: path.read_bytes() for path in was} == was
    assert [path.name for path in config.MODELS_DIR.iterdir()] == ["one.onnx"]
    assert not (config.DATA_DIR / move.BROUGHT).exists()


def test_what_is_brought_never_replaces_what_is_there(installed, before) -> None:
    move.bring(before)
    con = db.connect(config.DB_PATH)
    db.person_id(con, "Ben", create=True)
    con.commit()
    move.finish(con)
    assert [name for (name,) in con.execute("SELECT name FROM people")] == ["Ben"]
    con.close()


def test_only_brings_from_a_folder_with_photos(installed, tmp_path) -> None:
    db.connect(tmp_path / "empty" / "data" / "faces.db").close()
    broken = tmp_path / "broken" / "data" / "faces.db"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"not a database" * 100)
    for folder in ("nothing", "empty", "broken"):
        with pytest.raises(ValueError):
            move.bring(tmp_path / folder)
    assert not list(config.DATA_DIR.glob("*.db"))
    assert move.find_folder() is None


def test_the_one_that_opens_by_itself_is_found_and_becomes_the_installed(
    installed, before, tmp_path, monkeypatch
) -> None:
    elsewhere = tmp_path / "disco de fotos" / "Programa"
    shutil.copytree(before, elsewhere)
    startup._file().parent.mkdir(parents=True)
    monkeypatch.setattr(startup, "ROOT", elsewhere)
    startup.set_on("window")
    monkeypatch.setattr(startup, "ROOT", installed)
    assert move.find_folder() == elsewhere
    move.bring(elsewhere)
    con = db.connect(config.DB_PATH)
    move.finish(con)
    con.close()
    assert startup.folder() == installed


def test_the_interface_loads_on_its_own() -> None:
    """The other tests load the modules in another order, which hides those that need each other."""
    subprocess.run([sys.executable, "-c", "import facefinder.app"], check=True)


def test_the_program_is_only_open_once(installed, monkeypatch) -> None:
    monkeypatch.setattr(move, "LEAVING", 0)
    lock = move.only_one(0)
    with pytest.raises(move.AlreadyOpenError):
        move.only_one(0)
    lock.close()
    move.only_one(0).close()


def test_notices_an_older_version_that_is_open(installed, saver, monkeypatch) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(config, "FROZEN", True)
    move.only_one(port).close()
    network = Network(saver, saver._media, None, port)
    network.set(True)
    end = time.monotonic() + 10
    while not network._answers() and time.monotonic() < end:
        time.sleep(0.05)
    with pytest.raises(move.AlreadyOpenError):
        move.only_one(port)
    network.set(False)


def test_stops_when_the_television_leaves_and_goes_on_when_it_is_back(saver, monkeypatch) -> None:
    wait_for_photos(saver)
    assert saver.watch(only_look=True)["paused"]  # there has not been any yet
    assert not saver.watch()["paused"]
    saver._watched -= WATCHING + 1
    assert saver.watch(only_look=True)["paused"]
    saver.pause(False)  # by hand, to go on in the other screens
    assert not saver.watch(only_look=True)["paused"]
    saver.pause(True)
    assert not saver.watch()["paused"]
    saver.pause(True)  # with the remote
    for away, paused in ((WATCHING + 1, True), (3600, False)):  # the network, or another day
        saver._watched -= away
        saver.watch(only_look=True)
        assert saver.watch()["paused"] == paused


def test_going_back_to_a_video_plays_it_whole(saver, monkeypatch, tmp_path) -> None:
    video = SaverPhoto(1, frozenset(), 2010, "2010", "", "", duration=300.0)
    monkeypatch.setattr(saver._media, "film", lambda item, going: tmp_path / "film.mp4")
    wait_for_photos(saver)
    saver.watch()
    saver._past.append(Slide((video,)))
    saver.previous()
    assert saver.watch()["slide"]["photos"][0]["whole"] and saver._gone == 0


def test_tells_how_much_of_the_models_is_missing(tmp_path, monkeypatch) -> None:
    fetcher = Fetcher(tmp_path)
    assert fetcher.share == 0 and "0 %" in fetcher.text
    monkeypatch.setitem(fetch.arrived, engine.ARCHIVE, 0.5)
    assert 0.1 < fetcher.share < 0.2
    for kept, *_ in fetch.FILES:
        (tmp_path / kept).touch()
    assert Fetcher(tmp_path).ended and Fetcher(tmp_path).text == ""


def test_another_computer_sees_the_photos_only_if_it_is_let(saver, monkeypatch, tmp_path) -> None:
    wait_for_photos(saver)
    saver.turn_on(True)
    saver.settings.key = "secret"
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    theirs, ours = tmp_path / "theirs.db", tmp_path / "ours.db"
    for database, name in ((theirs, "Salon"), (ours, "Portatil")):
        con = db.connect(database)
        nearby.set_computer_name(con, name)
        con.close()
    doors = Doors(theirs)
    text = TextSearch(Path())
    server = uvicorn.Server(
        uvicorn.Config(
            network_app(saver, saver._media, text, doors), "127.0.0.1", port, log_config=None
        )
    )
    threading.Thread(target=server.run, daemon=True).start()
    monkeypatch.setattr(nearby, "find_televisions", lambda address, port: ["127.0.0.1"])
    others = Nearby(ours, port)
    time.sleep(0.5)
    assert others.look("") == []  # with the same id, it is itself in its other address
    con = db.connect(ours)
    with con:
        con.execute("INSERT INTO settings VALUES ('library', 'another')")
    con.close()
    end = time.monotonic() + 10
    while not (found := others.look("")) and time.monotonic() < end:
        time.sleep(0.05)
    assert [one.name for one in found] == ["Salon"]
    app = FastAPI()
    app.include_router(others.window())
    client = TestClient(app)
    place = f"/pantalla/{found[0].id}/"
    assert client.get(place).status_code == 404
    for allowed in (False, True):
        answers = []
        asking = threading.Thread(target=lambda out=answers: out.append(others.join(found[0])))
        asking.start()
        while not (waiting := doors.waiting()):
            time.sleep(0.02)
        assert waiting[1].name == "Portatil"
        doors.answer(waiting[0], allowed)
        asking.join(10)
        assert answers == ([""] if allowed else [None])
    assert "<title>" in client.get(place).text
    assert client.get(place + "tv/state").json()["slide"] is None  # until there is a television
    saver.watch()
    assert client.get(place + "tv/state").json()["slide"]
    assert client.get(place + "saver/next").status_code in (404, 405)
    assert client.post(place + "saver/next").status_code == 403
    server.should_exit = True


def test_goes_on_with_the_photo_that_was_there_when_it_was_closed(saver) -> None:
    wait_for_photos(saver)
    for _ in range(3):
        saver.watch()
        saver.next()
    shown = [photo["id"] for photo in saver.watch()["slide"]["photos"]]
    again = Saver(saver.database, saver._media)
    again.turn_on(True)
    end = time.monotonic() + 10
    while not (slide := again.watch(only_look=True)["slide"]) and time.monotonic() < end:
        time.sleep(0.02)
    again.settings.on = False
    assert [photo["id"] for photo in slide["photos"]] == shown


def test_the_question_for_an_assistant_tells_nothing_private() -> None:
    log = "Traceback\nsqlite3.OperationalError: disk C:\\Users\\ana\nKeyError: 'Ana'\n"
    text = question(log)
    assert "KeyError" in text and "ana" not in text.lower().replace("ventana", "")


def test_without_guests_any_good_photo_may_come_if_it_is_chosen(con, saver) -> None:
    landscape = add_photo(con, "sea.jpg")
    con.execute("UPDATE photos SET hash = randomblob(32) WHERE id = ?", (landscape,))
    con.commit()
    ana, _ = saver.people()
    saver.settings.family = [ana]
    assert landscape not in load_photos(con, [ana])
    assert landscape in load_photos(con, [ana], anyone=True)
    assert saver.people() == [ana]
    saver.change(everything=True)
    assert len(saver.people()) == 2
    saver.show_people([ana])  # with guests, only their photos
    assert saver.people() == [ana]
    saver.show_people([])
    photos = load_photos(con, saver.people(), anyone=True)
    chooser = Chooser(photos, saver.people(), {}, everyone=True)
    came = {photo.id for _ in range(20) for photo in chooser.choose().photos}
    assert landscape in came


def test_leaves_out_the_blurred_and_the_dark(tmp_path) -> None:
    noise = np.random.default_rng(0).integers(0, 255, (320, 320, 3), np.uint8)
    pictures = {"good": noise, "blurred": cv2.GaussianBlur(noise, (0, 0), 9), "dark": noise // 20}
    for name, picture in pictures.items():
        cv2.imwrite(str(tmp_path / f"{name}.jpg"), picture)
    assert [name for name in pictures if is_sharp(tmp_path / f"{name}.jpg")] == ["good"]


def test_orders_the_photos_by_date() -> None:
    def photo(item: int, year: int | None, taken: str | None) -> db.Photo:
        return db.Photo(item, "", "", year, taken, None, 0, None, None, None, None)

    photos = [
        photo(1, 2010, "2010-03-01"), photo(2, None, None), photo(3, 2012, "2012"),
        photo(4, 2012, "2012-08-01"), photo(5, 2012, "2012-01-01"),
    ]  # fmt: skip
    ids = {order: [p.id for p in Search([], order=order).sort(photos)]
           for order in ("", "antiguas", "nuevas")}  # fmt: skip
    assert ids == {"": [4, 5, 3, 1, 2], "antiguas": [1, 5, 4, 3, 2], "nuevas": [5, 4, 3, 2, 1]}
    assert [month_of(p) for p in photos[:4]] == ["Marzo de 2010", "", "2012", "Agosto de 2012"]


def test_waits_for_the_installer_of_a_new_version(tmp_path, monkeypatch) -> None:
    release = json.dumps({"tag_name": "v9.0.0", "assets": []}).encode()
    monkeypatch.setattr(
        "facefinder.update.urllib.request.urlopen", lambda url, timeout: io.BytesIO(release)
    )
    updater = update.Updater(tmp_path)
    updater.start()
    end = time.monotonic() + 5
    while updater.looking or not updater.soon:
        assert time.monotonic() < end
        time.sleep(0.01)
    assert updater.soon == "9.0.0" and not updater.failed and not updater.ready


def test_a_problem_while_closing_is_not_told_as_one_while_opening(monkeypatch) -> None:
    told = []
    monkeypatch.setattr(app_module.move, "only_one", lambda port: None)
    monkeypatch.setattr(app_module.log, "exception", told.append)

    def fail(opened: bool) -> None:
        app_module.app.state.opened = opened
        raise RuntimeError("closed")

    monkeypatch.setattr(app_module.sys, "platform", "linux")
    monkeypatch.setattr(app_module, "_launch", lambda *_: fail(True))
    app_module.launch()
    assert not told
    monkeypatch.setattr(app_module, "_launch", lambda *_: fail(False))
    with pytest.raises(RuntimeError):
        app_module.launch()
    assert told


def test_forgets_only_what_was_seen_since_a_moment(con, saver) -> None:
    now = time.time()
    con.execute("INSERT INTO shown VALUES (900, ?), (901, ?)", (now - 7200, now - 60))
    con.commit()
    saver.forget_since(now - 3600)
    left = [r[0] for r in con.execute("SELECT photo_id FROM shown WHERE photo_id >= 900")]
    assert left == [900]
    with pytest.raises(ValueError):
        saver.forget_since(now + 3600)


def test_joining_two_people_keeps_the_place_of_the_one_who_goes(con, saver):
    with con:
        con.execute("INSERT INTO people(name) VALUES ('Eva')")
    ana, ben, eva = (db.person_id(con, name) for name in ("Ana", "Ben", "Eva"))

    def cousins():
        return next((f.people for f in families._saved(con) if f.name == "Primos"), [])

    families.save_family(con, "", families.Family("Primos", [ana]))
    for usual, joined in (([ana], [ben]), ([ana, ben], [ben])):
        saver.settings.family = usual  # as before version 1.36, when they were two lists
        saver._save()
        change = people.merge(con, ana, ben)
        assert saver.state()["family"] == joined and cousins() == [ben]
        people.undo(con, change)
        assert set(saver.state()["family"]) == set(usual) and cousins() == [ana]
    # The one who stays has a family already
    saver.settings.family = []
    saver._save()
    families.save_family(con, "", families.Family("Amigos", [ben, eva]))
    change = people.merge(con, ana, ben)
    assert cousins() == []
    people.undo(con, change)
    assert cousins() == [ana]


@pytest.mark.parametrize("damaged", ["", "null", '{"on": true, "fam', "[1]", '{"family": "x"}'])
def test_a_damaged_setting_does_not_stop_the_program(con, saver, damaged):
    with con:
        for key in ("saver", "families", "not_trips"):
            con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, damaged))
        place = '{"photos": [1], "at": null}'
        con.execute("INSERT OR REPLACE INTO settings VALUES ('now', ?)", (place,))
    assert families.list_families(con) == []
    opened = Saver(saver.database, saver._media)
    assert opened.state()["family"] == [] and opened.list_trips() == []


def test_the_photos_go_on_if_the_clock_is_put_back(saver, monkeypatch):
    wait_for_photos(saver)
    first = saver.watch()["slide"]
    now = time.time()
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now - 7200)
    assert saver.watch()["left"] <= saver.settings.seconds
    monkeypatch.setattr("facefinder.saver.time.time", lambda: now - 7200 + 61)
    assert saver.watch()["slide"] != first


@pytest.fixture
def worker(con, photos, tmp_path, monkeypatch):
    """What goes through the photos, with false networks."""
    from facefinder import processing

    add_folder(con, photos)
    scan_folders(con)
    monkeypatch.setattr(processing, "Engine", lambda models: FakeEngine())
    monkeypatch.setattr(processing, "Looker", lambda models: FakeLooker())
    media = Media(tmp_path / "faces.db", tmp_path / "cache")
    return processing.Processor(tmp_path / "faces.db", tmp_path, media)


def test_what_was_left_waits_for_its_disk(worker, photos, tmp_path):
    away = photos.rename(tmp_path / "unplugged")
    worker.start()
    worker.wait()
    assert worker.counts[db.PENDING] == 3 and worker.finished_runs == 1
    worker.check_folder()  # the program is opened again: it is not worth starting
    worker.wait()
    assert worker.finished_runs == 1
    away.rename(photos)
    worker.look_again()
    worker.wait()
    assert worker.counts[db.PENDING] == 0


def test_a_pause_lasts_even_if_a_disk_comes_back(worker, photos, tmp_path, monkeypatch):
    from facefinder import processing

    def pause(*args, **kwargs):
        worker.stop()
        return iter(())

    away = photos.rename(tmp_path / "unplugged")
    monkeypatch.setattr(processing, "index_photos", pause)
    worker.start()
    worker.wait()
    monkeypatch.setattr(processing, "index_photos", index_photos)
    away.rename(photos)
    worker.look_again()
    worker.wait()
    assert worker.counts[db.PENDING] == 3


def test_a_disk_that_comes_back_while_it_works_is_not_forgotten(worker, monkeypatch):
    from facefinder import processing

    def go_on(*args, **kwargs):  # it does nothing the first time, as if nothing could be read
        monkeypatch.setattr(processing, "index_photos", index_photos)
        worker.look_again()
        return iter(())

    monkeypatch.setattr(processing, "index_photos", go_on)
    worker.start()
    worker.wait()
    assert worker.counts[db.PENDING] == 0 and worker.finished_runs == 2


def test_the_television_keeps_its_copies_with_the_disk_unplugged(saver):
    usual = saver.usual_photos()
    saver._lost = {photo.id for photo in usual}
    assert usual and saver.usual_photos() == usual


def test_a_choice_is_not_lost_because_two_people_are_joined(con, saver):
    ana, ben = saver.people()
    saver.set_usual([ana])
    people.merge(con, ana, ben)
    saver.set_usual([])
    assert saver.state()["family"] == []


def test_without_internet_the_places_are_still_found(con, tmp_path, monkeypatch):
    photo = add_photo(con, "a.jpg")
    con.execute("UPDATE photos SET place = 'Roma, Lacio, Italia' WHERE id = ?", (photo,))
    other = add_photo(con, "b.jpg")
    con.execute("INSERT INTO looks VALUES (?, NULL, ?)", (other, db.to_blob(unit(1))))
    con.commit()
    text = TextSearch(tmp_path)
    tried = []

    def fail():
        tried.append(1)
        raise OSError("no internet")

    monkeypatch.setattr(text, "prepare", fail)
    monkeypatch.setattr(text, "_load", lambda con: (np.array([other]), [None], None))
    everything = db.all_photos(con)
    assert [p.id for g in text.find(con, "roma", everything) for p in g.photos] == [photo]
    assert text.find(con, "nieve", everything) == [] == text.find(con, "tarta", everything)
    assert len(tried) == 1


def test_a_date_that_has_not_come_yet_is_not_one():
    assert dates.parse("1/2/2005") == "2005-02-01" and dates.parse("1/2/2099") is None


def test_going_back_the_guests_do_not_see_the_family(saver) -> None:
    ana, ben = saver.people()
    wait_for_photos(saver)
    saver.watch()
    for _ in range(5):
        saver.next()
    saver.settings.family = [ben]
    saver.show_people([ana])
    for _ in range(8):
        before = saver._current
        saver.previous()
        shown = saver._current
        assert shown is before or all(ana in photo.who for photo in shown.photos)


def test_the_other_screens_do_not_get_faces(saver) -> None:
    saver.settings.key = "secret"
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    wait_for_photos(saver)
    photo = saver.watch()["slide"]["photos"][0]["id"]
    place = f"/pantalla/{saver.settings.screen_key}/media"
    assert client.get(f"{place}/face/{photo}").status_code == 404


def test_who_tries_many_pins_does_not_stop_the_rest(saver, monkeypatch) -> None:
    waits, tried = [], []
    saver.settings.key = "secret"
    saver.set_pin("4821")
    client = TestClient(network_app(saver, saver._media, TextSearch(Path())))
    place = f"/ajustes/{saver.settings.phone_key}/pin"

    def sleep(seconds):  # somebody else tries meanwhile
        waits.append(seconds)
        if len(waits) == 1:
            tried.append(client.post(place, json={"value": "2"}).status_code)

    monkeypatch.setattr("facefinder.explore.time", SimpleNamespace(sleep=sleep, time=time.time))
    for _ in range(10):
        assert client.post(place, json={"value": "3"}).status_code == 403
    assert tried == [429] and waits[0] == 1 and waits[-1] == 10
    assert client.post(place, json={"value": "4821"}).status_code == 200


def test_an_installer_that_is_gone_is_looked_for_again(tmp_path, monkeypatch) -> None:
    updater = update.Updater(tmp_path)
    updater.ready = "9.9", tmp_path / "gone.exe"
    started = []
    monkeypatch.setattr(updater, "start", lambda: started.append(1))
    updater.install(lambda: pytest.fail("it closes and nothing opens"))
    assert started and updater.ready is None


def test_a_visit_counts_from_a_while_before(saver) -> None:
    saver.settings.on, now = True, time.time()
    assert not saver.has_visit(3600)
    saver.settings.guests, saver.settings.since = [1], now + 1800
    saver.settings.until = now + 7200
    assert saver.has_visit(3600) and not saver.has_visit()


def test_it_does_not_update_by_itself_with_guests_nor_before_they_come(saver) -> None:
    now = time.time()
    assert not saver.is_wanted
    saver.settings.guests, saver.settings.since = [1], now + 20 * 3600
    saver.settings.until = now + 23 * 3600
    assert saver.is_wanted  # they come tomorrow
    saver.settings.since = now - 60
    assert saver.is_wanted  # they are here
    saver.settings.until = now - 1
    assert not saver.is_wanted  # they have gone
    saver.hear("a")
    saver.watch(television="a")
    assert saver.is_wanted


def test_reads_dates_with_the_name_of_the_month():
    assert dates.parse("5 de mayo de 1980") == "1980-05-05"
    assert dates.parse("Mayo de 1980") == "1980-05" and dates.parse("de mayo") is None


def test_a_photo_taken_out_can_be_found_again(saver):
    saver.reject(3)
    assert saver.state()["unwanted"] == [3]
    saver.reject(3, unwanted=False)
    assert saver.state()["unwanted"] == []


def test_with_few_photos_none_comes_twice_in_a_row(saver):
    wait_for_photos(saver)
    with saver._lock:
        for _ in range(20):
            saver._queue.clear()
            saver._plan()
            shown = [[photo.id for photo in slide.photos] for slide in saver._queue]
            assert all(one != other for one, other in zip(shown, shown[1:], strict=False))


def test_new_folders_are_checked_with_the_others(tmp_path):
    photos, inside = tmp_path / "photos", tmp_path / "photos" / "2010"
    inside.mkdir(parents=True)
    assert check_new(photos, [tmp_path / "other"]) == photos.resolve()
    with pytest.raises(ValueError, match="ya están"):
        check_new(inside, [photos.resolve()])
    with pytest.raises(ValueError, match="Dentro está"):
        check_new(photos, [inside.resolve()])
    with pytest.raises(ValueError, match="No se encuentra"):
        check_new(tmp_path / "gone", [])


def test_photos_can_be_seen_before_they_are_processed(tmp_path):
    from facefinder.folders import add_folder
    from facefinder.index import scan_folders

    root = tmp_path / "fotos"
    (root / "2019").mkdir(parents=True)
    for name in ("2019/IMG_20190712_1.jpg", "suelta.jpg", "clip.mp4"):
        (root / name).write_bytes(b"x")
    con = db.connect(tmp_path / "faces.db")
    add_folder(con, root)
    scan_folders(con)
    assert db.all_photos(con) == []
    seen = db.all_photos(con, waiting=True)  # but not the videos
    assert [(p.path, p.taken) for p in seen] == [
        ("2019/IMG_20190712_1.jpg", "2019-07-12"),
        ("suelta.jpg", None),
    ]
