"""Two computers paired once: what one processed is not processed again in the other."""

import json
import shutil
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import FakeEngine, FakeLooker
from fastapi import FastAPI
from fastapi.testclient import TestClient

from facefinder import db, people, share, sync
from facefinder.folders import add_folder
from facefinder.index import index_photos, scan_folders
from facefinder.media import Media
from facefinder.trips import keep_covers


class House:
    """Two computers with the same photos in different places. Only the first processed them."""

    def __init__(self, tmp_path, photos, monkeypatch):
        self.one, self.two = (self.computer(tmp_path / name, photos) for name in ("one", "two"))
        with self.one.con as con:
            scan_folders(con)
        list(index_photos(self.one.con, FakeEngine(), FakeLooker(), self.one.media))
        scan_folders(self.two.con)
        app = FastAPI()
        app.include_router(self.one.sharing.door())
        web = TestClient(app)
        self.off, self.asked = False, []

        def ask(_, pair, path, body=None):
            if self.off:
                raise ConnectionError
            self.asked.append(path)
            place = f"/compartir/{pair['key']}/{path}"
            answer = web.get(place) if body is None else web.post(place, json=body)
            if answer.status_code != 200:
                raise share.ShareError(str(answer.status_code))
            return answer.json()

        monkeypatch.setattr(share.Sharing, "_ask", ask)
        key = self.one.sharing.let("two", "Portatil")
        self.two.sharing.keep("one", "Salon", "192.168.1.2", key)

    def computer(self, place, photos):
        folder = place / "mine" / "fotos"
        shutil.copytree(photos, folder)
        con = db.connect(place / "faces.db")
        add_folder(con, folder)
        media = Media(place / "faces.db", place / "cache")
        return SimpleNamespace(
            con=con, media=media, folder=folder, sharing=share.Sharing(place / "faces.db", media)
        )

    def bring(self):
        return self.two.sharing.bring(self.two.con, threading.Event(), lambda con: None)

    def who(self, computer):
        return set(
            computer.con.execute(
                "SELECT x.path, n.name FROM faces f JOIN files x ON x.photo_id = f.photo_id"
                " JOIN people n ON n.id = f.person_id"
            )
        )


def face(computer, name):
    return computer.con.execute(
        "SELECT f.id FROM faces f JOIN files x ON x.photo_id = f.photo_id WHERE x.path LIKE ?",
        (f"%{name}",),
    ).fetchone()[0]


@pytest.fixture
def house(tmp_path, photos, monkeypatch):
    made = House(tmp_path, photos, monkeypatch)
    yield made
    made.one.con.close()
    made.two.con.close()


def test_what_one_processed_comes_whole_with_its_people(house):
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    assert house.bring() == 2
    left = share.list_pending(house.two.con)
    assert [path for _, path, _ in left] == ["2012/broken.jpg"]
    table = "SELECT hash, year, taken, fingerprint FROM photos WHERE hash NOTNULL ORDER BY hash"
    assert house.two.con.execute(table).fetchall() == house.one.con.execute(table).fetchall()
    looks = "SELECT vector FROM looks ORDER BY vector"
    assert house.two.con.execute(looks).fetchall() == house.one.con.execute(looks).fetchall()
    assert house.who(house.two) == {("2012/a.png", "Ana")}
    photo, mine = house.two.con.execute("SELECT photo_id, id FROM faces LIMIT 1").fetchone()
    assert not house.two.media.path("thumb", photo).exists()  # they are not needed
    assert house.two.media.get("face", mine).exists()  # it comes from its own photo
    house.two.media.path("thumb", photo).unlink()
    house.two.sharing.round()
    house.two.sharing.round()
    assert house.two.media.path("thumb", photo).exists()
    assert house.bring() == 0


def test_the_addresses_change_when_one_is_taken_out(house):
    changed = []
    house.one.sharing.lost = lambda: changed.append(1)
    house.one.sharing.part(next(iter(house.one.sharing.pairs())))
    assert changed == [1]


def test_a_correction_in_either_reaches_the_other_and_then_nothing_is_said(house):
    house.bring()
    people.move(house.two.con, [face(house.two, "b.png")], "Ben")
    house.two.sharing.round()
    assert house.who(house.one) == {("2012/b.png", "Ben")}
    people.move(house.one.con, [face(house.one, "b.png")], "Berta")
    house.two.sharing.round()
    assert house.who(house.two) == {("2012/b.png", "Berta")}
    house.two.sharing.round()
    house.asked.clear()
    house.two.sharing.round()
    assert "names" not in house.asked and house.two.sharing.said["one"] == "Al día"


def test_groups_and_photos_taken_out_of_the_television_are_shared(house):
    from facefinder.families import Family, list_families, save_family
    from facefinder.saver import Saver

    house.bring()
    for computer in (house.one, house.two):  # it makes its tables
        Saver(computer.sharing._database, computer.media)
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    ana = db.person_id(house.one.con, "Ana")
    save_family(house.one.con, "", Family("Primos", [ana]))
    house.two.sharing.round()
    (family,) = [f for f in list_families(house.two.con) if f.name == "Primos"]
    assert family.people == [db.person_id(house.two.con, "Ana")]
    photo = house.two.con.execute("SELECT photo_id FROM files WHERE path LIKE '%b.png'").fetchone()
    with house.two.con as con:
        con.execute("INSERT INTO unwanted VALUES (?)", photo)
    house.two.sharing.round()
    assert house.one.con.execute("SELECT COUNT(*) FROM unwanted").fetchone()[0] == 1
    with house.one.con as con:
        con.execute("DELETE FROM unwanted")
    time.sleep(0.01)
    house.two.sharing.round()
    assert house.two.con.execute("SELECT COUNT(*) FROM unwanted").fetchone()[0] == 0


def test_nothing_comes_out_of_a_private_folder(house, tmp_path, photos):
    secret = tmp_path / "one" / "secret"
    secret.mkdir()
    shutil.copy(photos / "2012" / "b.png", secret / "party.png")
    with open(secret / "party.png", "ab") as file:
        file.write(b"other")
    add_folder(house.one.con, secret)
    scan_folders(house.one.con)
    list(index_photos(house.one.con, FakeEngine(), FakeLooker(), house.one.media))
    people.move(house.one.con, [face(house.one, "party.png")], "Secreta")
    folder = house.one.con.execute("SELECT id FROM folders WHERE path LIKE '%secret'").fetchone()[0]
    house.one.sharing.set_private(folder, True)
    # Even if the other one has that same file
    shutil.copy(secret / "party.png", house.two.folder / "party.png")
    scan_folders(house.two.con)
    house.bring()
    assert "party.png" in [path for _, path, _ in share.list_pending(house.two.con)]
    told = str(sync.write_message(house.one.con))
    assert "Secreta" not in told
    hidden = house.one.con.execute(
        "SELECT p.hash FROM photos p JOIN files f ON f.photo_id = p.id WHERE f.path = 'party.png'"
    ).fetchone()[0]
    assert hidden.hex() not in told
    house.one.sharing.set_private(folder, False)
    house.bring()
    assert ("party.png", "Secreta") in house.who(house.two)


def test_two_files_with_the_same_name_and_size_are_not_confused(house, con):
    with con:
        con.execute("INSERT INTO folders(id, path) VALUES (1, '/x')")
        for photo, path in enumerate(["2010/a/1.jpg", "2011/b/1.jpg", "2012/2.jpg"], 1):
            con.execute("INSERT INTO photos(id, hash) VALUES (?, ?)", (photo, bytes([photo])))
            con.execute("INSERT INTO files VALUES (?, 1, ?, 50, 0, ?, 1, 0)", (photo, path, photo))
    known = share.Known(con)
    assert known.find("other/2011/b/1.JPG", 50) == 2
    assert known.find("somewhere/1.jpg", 50) is None  # better to process it than to be wrong
    assert known.find("somewhere/2.jpg", 50) == 3
    assert known.find("somewhere/2.jpg", 51) is None


def test_a_computer_that_is_off_or_has_left_stops_nothing(house):
    house.off = True
    house.two.sharing.round()
    assert house.two.sharing.said["one"] == "No está conectado"
    assert house.bring() == 0
    house.off = False
    house.one.sharing.part("two")
    house.two.sharing.round()
    assert "404" in house.two.sharing.said["one"]


def test_what_the_one_that_calls_processed_also_goes_to_the_other(house, photos):
    house.bring()
    new = photos / "2012" / "a.png"
    for computer, name in ((house.one, "x.png"), (house.two, "y.png")):
        shutil.copy(new, computer.folder / name)
    for name in ("one", "two"):
        computer = getattr(house, name)
        path = computer.folder / "new.png"
        path.write_bytes(new.read_bytes() + b"later")
        scan_folders(computer.con)
    list(index_photos(house.two.con, FakeEngine(), FakeLooker(), house.two.media))
    house.two.sharing._known = {}
    house.one.sharing._known = {}
    house.bring()
    house.two.sharing.round()
    house.two.sharing.round()
    assert "new.png" not in [path for _, path, _ in share.list_pending(house.one.con)]


def test_the_labels_of_the_trips_are_the_same_in_both(house):
    key = "2018-08-10|2018-08-13|Roma"

    def keep(computer, labels):
        with computer.con as con:
            con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('trip_labels', ?)", (json.dumps(labels),)
            )

    house.bring()
    keep(house.one, {key: ["Con los primos"]})
    time.sleep(0.01)
    house.two.sharing.round()
    assert db.read_setting(house.two.con, "trip_labels", {}) == {key: ["Con los primos"]}
    keep(house.two, {key: []})  # none, which is not the same as those that were found
    time.sleep(0.01)
    house.two.sharing.round()
    assert db.read_setting(house.one.con, "trip_labels", {}) == {key: []}
    keep(house.one, {})
    time.sleep(0.01)
    house.two.sharing.round()
    assert db.read_setting(house.two.con, "trip_labels", {}) == {}


def test_the_photo_chosen_for_a_trip_is_shared(house):
    key = "2018-08-10|2018-08-13|Roma"
    digest = house.one.con.execute("SELECT LOWER(HEX(hash)) FROM photos").fetchone()[0]
    house.bring()
    keep_covers(house.one.con, {key: digest})
    time.sleep(0.01)
    house.two.sharing.round()
    assert db.read_setting(house.two.con, "trip_covers", {}) == {key: digest}
    message = sync.write_message(house.one.con)["records"]
    assert [r for r in message if r[0] == "trip_cover"]
    assert not [r for r in sync._leave_out(message, {digest}, set()) if r[0] == "trip_cover"]
    keep_covers(house.two.con, {})
    time.sleep(0.01)
    house.two.sharing.round()
    assert db.read_setting(house.one.con, "trip_covers", {}) == {}


def test_the_photos_put_in_a_trip_are_shared(house):
    from facefinder.trips import make_trip, put_back, put_photos

    house.bring()

    def photo(computer):
        row = computer.con.execute("SELECT photo_id FROM files WHERE path LIKE '%b.png'")
        return row.fetchone()[0]

    def there(computer):
        rows = computer.con.execute("SELECT photo_id, trip FROM trip_photos").fetchall()
        return rows, db.read_setting(computer.con, "trips_made", {})

    key = make_trip(house.one.con, "En casa")
    before = put_photos(house.one.con, [photo(house.one)], key)
    time.sleep(0.01)
    house.two.sharing.round()
    assert there(house.two) == ([(photo(house.two), key)], {key: "En casa"})
    put_photos(house.two.con, [photo(house.two)], "")
    time.sleep(0.01)
    house.two.sharing.round()
    assert there(house.one)[0] == [(photo(house.one), "")]
    put_back(house.one.con, before)
    time.sleep(0.01)
    house.two.sharing.round()
    assert there(house.two) == ([], {})


def test_the_computers_see_each_other_with_the_screensaver_off(saver, tmp_path):
    from facefinder.nearby import Doors
    from facefinder.saver_web import House

    saver.turn_on(False)
    saver.settings.key = "television"
    doors, sharing = Doors(saver.database), share.Sharing(saver.database, None)
    web = TestClient(House(saver, doors, sharing)._app())
    said = web.get("/hello").json()
    assert not said["on"] and not said["watching"]
    assert web.get("/television/tv/state").status_code == 404  # nothing for a television here
    ticket = {"ticket": "x" * 20, "name": "Portatil", "computer": "two", "code": "1234"}
    assert web.post("/join", json=ticket).json()["allowed"] is None
    (waiting, asking) = doors.waiting()
    assert asking.code == "1234"
    doors.answer(waiting, True)
    key = web.post("/join", json=ticket).json()["share"]
    assert key and web.post("/join", json=ticket).json()["share"] == key  # the same if it repeats
    assert web.get(f"/compartir/{key}/mark").status_code == 200
    assert web.get("/compartir/another/mark").status_code == 404


def test_an_older_version_still_gets_its_pictures(house, monkeypatch):
    ask = share.Sharing._ask

    def old(self, pair, path, body=None):
        answer = ask(self, pair, path, body)
        answer.pop("light", None)
        return answer

    monkeypatch.setattr(share.Sharing, "_ask", old)
    assert house.bring() == 2
    photo = house.two.con.execute("SELECT photo_id FROM faces").fetchone()[0]
    assert house.two.media.path("thumb", photo).exists() and "photos" in house.asked


def test_the_television_goes_from_one_computer_to_the_other(house, monkeypatch):
    one, two = house.one.sharing, house.two.sharing
    went = []
    one.hand = lambda address: went.append(address) or {"guests": ["Ana"], "until": 5}
    two.round()
    assert two.elsewhere() is None and one.elsewhere() is None
    one.showing = lambda: True
    two.round()
    assert two.elsewhere() == ("one", "Salon") and one.elsewhere() is None
    assert two.take("http://192.168.1.3:8123/k-1/tv") == {"guests": ["Ana"], "until": 5}
    assert went == ["http://testclient:8123/k-1/tv"]  # where it is really seen
    assert two.elsewhere() is None  # until it is known again
    with pytest.raises(share.ShareError):
        two._ask(two.pairs()["one"], "hand", {"address": "http://192.168.1.3/otra"})
    house.off, one.showing = True, lambda: False
    assert two.take("http://192.168.1.3:8123/k/tv") == {}  # nobody had it


def test_who_answers_also_knows_that_the_other_has_the_television(house):
    house.two.sharing.showing = lambda: True
    house.two.sharing.round()
    assert house.one.sharing.elsewhere() == ("two", "Portatil")


def test_who_has_the_television_is_known_without_waiting_for_a_round(house):
    one, two = house.one.sharing, house.two.sharing
    one.showing = lambda: True
    two.look_at_televisions()
    assert two.elsewhere() == ("one", "Salon") and one.elsewhere() is None
    one.showing, two.showing = lambda: False, lambda: True
    two.look_at_televisions()
    assert one.elsewhere() == ("two", "Portatil") and two.elsewhere() is None


def test_a_file_that_was_read_is_not_read_again_after_closing(house, tmp_path, monkeypatch):
    photo = tmp_path / "una.jpg"
    photo.write_bytes(b"photo")
    monkeypatch.setattr(share, "hash_file", lambda path: (b"\x01", "picture"))
    read = house.two.sharing._read_content(photo)
    monkeypatch.setattr(share, "hash_file", lambda path: pytest.fail("it was read"))
    again = share.Sharing(house.two.sharing._database, house.two.media)
    assert again._read_content(photo) == read == (5, "01", "picture")


def test_the_saver_remembers_where_the_television_went(saver):
    assert saver.gone_to == ""
    assert saver.hand_over("http://192.168.1.3:8123/k/tv")["guests"] == []
    assert saver.gone_to == "http://192.168.1.3:8123/k/tv"
    saver.stay_here()
    assert saver.gone_to == ""


def test_a_copy_with_other_labels_inside_is_the_same_photo(house, monkeypatch):
    monkeypatch.setattr(share.Known, "may_have", lambda *_: False)  # only by their names
    with house.two.con as con:  # as if Windows had written something in it
        con.execute("UPDATE files SET size = size + 20 WHERE path LIKE '%a.png'")
    assert house.bring() == 1  # b.png: too small for a difference of 20
    monkeypatch.setattr(share, "SHARE", 1)
    house.one.sharing._known = {}
    assert house.bring() == 1
    assert [path for _, path, _ in share.list_pending(house.two.con)] == ["2012/broken.jpg"]


def test_a_copy_that_was_turned_is_not_taken(house, monkeypatch):
    monkeypatch.setattr(share, "SHARE", 1)
    with house.two.con as con:
        con.execute("UPDATE files SET size = size + 20 WHERE path LIKE '%a.png'")
        folder, path = con.execute(
            "SELECT d.path, f.path FROM files f JOIN folders d ON d.id = f.folder_id"
            " WHERE f.path LIKE '%a.png'"
        ).fetchone()
    from PIL import Image

    Image.new("RGB", (50, 400)).save(f"{folder}/{path}")
    assert house.bring() == 1


def test_both_know_the_version_of_the_other(house):
    house.two.sharing.round()
    assert house.one.sharing.versions["two"] == house.two.sharing.versions["one"] != ""


def test_what_was_chosen_for_the_television_is_the_same_in_both(house):
    import json

    one, two = house.one, house.two
    people.move(one.con, [face(one, "a.png")], "Ana")
    ana = one.con.execute("SELECT id FROM people WHERE name = 'Ana'").fetchone()[0]
    usual = {"seconds": 60, "family": [], "guests": [], "key": "x", "clock": False}

    def write(computer, **values):
        with computer.con as con:
            con.execute(
                "INSERT OR REPLACE INTO settings VALUES ('saver', ?)",
                (json.dumps(usual | values),),
            )

    def read(computer):
        return db.read_setting(computer.con, "saver", {})

    write(one, seconds=30, family=[ana], key="mine")
    write(two, seconds=90, key="yours")
    with one.con as con:
        con.execute("INSERT INTO settings VALUES ('tv_ip', '192.168.1.48')")
        disk = {"disk": 0, "disk_original": 1, "disk_people": json.dumps([ana])}
        con.executemany("INSERT INTO settings VALUES (?, ?)", disk.items())
    one.sharing.page = lambda: "http://127.0.0.1:8123/k-1/tv"
    house.bring()
    two.sharing.round()
    there = two.con.execute("SELECT id FROM people WHERE name = 'Ana'").fetchone()[0]
    assert read(two) == usual | {"seconds": 30, "family": [there], "key": "yours"}
    disk = dict(two.con.execute("SELECT key, value FROM settings WHERE key LIKE 'disk%'"))
    assert disk == {"disk": "0", "disk_original": "1", "disk_people": json.dumps([there])}
    assert two.sharing.televisions() == ["http://192.168.1.2:8123/k-1/tv"]
    new = two.con.execute("SELECT value FROM settings WHERE key = 'tv_new'").fetchone()
    assert new == (1,)
    assert read(one)["key"] == "mine"
    write(two, seconds=15, family=[there], key="yours", guests=[there], since=1, until=2)
    two.sharing.round()
    assert read(one)["seconds"] == 15 and read(one)["guests"] == [ana]
    marks = sync.mark(one.con), sync.mark(two.con)
    two.sharing.round()
    assert marks == (sync.mark(one.con), sync.mark(two.con))  # and nothing goes back and forth


def test_who_is_let_in_by_one_is_with_all_the_house(tmp_path, monkeypatch):
    """Three computers: the third one only pairs with the second."""
    webs, sharing, me = {}, {}, {}
    where = {"a": "192.168.1.2", "b": "192.168.1.3", "c": "192.168.1.4"}
    for name in ("a", "b", "c"):
        con = db.connect(tmp_path / f"{name}.db")
        with con:
            con.execute("INSERT INTO settings VALUES ('library', ?)", (name,))
        con.close()
        one = sharing[name] = share.Sharing(tmp_path / f"{name}.db", None)
        one.port, me[id(one)] = 1, name
        app = FastAPI()
        app.include_router(one.door())
        webs[where[name]] = TestClient(app, client=(where[name], 1))

    def ask(one, pair, path, body=None):
        web, place = webs[pair["ip"]], f"/compartir/{pair['key']}/{path}"
        web.headers["x"] = "y"
        web._transport.client = (where[me[id(one)]], 1)
        answer = web.get(place) if body is None else web.post(place, json=body)
        if answer.status_code != 200:
            raise share.ShareError(answer.text)
        return answer.json()

    def pair(caller, other):
        sharing[caller].keep(other, other, where[other], sharing[other].let(caller, caller), 1)

    def rounds():
        for _ in range(3):
            for one in sharing.values():
                one.round()

    def seen():
        return {name: set(one.pairs()) for name, one in sharing.items()}

    monkeypatch.setattr(share.Sharing, "_ask", ask)
    pair("b", "a")
    pair("c", "b")
    rounds()
    assert seen() == {"a": {"b", "c"}, "b": {"a", "c"}, "c": {"a", "b"}}
    assert set(sharing["a"].said.values()) | set(sharing["c"].said.values()) == {"Al día"}
    sharing["a"].part("c")
    rounds()
    assert seen()["a"] == {"b"} and seen()["b"] == {"a"}
    pair("c", "a")  # and it is let in again
    rounds()
    assert seen() == {"a": {"b", "c"}, "b": {"a", "c"}, "c": {"a", "b"}}
    sharing["b"].leave_house()
    rounds()
    assert seen() == {"a": {"c"}, "b": set(), "c": {"a"}}


def _label(data: bytes, turn: int = 1) -> bytes:
    """Write a label inside a JPEG, as Windows does."""
    import io

    from PIL import Image

    exif = Image.Exif()
    exif[270], exif[274] = "a label", turn
    body = exif.tobytes()
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "JPEG"
    return data[:2] + b"\xff\xe1" + (len(body) + 2).to_bytes(2) + body + data[2:]


def test_a_picture_is_the_same_whatever_its_labels_are():
    import cv2
    import numpy as np

    from facefinder.content import hash_picture

    noise = np.random.default_rng(1).integers(0, 255, (60, 80, 3), np.uint8)
    one = cv2.imencode(".jpg", noise)[1].tobytes()
    other = cv2.imencode(".jpg", 255 - noise)[1].tobytes()
    assert hash_picture(one) == hash_picture(_label(one)) == hash_picture(one + b"more") != ""
    assert hash_picture(one) != hash_picture(other)
    assert hash_picture(one) != hash_picture(_label(one, turn=6))  # the faces are in another place
    assert hash_picture(b"\x89PNG") == hash_picture(one[:30]) == ""


def test_what_has_another_name_or_folder_is_not_processed_again(house):
    import cv2
    import numpy as np

    noise = np.random.default_rng(1).integers(0, 255, (60, 80, 3), np.uint8)
    photo = cv2.imencode(".jpg", noise)[1].tobytes()
    (house.one.folder / "2012" / "trip.jpg").write_bytes(photo)
    scan_folders(house.one.con)
    list(index_photos(house.one.con, FakeEngine(), FakeLooker(), house.one.media))
    # The same three, with another name, or labelled in another folder
    folder = house.two.folder
    (folder / "2012" / "a.png").rename(folder / "other name.png")
    (folder / "moved").mkdir()
    (folder / "moved" / "trip.jpg").write_bytes(_label(photo))
    (folder / "moved" / "new.png").write_bytes((folder / "2012" / "b.png").read_bytes() + b"x")
    scan_folders(house.two.con)
    assert not house.two.sharing.has_looked(5)
    assert house.bring() == 3
    left = [path for _, path, _ in share.list_pending(house.two.con)]
    assert sorted(left) == ["2012/broken.jpg", "moved/new.png"]
    assert house.two.sharing.has_looked(2) and not house.two.sharing.has_looked(3)
    house.off = True
    house.two.sharing._looked_for.clear()
    house.two.sharing.round()
    assert house.two.sharing.has_looked(2) and house.two.sharing.list_off() == ["Salon"]


def test_a_computer_with_cable_and_wifi_is_one_and_an_impostor_is_none(monkeypatch, tmp_path):
    from facefinder import nearby

    said = {}
    monkeypatch.setattr(nearby, "find_televisions", lambda address, port: list(said))
    monkeypatch.setattr(nearby.Nearby, "_greet", lambda self, ip, port: said[ip])
    db.connect(tmp_path / "a.db").close()
    here = nearby.Nearby(tmp_path / "a.db", 1)

    def add(ip, *addresses):
        said[ip] = nearby.Computer("big", "Grande", ip, addresses=frozenset(addresses))

    add("1.1.1.1", "1.1.1.1", "1.1.1.2")
    add("1.1.1.2", "1.1.1.1", "1.1.1.2")
    assert [one.name for one in here.look("")] == ["Grande"]
    add("1.1.1.3", "1.1.1.1", "1.1.1.2", "1.1.1.3")
    assert here.look("") == []


def test_what_the_program_recognises_does_not_make_the_others_begin_again(house, monkeypatch):
    house.bring()
    house.two.sharing.round()
    begun = []
    house.one.sharing.recognise = house.two.sharing.recognise = lambda: begun.append(1)
    people.move(house.one.con, [face(house.one, "b.png")], "Ana")
    ana = db.person_id(house.one.con, "Ana")
    house.two.sharing.round()
    assert begun
    begun.clear()
    with house.one.con as con:
        con.execute(
            "UPDATE faces SET person_id = ?, source = 'auto' WHERE id = ?",
            (ana, face(house.one, "a.png")),
        )
    house.two.sharing.round()
    known = {("2012/b.png", "Ana")}
    assert house.who(house.two) == known  # there is no hurry
    monkeypatch.setattr(share, "CALM", 0)
    house.two.sharing.round()
    assert house.who(house.two) == known | {("2012/a.png", "Ana")} and not begun
    people.move(house.one.con, [face(house.one, "a.png")], "Ben")
    house.two.sharing.round()
    assert ("2012/a.png", "Ben") in house.who(house.two) and begun


def test_it_asks_the_others_although_it_was_recognising(tmp_path):
    from facefinder.processing import Processor

    db.connect(tmp_path / "a.db").close()
    work = Processor(tmp_path / "a.db", tmp_path, None)
    began, end, asked = threading.Event(), threading.Event(), threading.Event()

    def recognise(con):
        work.state = "recognising"
        began.set()
        end.wait(10)

    work._share = lambda con: asked.set()
    work._launch(recognise)
    assert began.wait(10)
    work.share()
    end.set()
    assert asked.wait(10)
    work.wait()


def test_what_was_seen_is_the_same_in_both_until_it_is_forgotten(house):
    from facefinder import seen
    from facefinder.saver import Saver

    house.bring()
    one, two = house.one, house.two
    for computer in (one, two):  # it makes its tables
        Saver(computer.sharing._database, computer.media)
    told = []
    two.sharing.saw = lambda: told.append(1)

    def show(computer, name, at):
        photo = "SELECT photo_id FROM files WHERE path LIKE ?"
        photo = computer.con.execute(photo, (f"%{name}",)).fetchone()[0]
        with computer.con as con:
            con.execute("INSERT OR REPLACE INTO shown VALUES (?, ?)", (photo, at))

    def shown(computer):
        rows = "SELECT DISTINCT f.path, s.at FROM shown s JOIN files f ON f.photo_id = s.photo_id"
        return dict(computer.con.execute(rows))

    now = time.time()
    show(one, "a.png", now - 9000)
    show(two, "b.png", now - 50)
    two.sharing.round()
    both = {"2012/a.png": now - 9000, "2012/b.png": now - 50}
    assert shown(one) == shown(two) == both and told
    two.sharing.round()
    house.asked.clear()
    two.sharing.round()
    assert "seen" not in house.asked
    with one.con as con:
        seen.forget(con, now - 100)  # only the last hour
    two.sharing.round()
    assert shown(one) == shown(two) == {"2012/a.png": now - 9000}
    show(two, "b.png", time.time())  # and from then on, as always
    two.sharing.round()
    assert shown(one) == shown(two) and len(shown(one)) == 2
    photo = "SELECT photo_id FROM files WHERE path LIKE '%a.png'"
    with one.con as con:
        seen.forget_photos(con, con.execute(photo).fetchone())  # only one of them
    old = {"seen": seen.write(two.con, 0, set())["seen"], "forgotten": []}
    seen.read(one.con, old)  # one with an older version has not heard it
    assert list(shown(one)) == ["2012/b.png"]
    two.sharing.round()
    assert shown(one) == shown(two) and list(shown(two)) == ["2012/b.png"]
    show(two, "a.png", time.time())
    two.sharing.round()
    assert shown(one) == shown(two) and len(shown(one)) == 2


def test_who_gives_what_it_processed_says_so_only_meanwhile(house, monkeypatch):
    one = house.one.sharing
    house.two.sharing.look_at_televisions()  # what they always ask is not to send photos
    assert not one.sending()
    house.bring()
    assert one.sending() == ["two"]
    monkeypatch.setattr(share, "SENDING", 0)
    assert not one.sending()


def test_one_that_is_off_does_not_use_up_the_search_of_the_others(house, monkeypatch):
    sharing = house.two.sharing
    (computer,) = sharing.pairs()
    right = sharing.pairs()[computer]
    where = right["ip"], right.get("port")
    sharing._change(lambda pairs: pairs[computer].update(ip="192.0.2.7"))
    asked, searches = sharing._ask, []

    def ask(pair, *args):
        if pair["ip"] != where[0]:
            raise ConnectionError
        return asked(pair, *args)

    monkeypatch.setattr(sharing, "_ask", ask)
    monkeypatch.setattr(sharing, "_look", lambda: searches.append(1) or {computer: where})
    far = {"name": "Lejos", "ip": "192.0.2.8", "port": 1, "key": "k", "calls": True}
    assert not sharing._reach("far", far)
    assert sharing._reach(computer, dict(sharing.pairs()[computer]))
    assert len(searches) == 1
    assert sharing.pairs()[computer]["ip"] == where[0]


def test_what_is_already_known_is_not_asked_and_it_takes_no_time(tmp_path):
    from facefinder.stock import Stock

    many = [f"{number:064x}" for number in range(30_000)]
    begun = time.monotonic()
    assert Stock(tmp_path / "house.db").fill(many, many, pytest.fail, lambda: True) == 0
    assert time.monotonic() - begun < 3
