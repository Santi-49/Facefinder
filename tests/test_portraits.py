"""The face that represents somebody: whole, and where they look well."""

import threading
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from conftest import add_face, unit

from facefinder import db
from facefinder.media import Media, face_crop
from facefinder.portraits import cut_share, rate_faces, sharpness

PHOTO = np.random.default_rng(1).integers(0, 255, (400, 400, 3), np.uint8)


def read(data):
    return cv2.imdecode(np.frombuffer(data, np.uint8), 1)


@pytest.mark.parametrize(
    "box, least, most",
    [
        ((150, 150, 100, 100), 0, 0),
        ((300, 150, 100, 100), 0.1, 0.2),  # at the right
        ((150, -30, 100, 100), 0.3, 0.5),  # at the top
        ((900, 900, 100, 100), 1, 1),
    ],
)
def test_sees_the_faces_that_reach_the_edge_of_the_photo(box, least, most):
    assert least <= cut_share(read(face_crop(PHOTO, box))) <= most


def test_a_blurred_face_is_worse():
    face = cv2.GaussianBlur(PHOTO[:112, :112], (0, 0), 1)
    assert sharpness(face) > sharpness(cv2.GaussianBlur(face, (0, 0), 5)) == 0


@pytest.fixture
def ana(con, tmp_path):
    """Somebody with a few faces, and what chooses among them."""
    person = db.person_id(con, "Ana", create=True)
    media = Media(tmp_path / "faces.db", tmp_path / "cache")
    charms = {}

    def add(name, box, year=2020, quality=22.0, charm=0.0):
        face = add_face(con, name, unit(1), person, "auto", year)
        con.execute("UPDATE faces SET w = 120, quality = ? WHERE id = ?", (quality, face))
        con.commit()
        # Each one with its own brightness, to know which one is being rated
        level = 20 * (len(charms) + 1)
        charms[level] = charm
        media.save("face", face, face_crop(np.full((400, 400, 3), level, np.uint8), box))
        return face

    def rate(image):
        level = int(np.median(image[90:110, 90:110]))
        return charms[min(charms, key=lambda one: abs(one - level))]

    def choose():
        rate_faces(con, media, lambda: SimpleNamespace(rate=rate), threading.Event())
        db.choose_covers(con)
        return con.execute("SELECT cover_id FROM people WHERE id = ?", (person,)).fetchone()[0]

    return SimpleNamespace(add=add, choose=choose, id=person)


WHOLE, CUT = (150, 150, 100, 100), (300, 150, 100, 100)


def test_a_cut_face_is_only_chosen_if_there_is_no_other(con, ana):
    cut = ana.add("cut.jpg", CUT, quality=26, charm=1)
    assert ana.choose() == cut
    whole = ana.add("whole.jpg", WHOLE, year=2010, quality=19)
    assert ana.choose() == whole
    assert db.portraits(con, ana.id, 9) == [cut, whole]  # by year
    assert ana.add("other.jpg", WHOLE, quality=19) == db.portraits(con, ana.id, 9)[0]


def test_a_smile_wins_unless_the_face_is_not_clear(ana):
    ana.add("serious.jpg", WHOLE, quality=24)
    ana.add("unclear.jpg", WHOLE, quality=14, charm=1)
    smiling = ana.add("smiling.jpg", WHOLE, quality=22, charm=0.9)
    assert ana.choose() == smiling


def test_looks_further_when_the_best_ones_are_cut(ana, monkeypatch):
    monkeypatch.setattr(db, "BEST", 2)
    for i in range(4):
        ana.add(f"cut{i}.jpg", CUT, quality=26)
    whole = ana.add("whole.jpg", WHOLE, quality=18)
    assert ana.choose() == whole


def test_a_photo_that_changes_is_rated_again(con, index):
    from facefinder.processing import Judge

    index()
    con.execute("UPDATE faces SET person_id = ?", (db.person_id(con, "Ana", create=True),))
    con.commit()
    rate_faces(con, index.media, lambda: Judge(None), threading.Event())
    assert con.execute("SELECT COUNT(*) FROM ratings").fetchone()[0] == 2
    assert not db.unrated_faces(con)
    con.execute("UPDATE files SET state = ?, mtime = 0", (db.PENDING,))
    con.execute("UPDATE photos SET hash = NULL")
    con.commit()
    index()
    assert con.execute("SELECT COUNT(*) FROM ratings").fetchone()[0] == 0
