"""What the tests share: invented faces, a small library and an installed program."""

import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from facefinder import config, db, startup
from facefinder.engine import Face
from facefinder.folders import add_folder
from facefinder.index import index_photos, scan_folders
from facefinder.media import Media
from facefinder.saver import Saver


def unit(seed: int, noise: float = 0.0, noise_seed: int = 0) -> np.ndarray:
    vector = np.random.default_rng(seed).normal(size=512)
    vector /= np.linalg.norm(vector)
    extra = np.random.default_rng(1000 + noise_seed).normal(size=512)
    vector += noise * extra / np.linalg.norm(extra)
    return (vector / np.linalg.norm(vector)).astype(np.float32)


class FakeLooker:
    """Sees colours: the vector of a view is the same for photos equally bright."""

    model = SimpleNamespace(uses_gpu=False, problem="")

    def describe(self, view):
        vector = np.random.default_rng(int(view[0, 0, 0]) // 50).normal(size=768)
        return (vector / np.linalg.norm(vector)).astype(np.float32)


class FakeEngine:
    """Sees one face per photo; its vector depends on the photo's brightness."""

    model = SimpleNamespace(uses_gpu=False, problem="")

    def detect(self, image):
        return [Face((10, 10, 40, 40), image[:1, :1])]

    def embed(self, crops):
        vectors = np.array([unit(int(crop[0, 0, 0]) // 50) for crop in crops])
        return vectors, np.full(len(vectors), 20.0)


class FakeJudge:
    """Likes every face the same."""

    def rate(self, image):
        return 0.5


@pytest.fixture(autouse=True)
def judge(monkeypatch):
    """No test downloads what tells whether somebody smiles."""
    monkeypatch.setattr("facefinder.processing.Judge", lambda models: FakeJudge())


@pytest.fixture
def con(tmp_path):
    connection = db.connect(tmp_path / "faces.db")
    yield connection
    connection.close()


def PNG(colour):
    return cv2.imencode(".png", np.full((60, 60, 3), colour, np.uint8))[1].tobytes()


@pytest.fixture
def photos(tmp_path):
    folder = tmp_path / "fotos por años" / "2012"
    folder.mkdir(parents=True)
    for name, colour in (("a", 0), ("b", 100)):
        (folder / f"{name}.png").write_bytes(PNG(colour))
    (folder / "broken.jpg").write_bytes(b"not a photo")
    return folder.parent


def add_photo(con, path, year=2012, size=0):
    con.execute("INSERT OR IGNORE INTO folders(id, path) VALUES (9, '/nowhere')")
    row = con.execute("SELECT photo_id FROM files WHERE path = ?", (path,)).fetchone()
    if row:
        return row[0]
    photo = con.execute(
        "INSERT INTO photos(year, taken, hash) VALUES (?, ?, ?)", (year, str(year), path.encode())
    ).lastrowid
    con.execute(
        "INSERT INTO files(folder_id, path, size, photo_id, state) VALUES (9, ?, ?, ?, ?)",
        (path, size, photo, db.DONE),
    )
    return photo


def add_face(con, path, vector, person=None, source=None, year=2012):
    return con.execute(
        "INSERT INTO faces(photo_id, embedding, person_id, source) VALUES (?, ?, ?, ?)",
        (add_photo(con, path, year), db.to_blob(vector), person, source),
    ).lastrowid


def person_of(con, face):
    return con.execute("SELECT person_id FROM faces WHERE id = ?", (face,)).fetchone()[0]


@pytest.fixture
def index(con, photos, tmp_path):
    """Look for photos and process them, as the program does."""
    add_folder(con, photos)
    media = Media(tmp_path / "faces.db", tmp_path / "cache")

    def run():
        scan_folders(con)
        return sum(s.files for s in index_photos(con, FakeEngine(), FakeLooker(), media))

    run.media = media
    return run


@pytest.fixture
def family(con):
    """Ana and Ben with five faces each, plus one of Ben's faces filed under Ana."""
    ana, ben = (db.person_id(con, n, create=True) for n in ("Ana", "Ben"))
    for i in range(5):
        add_face(con, f"ana{i}.jpg", unit(1, 0.5, i), ana, "reference")
        add_face(con, f"ben{i}.jpg", unit(2, 0.5, 10 + i), ben, "reference")
    con.commit()
    return ana, ben


@pytest.fixture
def saver(con, tmp_path):
    for i in range(12):
        person = db.person_id(con, "Ana" if i % 2 else "Ben", create=True)
        add_face(con, f"{i}.jpg", unit(1), person, "manual")
    con.commit()
    media = Media(tmp_path / "faces.db", tmp_path / "cache")
    media.get = lambda kind, item, hurry=False: tmp_path / "copy.jpg"
    made = Saver(tmp_path / "faces.db", media)
    made.turn_on(True)
    end = time.monotonic() + 10
    while not any(map(made._is_ready, list(made._queue))) and time.monotonic() < end:
        time.sleep(0.02)
    yield made
    made.turn_on(False)


def wait_for_photos(saver) -> None:
    end = time.monotonic() + 10
    while time.monotonic() < end and (
        sum(saver._is_ready(s) and not s.old for s in list(saver._queue)) < 6
        or saver._first
        and not saver._is_ready(saver._first)  # the one that goes on after opening
    ):
        time.sleep(0.02)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """An installed program that has never been opened, on a computer of its own."""
    root = tmp_path / "home" / "programs" / "Facefinder"
    monkeypatch.setattr(config, "ROOT", root)
    monkeypatch.setattr(config, "DATA_DIR", root / "data")
    monkeypatch.setattr(config, "DB_PATH", root / "data" / "faces.db")
    monkeypatch.setattr(config, "MODELS_DIR", root / "data" / "models")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "home" / "cache")
    monkeypatch.setattr(startup, "ROOT", root)
    monkeypatch.setenv("APPDATA", str(tmp_path / "home" / "roaming"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    return root


@pytest.fixture
def before(tmp_path):
    """The folder where the program was used before. It stays open, as if it were in use."""
    folder = tmp_path / "home" / "Facefinder"
    old = db.connect(folder / "data" / "faces.db")
    add_face(old, "ana.jpg", unit(1), db.person_id(old, "Ana", create=True), "manual")
    old.execute('INSERT INTO settings VALUES (\'saver\', \'{"key": "abc", "pin": "1234"}\')')
    old.execute("INSERT INTO settings VALUES ('tv_ip', '192.0.2.7')")
    old.commit()
    (folder / "data" / "models").mkdir()
    (folder / "data" / "models" / "one.onnx").write_bytes(b"model")
    (folder / "data" / "models" / "half.part").write_bytes(b"mo")
    yield folder
    old.close()
