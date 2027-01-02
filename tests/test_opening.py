"""Opening the program twice, and looking for new versions."""

import http.client
import io
import json
import queue
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import FastAPI

from facefinder import app as app_module
from facefinder import db, folders, move, shell, startup, update, window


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
        (move.config.CACHE_DIR / move.config.DOOR).write_text(port)
        app_module.launch()
        assert "ya está abierto" in capsys.readouterr().out
    lock.close()


def test_the_window_comes_to_the_front_or_opens_again(tmp_path, monkeypatch) -> None:
    done, routes, shut = [], {}, False
    app = SimpleNamespace(
        native=SimpleNamespace(main_window=object(), on=lambda *_: None),
        post=lambda path: lambda function: routes.setdefault(path, function),
    )
    monkeypatch.setattr(app_module, "app", app)
    monkeypatch.setattr(app_module.window, "bring_front", lambda: done.append("front"))
    lib = SimpleNamespace(
        own_bar=False, open_window=lambda: shut, con=db.connect(tmp_path / "a.db")
    )
    app_module.build_door(lib)
    come = routes["/facefinder/ven"]
    assert come() and done == ["front"]
    shut = True  # it was only in the background
    assert come() and done == ["front"]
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


def test_only_one_installer_opens_however_long_it_takes_to_close(tmp_path, monkeypatch):
    opened, left = [], []
    monkeypatch.setattr(update, "_leaving", threading.Event())
    monkeypatch.setattr(update.subprocess, "Popen", lambda order, **_: opened.append(order[-1]))
    setup = tmp_path / "setup.exe"
    setup.touch()
    updater = update.Updater(tmp_path)
    updater.ready = "9.9.9", setup
    for _ in range(3):  # it is looked at every few seconds, also while it is closing
        updater.install(lambda: left.append(1))
    update.restart(lambda: left.append(1))
    assert len(opened) == len(left) == 1 and str(setup) in opened[0]


def test_nothing_that_matters_is_cut_by_an_update(tmp_path):
    from facefinder import update
    from facefinder.shell import Library

    running = SimpleNamespace(running=True, doing="Copiando")
    idle = SimpleNamespace(running=False)
    media = SimpleNamespace(converting=set())
    lib = Library(None, media, idle, tmp_path, tmp_path)
    lib.sending = lambda: ""
    assert lib.doing() == ""
    lib.work = running
    assert lib.doing() == "de procesar tus fotos" and lib.may_be_cut()
    media.converting.add(1)
    assert lib.doing() == "de preparar un vídeo" and not lib.may_be_cut()
    lib.exporting = 1
    assert lib.doing() == "de copiar tus fotos"
    lib.filler = running
    assert lib.doing() == "el disco de la tele"
    lib.copier = running
    assert lib.doing() == "la copia"
    lib.copier, lib.filler, lib.exporting, lib.work = None, None, 0, idle
    media.converting.clear()
    lib.sending = lambda: "Enviando a Ana"
    assert lib.doing() == "de enviar fotos"

    updater, installed = update.Updater(tmp_path), []
    updater.ready, updater.install = ("9.9.9", tmp_path), installed.append
    updater.waits_for = lib.doing
    updater.ask(lib.leave)  # the button, in the middle of it
    assert not installed and updater.at_end
    assert updater.text == "La 9.9.9 se instalará sola cuando acabe de enviar fotos."
    lib.sending = lambda: ""
    updater.ask(lib.leave)
    assert installed


def test_the_corner_tells_all_that_goes_on(tmp_path):
    from facefinder import db
    from facefinder.shell import Library, list_tasks

    pace = SimpleNamespace(left=lambda done, total: 2400)
    work = SimpleNamespace(
        running=False, state="idle", counts={db.DONE: 30, db.PENDING: 70}, seconds_left=60,
        recognised=0.4, synchronised=(10, 40),
    )  # fmt: skip
    lib = Library(None, SimpleNamespace(converting=set()), work, tmp_path, tmp_path)
    lib.sending = lambda: ""
    assert list_tasks(lib) == []
    work.running, work.state = True, "scanning"
    assert list_tasks(lib) == [], "it takes a moment"
    work.state = "indexing"
    assert [task.text for task in list_tasks(lib)] == ["Procesando, 30 %"]
    assert list_tasks(lib)[0].detail == (
        "Procesando tus fotos\n30 %: 30 de 100 fotos y vídeos\nFalta 1 minuto, más o menos"
    )
    lib.copier = SimpleNamespace(running=True, doing="Copiando", done=0, total=200, pace=pace)
    assert [task.text for task in list_tasks(lib)] == ["Procesando, 30 %", "Copia, preparando"]
    lib.copier.done = 100
    first = list_tasks(lib)[1]
    assert (first.text, first.share, first.kind) == ("Copia, 50 %", 0.5, "copy")
    assert first.detail == (
        "Guardando la copia de seguridad\n50 %: 0 MB de 0 MB\nFaltan 40 minutos, más o menos"
    )
    lib.copier.running = False
    lib.filler = SimpleNamespace(running=True, done=1, total=4, pace=pace)
    work.state = "sharing"
    lib.sending = lambda: "Enviando a Ana"
    told = [task.text for task in list_tasks(lib)]
    assert told == ["Sincronizando, faltan 30", "Enviando a Ana", "Disco de la tele, 25 %"]


def test_the_corner_has_a_ring_for_each_kind_and_words_only_with_one():
    from facefinder.shell import Task, write_status

    idle = Task("process", "Todo al día", 1)
    assert write_status([], idle).count("ring") == 1 and "Todo al día</span>" in write_status(
        [], idle
    )
    copy, sync = (
        Task("copy", "Copia, 50 %", 0.5, "Copia, 50 %. Faltan 2 horas"),
        Task("sync", "A <b>"),
    )
    one = write_status([copy], idle)
    assert ">Copia, 50 %</span>" in one and "Faltan 2 horas" in one and "#copy" in one
    two = write_status([copy, sync, sync], idle)
    assert two.count("<a ") == 2 and "</span><span>" not in two and "ring busy" in two
    assert "<b>" not in two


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


def test_the_program_goes_on_without_its_window_only_if_it_was_asked(monkeypatch):
    """The window is another process: here, one that ends when it is told."""
    ended, alone, stays = threading.Event(), threading.Event(), True
    windows = []

    class Process:
        def __init__(self, **_):
            self.shut, self.sentinel = threading.Event(), 0
            windows.append(self)

        def start(self):
            pass

        def is_alive(self):
            return not self.shut.is_set()

        def join(self):
            self.shut.wait(5)

    from nicegui.native import native

    monkeypatch.setattr(native, "SPAWN_CONTEXT", SimpleNamespace(Process=Process))
    monkeypatch.setattr(native, "method_queue", queue.Queue())
    keeper = window.Keeper(lambda: stays)
    keeper._arguments = (*[None] * window.WINDOW_ARGS, {}, None, {"args": ("http://here",)})
    keeper._end, keeper.closed = ended.set, alone.set
    native.method_queue.put("what was asked to the one before")
    assert keeper.open() and not keeper.open() and native.method_queue.empty()
    assert keeper._arguments[window.WINDOW_ARGS] == {"maximized": True}
    windows[0].shut.set()
    assert alone.wait(5) and not ended.is_set()
    keeper.is_large = lambda: False
    assert keeper.open("/personas")
    assert keeper._arguments[window.WINDOW_ARGS] == {"maximized": False}
    assert keeper._arguments[window.START_ARGS]["args"] == ("http://here", "/personas")
    stays = False
    windows[1].shut.set()
    assert ended.wait(5)
    ended.clear()
    keeper.leave()  # without a window
    assert ended.wait(5) and not keeper.open()


@pytest.mark.parametrize("how", ["hidden", "window", ""])
def test_how_it_opens_with_the_computer(how, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    startup._file().parent.mkdir(parents=True)
    startup.set_on("window")
    startup.set_on(how)
    assert startup.how() == how
    assert startup.folder() == (startup.ROOT if how else None)


def test_offers_to_process_only_what_was_not_put_off(monkeypatch):
    work = SimpleNamespace(counts={db.PENDING: 3}, running=False)
    lib = shell.Library(None, None, work, None, None)
    assert not lib.asks_to_process()  # it may be about to begin
    monkeypatch.setattr(shell, "WAIT", -1)
    assert lib.asks_to_process()
    lib.put_off = 3
    assert not lib.asks_to_process()
    work.counts[db.PENDING] = 8  # a new folder
    assert lib.asks_to_process()
    work.running = True
    assert not lib.asks_to_process()


def test_what_is_sent_is_asked_each_time_and_the_models_are_kept(tmp_path):
    saver = SimpleNamespace(filling="")
    lib = shell.Library(None, None, None, tmp_path, None, saver=saver)
    assert lib.sending() == ""
    saver.filling = "Enviando fotos a la tele"
    assert lib.sending() == "Enviando fotos a la tele"  # the header says it as it changes
    assert lib.engine is lib.engine
