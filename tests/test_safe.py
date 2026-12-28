"""Nobody else in the network can listen, pretend to be one of the house, nor fill this one."""

import random
import socket
import threading
import time
from types import SimpleNamespace

import pytest
import truststore
import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from facefinder import db, guard, safe, share, sync
from facefinder.nearby import Doors, Nearby
from facefinder.saver_web import House, SafeHouse


@pytest.fixture(autouse=True)
def certificates():
    """As in the program, which takes the certificates of the system."""
    truststore.inject_into_ssl()
    yield
    truststore.extract_from_ssl()


def find_two() -> int:
    """Return an open port, whose next one is open too.

    Not of those that the system gives by itself, as another connection could take the second one.
    """
    while True:
        port = random.randrange(20000, 32000, 2)
        with socket.socket() as one, socket.socket() as two:
            try:
                one.bind(("0.0.0.0", port))
                two.bind(("0.0.0.0", port + 1))
            except OSError:
                continue
            return port


def answers(port: int) -> bool:
    end = time.monotonic() + 15
    while time.monotonic() < end:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.05)
    return False


@pytest.fixture
def pair(saver, tmp_path):
    """Two real computers. The first one lets the other in."""
    port, open_ones = find_two(), []
    one, two = (share.Sharing(tmp_path / f"{name}.db", None) for name in ("one", "two"))
    for name in ("one", "two"):
        con = db.connect(tmp_path / f"{name}.db")
        with con:
            con.execute("INSERT INTO settings VALUES ('library', ?)", (name,))
        con.close()
    saver.turn_on(True)
    doors = Doors(tmp_path / "one.db")

    def start(kind, port):
        house = kind(saver, doors, one, port)
        open_ones.append(house)
        for _ in range(3):  # as the program does: something else may have the port for a moment
            house._start()
            if answers(port):
                return
        raise AssertionError("it does not answer")

    start(House, port)
    yield SimpleNamespace(
        one=one, two=two, port=port, doors=doors, near=Nearby(tmp_path / "two.db", port),
        update=lambda: start(SafeHouse, port + 1),
    )  # fmt: skip
    for house in open_ones:
        house._stop()


def join(pair) -> str:
    there = SimpleNamespace(id="one", ip="127.0.0.1", port=pair.port)
    keys = []
    asking = threading.Thread(target=lambda: keys.append(pair.near.join(there, "1234")))
    asking.start()
    while not (waiting := pair.doors.waiting()):
        time.sleep(0.02)
    pair.doors.answer(waiting[0], True)
    asking.join(10)
    pair.two.keep("one", "Salon", "127.0.0.1", keys[0], pair.port)
    return keys[0]


def test_two_computers_talk_so_that_nobody_can_listen(pair):
    key = join(pair)
    assert pair.one.pairs()["two"]["key"] == key
    assert pair.two._ask(pair.two.pairs()["one"], "mark")["done"] == 0  # an older version
    assert not pair.two.pairs()["one"].get("safe")
    pair.update()
    pair.two._old.clear()
    assert pair.two._ask(pair.two.pairs()["one"], "mark")["done"] == 0
    assert pair.two.pairs()["one"]["safe"] and pair.one.pairs()["two"]["safe"]
    # And then each one is a second screen of the other, without asking for it
    pair.one.screen = lambda: "seen"
    assert pair.two.find_screen("one") is None
    assert pair.two._reach("one", pair.two.pairs()["one"])
    assert pair.two.find_screen("one") == ("127.0.0.1", "seen")
    # Never again in the other way, although somebody knows the key
    with pytest.raises(share.ShareError):
        pair.two._send(
            share._DIRECT, f"http://127.0.0.1:{pair.port}/compartir/{key}/mark", None
        )  # fmt: skip


def test_who_does_not_have_the_key_is_not_answered_nor_told(pair):
    join(pair)
    pair.update()
    there = pair.two.pairs()["one"]
    for me, key in (("two", "another"), ("three", there["key"]), ("", "")):
        with pytest.raises(ConnectionError):
            pair.two._send(
                safe.opener(me, key), f"https://127.0.0.1:{pair.port + 1}/hello", None
            )  # fmt: skip


def test_the_key_is_not_seen_when_it_is_given(saver, tmp_path):
    doors, sharing = Doors(saver.database), share.Sharing(saver.database, None)
    web = TestClient(House(saver, doors, sharing)._app())
    half, told = safe.make_half()
    ticket = {"ticket": "x" * 20, "name": "Portatil", "computer": "two", "half": told}
    web.post("/join", json=ticket)
    doors.answer(doors.waiting()[0], True)
    said = web.post("/join", json=ticket).json()
    key = sharing.pairs()["two"]["key"]
    assert key not in str(said) and key.encode().hex() not in str(said)
    assert safe.hide(bytes.fromhex(said["share"]), safe.join_halves(half, said["half"])) == (
        key.encode()
    )
    assert web.post("/join", json=ticket | {"half": "1"}).status_code == 400


def test_a_long_message_is_only_read_if_it_is_of_a_paired_computer(saver):
    sharing = share.Sharing(saver.database, None)
    web = TestClient(House(saver, Doors(saver.database), sharing)._app())
    key, long = sharing.let("two", "Portatil"), {"hashes": ["0" * 64] * 20000}
    assert web.post("/compartir/another/stocked", json=long).status_code == 413
    assert web.post(f"/compartir/{key}/stocked", json=long).status_code != 413
    pieces = web.post("/join", content=(piece for piece in (b"{", b"}")))
    assert pieces.status_code == 413


def test_other_web_pages_cannot_use_the_program():
    app = FastAPI()
    app.get("/")(lambda: HTMLResponse("mine"))
    app.post("/")(lambda: True)

    @app.websocket("/live")
    async def live(socket: WebSocket) -> None:
        await socket.accept()
        await socket.close()

    app.add_middleware(guard.OnlyHere)
    web = TestClient(app, base_url="http://127.0.0.1:8001")
    mine = web.get("/")
    assert mine.text == "mine" and "frame-ancestors" in mine.headers["content-security-policy"]
    assert web.post("/", headers={"origin": "http://127.0.0.1:8001"}).status_code == 200
    with web.websocket_connect("/live", headers={"host": "localhost:8001"}):
        pass
    for bad in ({"host": "evil.example"}, {"origin": "http://evil.example"}, {"origin": "null"},
                {"origin": "http://127.0.0.1:9000"}, {"host": "[bad"}):  # fmt: skip
        assert web.post("/", headers=bad).status_code == 403, bad
        with (
            pytest.raises(WebSocketDisconnect),
            web.websocket_connect("/live", headers={"host": "127.0.0.1:8001"} | bad),
        ):
            pass


def test_the_screen_of_another_computer_does_not_bring_its_own_programs(tmp_path):
    bad = FastAPI()
    bad.get("/pantalla/key/{path:path}")(lambda path: HTMLResponse("<script>bad()</script>"))
    port = find_two()
    server = uvicorn.Server(uvicorn.Config(bad, "127.0.0.1", port, log_config=None))
    threading.Thread(target=server.run, daemon=True).start()
    assert answers(port)
    near = Nearby(tmp_path / "faces.db", port)
    near.computers["them"] = SimpleNamespace(ip="127.0.0.1")
    near._keep("them", "key")
    app = FastAPI()
    app.include_router(near.window())
    web = TestClient(app)
    for page in ("", "fotos/", "static/tv.js", "static/icons.svg"):
        assert "bad()" not in web.get(f"/pantalla/them/{page}").text
    assert web.get("/pantalla/them/static/..%2F..%2Fdb.py").status_code == 404
    rest = web.get("/pantalla/them/media/thumb/1")
    assert rest.headers["content-security-policy"] == "sandbox"
    server.should_exit = True


def test_a_computer_cannot_send_this_one_anywhere(tmp_path):
    sharing = share.Sharing(tmp_path / "faces.db", None)
    sharing.let("two", "Portatil")
    new = {"name": "x", "key": "k", "calls": True, "port": 1, "since": time.time()}
    sharing._hear_house(
        [new | {"id": "a", "ip": "127.0.0.1"}, new | {"id": "b", "ip": "8.8.8.8"},
         new | {"id": "c", "ip": "192.168.1.9"}, new | {"id": "d", "ip": "x@evil"}],
        {"two": time.time() + 1e6},
    )  # fmt: skip
    assert set(sharing.pairs()) == {"c"}
    sharing.let("two", "Portatil")  # it can come back
    sharing._hear_house([], {})
    assert "two" in sharing.pairs()
    assert sync._is_place("192.168.1.35") and not sync._is_place("127.0.0.1")


def test_who_cannot_be_asked_comes_for_what_is_wanted_and_brings_it(pair, tmp_path, monkeypatch):
    key = join(pair)
    pair.update()
    pair.two._old.clear()
    assert pair.two._reach("one", dict(pair.two.pairs()["one"]))
    (film := tmp_path / "film.mp4").write_bytes(bytes(range(256)) * 40_000)  # in several parts
    digest = "ab" * 32

    def find(computer, kind, wanted, box=""):
        if wanted != digest:
            raise share.HTTPException(404)
        return film

    monkeypatch.setattr(pair.two, "_find_picture", find)
    closed = {"name": "Dos", "ip": "127.0.0.1", "port": 1, "key": key, "safe": True}
    with pytest.raises(ConnectionError):  # it has not come yet, so nobody waits for it
        pair.one._bring_file("two", closed, f"picture/preview/{digest}")
    threading.Thread(target=pair.two._run_errands, args=("one",), daemon=True).start()
    end = time.monotonic() + 10
    while not pair.one._comes("two") and time.monotonic() < end:
        time.sleep(0.05)
    assert pair.one._bring_file("two", closed, f"picture/preview/{digest}") == film.read_bytes()
    part = pair.one._bring_with_size("two", closed, f"piece/{digest}?at=5000000")
    assert part.data == film.read_bytes()[5_000_000 : 5_000_000 + share.PART]
    assert (part.total, part.plays) == (10_240_000, False)
    target = tmp_path / "copy.mp4"
    assert pair.one._bring_file("two", closed, f"picture/file/{digest}", target) == b""
    assert target.read_bytes() == film.read_bytes()
    with pytest.raises(share.ShareError):
        pair.one._bring_file("two", closed, f"picture/file/{'cd' * 32}")
    pair.two._change(lambda pairs: pairs.clear())
