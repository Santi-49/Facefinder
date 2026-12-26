"""Opening the program twice, and looking for new versions."""

import http.client
import io
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import FastAPI

from facefinder import app as app_module
from facefinder import folders, move, update


@pytest.fixture
def answering(installed):
    """Serve what another open program would answer."""
    servers = []

    def serve(comes: bool) -> str:
        api = FastAPI()
        api.post("/facefinder/ven")(lambda: comes)
        server = uvicorn.Server(uvicorn.Config(api, "127.0.0.1", 0, log_config=None))
        threading.Thread(target=server.run, daemon=True).start()
        servers.append(server)
        while not server.started:
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        move.only_one(0).close()
        move.tell_where(port)
        return f"http://127.0.0.1:{port}"

    yield serve
    for server in servers:
        server.should_exit = True


def test_opening_it_again_brings_the_open_one_to_the_front(answering, monkeypatch) -> None:
    opened, launched = [], []
    monkeypatch.setattr(app_module.webbrowser, "open", opened.append)
    monkeypatch.setattr(app_module, "_launch", lambda native: launched.append(1))
    answering(True)
    app_module.launch()
    assert not opened and not launched
    address = answering(False)  # that one is in the browser
    app_module.launch()
    assert opened == [address] and not launched


def test_says_it_is_open_without_a_traceback_if_it_does_not_answer(
    installed, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(move, "LEAVING", 0)
    lock = move.only_one(0)
    monkeypatch.setattr(app_module.sys, "platform", "linux")
    for port in ("", "1", "no", "99999999"):
        (move.config.CACHE_DIR / move.DOOR).write_text(port)
        app_module.launch()
        assert "ya está abierto" in capsys.readouterr().out
    lock.close()


def test_the_window_comes_back_as_large_as_it_was(monkeypatch) -> None:
    done, told = [], {}
    window = SimpleNamespace(
        maximize=lambda: done.append("maximize"),
        restore=lambda: done.append("restore"),
        show=lambda: done.append("show"),
        set_always_on_top=lambda on: done.append(on),
    )
    routes = {}
    app = SimpleNamespace(
        native=SimpleNamespace(main_window=window, on=told.__setitem__),
        post=lambda path: lambda function: routes.setdefault(path, function),
    )
    monkeypatch.setattr(app_module, "app", app)
    app_module.build_door(SimpleNamespace(own_bar=False))
    come = routes["/facefinder/ven"]
    assert come() and done == ["restore", "show", True, False]
    told["maximized"]()
    assert come() and done[4] == "maximize"
    app.native.main_window = None
    assert come() is False


@pytest.fixture
def updater(tmp_path, monkeypatch):
    """An updater whose internet is what the test puts in 'net'."""
    monkeypatch.setattr(update, "SOON", (0.02,))
    made = update.Updater(tmp_path)
    made.net = [OSError("no internet")]

    def urlopen(url, timeout):
        answer = made.net[0]
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(update.urllib.request, "urlopen", urlopen)
    yield made
    made.net[0] = json.dumps({"tag_name": "v0.0.1", "assets": []}).encode()
    made.look()


def until(updater, text) -> None:
    end = time.monotonic() + 5
    while not re.search(text, updater.text):
        assert time.monotonic() < end, updater.text
        time.sleep(0.002)


def test_always_says_what_happens_while_looking_for_a_new_version(updater) -> None:
    assert updater.text == "Buscando una versión nueva…"  # from the beginning
    updater.start()
    until(updater, "No se ha podido comprobar")
    for strange in (http.client.IncompleteRead(b""), b"{}", b"[]", b"<html>"):
        updater.net[0] = strange
        time.sleep(0.05)
        until(updater, "No se ha podido comprobar")
    updater.net[0] = json.dumps({"tag_name": "v99.0.0", "assets": []}).encode()
    until(updater, "La 99.0.0 se está preparando")  # it tries again by itself, soon
    updater.net[0] = json.dumps({"tag_name": "v0.0.1", "assets": []}).encode()
    until(updater, r"Es la última versión. Comprobado hoy a las \d\d:\d\d\.")
    updater.net[0] = OSError("gone")
    updater.look()
    until(updater, r"No se ha podido.* La última vez, hoy a las \d\d:\d\d\.")
    updater.coming = ("99.0.0", 0.42)
    assert updater.text == "Descargando la 99.0.0, 42 %."
    updater.coming = None


def test_says_the_day_of_the_last_look() -> None:
    now = time.time()
    assert update._moment(now).startswith("hoy")
    assert update._moment(now - 24 * 3600).startswith("ayer")
    assert re.match(r"el \d+/\d+ a las", update._moment(now - 72 * 3600))


def test_it_says_that_the_disk_of_the_photos_is_not_there(saver, tmp_path):
    here, gone = tmp_path / "here", tmp_path / "gone"
    here.mkdir()
    assert folders.find_absent([here, gone]) == [gone]
    assert not saver.state()["absent"]
    saver.absent = True
    assert saver.state()["absent"] and saver.watch()["absent"]


def test_it_updates_alone_only_when_nobody_uses_it(tmp_path, monkeypatch):
    from facefinder import update

    now = [10000.0]
    monkeypatch.setattr(update.time, "monotonic", lambda: now[0])
    updater = update.Updater(tmp_path)
    now[0] += update.QUIET + 1
    assert not updater.may_install(False)  # there is nothing new
    updater.ready = ("9.9.9", tmp_path / "setup.exe")
    assert not updater.may_install(True)  # it is processing, or on the television
    assert not updater.may_install(False)  # it has just ended
    now[0] += 61
    assert updater.may_install(False)
    updater.used_at = now[0]
    assert not updater.may_install(False)


def test_the_page_that_explains_everything_names_things_that_exist():
    """What goes in quotes has to be called that way on the screen."""
    import re

    from facefinder import about

    source = "".join(
        path.read_text("utf-8")
        for path in Path(about.__file__).parent.rglob("*")
        if path.suffix in (".py", ".js", ".html") and path.name != "about.py"
    )
    text = " ".join(line for _, lines in about.PARTS for line in lines)
    invented = {"nieve", "perro", "Primos", "Amigos"}
    for name in set(re.findall("«(.*?)»", text)) - invented:
        assert name in source, name
