"""Check the log, the times of opening, and that the report tells nothing of the family."""

import json
import logging
import threading
import time
import zipfile

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from facefinder import journal, report, starts

LOG = r"""2026-12-28 10:00:00,123 WARNING facefinder.index: Skipped E:\Fotos y vídeos\Clara Pons\Boda de Clara.JPG: cannot identify image
2026-12-28 10:00:01,123 WARNING facefinder.index: Skipped Cumple de la tía Pili 2019.heic: broken
2026-12-28 10:00:01,200 WARNING facefinder.pack: Skipped \\Laptop-abc\fotos e imagenes\Verano: no answer
2026-12-28 10:00:02,123 INFO facefinder.app: The television is now 192.168.1.35
2026-12-28 10:00:02,124 INFO facefinder.app: Asked to 192.168.1.35 and 192.168.1.34, aa:bb:cc:dd:ee:0f
2026-12-28 10:00:03,123 ERROR facefinder.saver: The screensaver could not prepare a photo
Traceback (most recent call last):
  File "C:\Users\clarapons\AppData\Local\Programs\Facefinder\_internal\facefinder\saver.py", line 2690, in _prepare
FileNotFoundError: [WinError 3] No such file: 'E:\\Fotos y vídeos\\Clara Pons\\DSC_1.jpg'
KeyError: 'Clara'
Seen at http://127.0.0.1:8123/k3Jx9_mQ72hhPz0Lw4/tv by clara@example.com, El portátil de Clara
"""  # noqa: E501
PRIVATE = ("clara", "pons", "boda", "pili", "laptop", "192.168", "aa:bb", "k3jx9", "verano",
           "example.com", "portátil", "e:\\")  # fmt: skip


@pytest.fixture
def quiet():
    """Leave the logging as it was."""
    root, hooks = logging.getLogger(), threading.excepthook
    handlers, level = root.handlers[:], root.level
    yield
    for one in root.handlers:
        if one not in handlers:
            one.close()
    root.handlers, threading.excepthook = handlers, hooks
    root.setLevel(level)


def _family(con) -> None:
    with con:
        con.execute("INSERT INTO people (name) VALUES ('Clara Pons')")
        con.execute(r"INSERT INTO folders (path) VALUES ('E:\Fotos y vídeos')")
        con.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", [
            ("computer", "El portátil de Clara"),
            ("secret", "12345678901234567890"),
            ("saver", json.dumps({"on": True, "seconds": 12, "pin": "4321", "key": "k3Jx9_mQ72"})),
            ("trip_names", json.dumps({"clara": "Boda"})),
            ("stays", 1),
            ("house", "Los Pons"),
        ])  # fmt: skip


def test_the_report_tells_what_failed_and_nothing_of_the_family(con, tmp_path):
    _family(con)
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / journal.NAME).write_text(LOG, "utf-8")
    start = starts.Start(cache, "1.45.0")
    for step in starts.STEPS:
        start.reach(step)
    path = report.build(tmp_path / "faces.db", cache, tmp_path / "out", "1.45.0")
    with zipfile.ZipFile(path) as pack:
        texts = {name: pack.read(name).decode("utf-8-sig") for name in pack.namelist()}
    whole = "\n".join(texts.values()).lower()
    assert not [word for word in PRIVATE if word in whole]
    log = texts[f"registro/{journal.NAME}"]
    assert 'facefinder/saver.py", line 2690' in log
    assert "FileNotFoundError: [WinError 3]" in log
    assert "Skipped [ruta].JPG: cannot identify image" in log
    assert "Skipped [archivo].heic: broken" in log
    assert log.count("[dirección 1]") == 2 and "[dirección 2]" in log
    settings = json.loads(texts["ajustes.json"])
    assert settings["saver"] == {"on": True, "seconds": 12, "pin": "(no se dice)",
                                 "key": "(no se dice)"}  # fmt: skip
    assert settings["secret"] == "(no se dice)" and settings["trip_names"] == "1 datos"
    assert "KeyError (1)" in texts["informe.txt"]
    assert "1.45.0" in texts["arranques.csv"]


def test_a_report_can_be_made_without_a_log(con, tmp_path):
    path = report.build(tmp_path / "faces.db", tmp_path / "none", tmp_path / "out", "1")
    assert "Aún no se ha medido" in zipfile.ZipFile(path).read("informe.txt").decode()


def test_the_log_goes_on_after_opening_again_and_does_not_repeat(tmp_path, quiet):
    log = logging.getLogger("facefinder.test")
    journal.keep(tmp_path)
    log.info("the first time")
    journal.keep(tmp_path)
    for photo in range(50):
        log.warning("Skipped %s", photo)
        log.info("Step %s", photo)
    text = (tmp_path / journal.NAME).read_text("utf-8")
    assert "the first time" in text
    assert text.count("Skipped") == journal.SAME and text.count("Step") == 50


def test_what_fails_in_a_thread_is_written(tmp_path, quiet):
    journal.keep(tmp_path)
    thread = threading.Thread(target=lambda: 1 / 0, name="a thread")
    thread.start()
    thread.join()
    text = (tmp_path / journal.NAME).read_text("utf-8")
    assert "in a thread" in text and "ZeroDivisionError" in text


def test_the_times_of_opening_are_kept_and_say_how_it_ended(tmp_path, caplog):
    first = starts.Start(tmp_path, "1")
    first.reach("ready")
    first.reach("ready")
    starts.Start(tmp_path, "2").close()
    assert "did not close by itself" in caplog.text
    told = starts.read(tmp_path)
    assert [one["closed"] for one in told] == [False, True]
    assert 0 < told[0]["steps"]["ready"] < 36_000
    for _ in range(starts.KEPT + 5):
        starts.Start(tmp_path, "3").close()
    assert len(starts.read(tmp_path)) == starts.KEPT
    (tmp_path / starts.NAME).write_text("broken")
    assert starts.read(tmp_path) == []


def test_the_memory_that_it_uses_is_known():
    assert 10 < journal.memory() < 20_000


def test_the_log_never_grows_more_than_it_should(tmp_path, quiet, monkeypatch):
    monkeypatch.setattr(journal, "LARGEST", 20_000)
    journal.keep(tmp_path)
    log = logging.getLogger("facefinder.test")
    for number in range(5000):
        log.info("Something else happens: %d", number)
    (tmp_path / journal.CRASHES).write_text("x" * 30_000)
    journal.Use(tmp_path / journal.CRASHES).note("in the background")
    files = list(tmp_path.iterdir())
    assert len(files) <= journal.OLDER + 2
    assert sum(file.stat().st_size for file in files) <= 20_000 * (journal.OLDER + 1)


def test_only_what_changes_is_written(caplog):
    caplog.set_level(logging.INFO)
    now = {"Television": "watching", "Guests": 0}
    events = journal.Events(lambda: dict(now))
    for _ in range(10):
        events.note()
    assert len(caplog.records) == 2
    now["Guests"] = 3
    events.note()
    assert len(caplog.records) == 3
    assert "Guests: 3, after 0 s of 0" in caplog.text


def test_an_answer_that_takes_long_is_written(caplog, monkeypatch):
    app = Starlette(routes=[
        Route("/slow/{key}/{rest}", lambda _: time.sleep(0.05) or PlainTextResponse("")),
        Route("/quick", lambda _: PlainTextResponse("")),
    ])  # fmt: skip
    client = TestClient(journal.Slow(app))
    monkeypatch.setattr(journal, "SLOW", 0.04)
    client.get("/slow/a/b")
    client.get("/quick")
    assert "s: /slow/a" in caplog.text and "quick" not in caplog.text
