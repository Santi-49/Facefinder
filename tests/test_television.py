"""Televisions that let the computer in with a code, and a computer that goes to another home."""

import io
import json

import pytest
from conftest import wait_for_photos

from facefinder import television, televisions
from facefinder.television import NotArrivingError, NotPairedError, Television, TelevisionError

IP = "192.168.1.35"
TOLD = f"""List of discovered mdns services
adb-1234-ab\t_adb-tls-connect._tcp\t{IP}:41234
adb-9999-ab\t_adb-tls-connect._tcp\t192.168.1.3:35555
adb-1234\t_adb-tls-pairing._tcp\t{IP}:37123
"""


class Adb:
    """A television of Android 14, which announces its ports or not."""

    def __init__(self, announces: bool = True) -> None:
        self.paired, self.announces, self.asked = False, announces, []

    def __call__(self, tv: Television, *args: str, check: bool = True) -> str:
        self.asked.append(args)
        if args[0] == "mdns":
            return TOLD if self.announces else "List of discovered mdns services"
        if args[0] == "pair":
            self.paired = args[1:] == (f"{IP}:37123", "123456")
            return "Successfully paired to it" if self.paired else "Failed: Wrong password"
        if args[-1] == "get-state":
            return "device" if self.paired and args[1] == f"{IP}:41234" else "error: not found"
        return ""


@pytest.fixture
def adb(monkeypatch) -> Adb:
    pretended = Adb()
    monkeypatch.setattr(Television, "_run", lambda *args, **more: pretended(*args, **more))
    monkeypatch.setattr(television.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        television, "answers", lambda ip, port, wait=1: port in (6466, 37123, 41234)
    )
    return pretended


@pytest.mark.parametrize("announces", [True, False])
def test_a_new_television_is_paired_once_with_its_code(adb, announces):
    adb.announces = announces
    tv = Television("adb", IP)
    with pytest.raises(NotPairedError):
        tv.connect()
    with pytest.raises(TelevisionError, match="seis cifras"):
        tv.pair("12345")
    with pytest.raises(TelevisionError, match="cambia cada vez"):
        tv.pair("999999")
    tv.pair("123456")
    Television("adb", IP).connect()
    tv.connect()
    tv._shell("true")
    assert adb.asked[-1][:2] == ("-s", f"{IP}:41234")


def test_a_television_that_does_not_let_in_says_what_to_turn_on(adb, monkeypatch):
    adb.announces = False
    monkeypatch.setattr(television, "answers", lambda ip, port, wait=1: port == 6466)
    with pytest.raises(TelevisionError, match="Depuración inalámbrica"):
        Television("adb", IP).connect()
    monkeypatch.setattr(television, "answers", lambda *where: False)
    with pytest.raises(TelevisionError, match="No encuentro la tele"):
        Television("adb", IP).connect()


def test_the_port_is_only_that_of_that_television():
    assert television.read_services(TOLD, television.CONNECT, IP) == [41234]
    assert television.read_services(TOLD, television.CONNECT, "192.168.1.3") == [35555]
    assert not television.read_services(TOLD, television.CONNECT, "92.168.1.3")


def test_a_computer_uses_the_television_of_the_home_where_it_is(con, monkeypatch):
    here = {"192.168.1.48": ("living", "Salón")}
    monkeypatch.setattr(televisions, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(televisions, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(televisions, "find_televisions", lambda address, port=0: list(here))
    shared = "SELECT value FROM settings WHERE key = 'tv_ip'"
    televisions.remember(con, "192.168.1.48")
    con.execute("INSERT INTO settings VALUES ('pairs', ?)", (json.dumps({"other": {}}),))
    con.commit()
    assert televisions.follow(con, "192.168.1.2") == ""

    here.clear()
    here[IP] = ("bedroom", "Dormitorio")  # in another home
    televisions.remember(con, IP)
    assert televisions.current(con) == IP
    assert con.execute(shared).fetchone() == ("192.168.1.48",)  # the others go on with theirs

    here.clear()
    assert televisions.follow(con, "192.168.1.2") == "" and televisions.current(con) == IP  # off
    here[IP] = ("somebody", "Otra")  # back at home, where that address is of another one
    here["192.168.1.60"] = ("living", "Salón")  # and the router changed the one of the house
    assert televisions.follow(con, "192.168.1.2") == "192.168.1.60"
    assert televisions.current(con) == "192.168.1.60"
    assert con.execute(shared).fetchone() == ("192.168.1.60",)


def test_a_television_that_came_from_another_computer_is_used_again_at_home(con, monkeypatch):
    here = {IP: ("bedroom", "Dormitorio")}
    monkeypatch.setattr(televisions, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(televisions, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(televisions, "find_televisions", lambda address, port=0: list(here))
    con.execute("INSERT INTO settings VALUES ('tv_ip', '192.168.1.48')")
    con.execute("INSERT INTO settings VALUES ('pairs', ?)", (json.dumps({"other": {}}),))
    con.commit()
    televisions.remember(con, IP)
    assert televisions.current(con) == IP
    here.clear()
    here["192.168.1.48"] = ("", "")  # it does not tell who it is
    assert televisions.follow(con, "192.168.1.2") == "192.168.1.48"


def test_the_list_says_where_each_television_is_and_how_it_is_called(con, monkeypatch):
    here = {IP: ("bedroom", "Dormitorio"), "192.168.1.34": ("living", "TV del salón")}
    monkeypatch.setattr(televisions, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(televisions, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(televisions, "find_network", lambda: "Casa")
    assert televisions.look(con) == []
    televisions.remember(con, IP)
    televisions.remember(con, "192.168.1.34")
    assert con.execute("SELECT value FROM settings WHERE key = 'tv_ip'").fetchone() == (IP,)
    televisions.rename(con, "bedroom", "  Habitación ")
    del here[IP]
    first, second = televisions.look(con)
    assert (first["name"], first["here"], first["network"]) == ("Habitación", False, "Casa")
    assert (second["name"], second["here"], second["current"]) == ("TV del salón", True, True)
    here[IP] = ("another", "Otra")  # with the same address, in another home
    assert not televisions.look(con)[0]["here"]
    here[IP] = ("bedroom", "Dormitorio")
    televisions.remember(con, IP)
    assert televisions.look(con)[0]["name"] == "Habitación"  # the name that the user gave it stays
    televisions.forget(con, "bedroom")
    assert [one["id"] for one in televisions.list_known(con)] == ["living"]
    assert not televisions.current(con)


def test_one_set_up_before_the_list_does_not_vanish_when_another_is_used(con, monkeypatch):
    here = {IP: ("bedroom", "Dormitorio")}
    monkeypatch.setattr(televisions, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(televisions, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(televisions, "find_televisions", lambda address, port=0: list(here))
    monkeypatch.setattr(televisions, "find_network", lambda: "Casa")
    with con:
        con.execute("INSERT INTO settings VALUES ('tv_ip', '192.168.1.48')")
        con.execute("INSERT INTO settings VALUES ('pairs', ?)", (json.dumps({"other": {}}),))
    televisions.remember(con, IP)
    assert {one["ip"] for one in televisions.list_known(con)} == {IP, "192.168.1.48"}
    televisions.rename(con, "", "Salón")
    old = next(one for one in televisions.look(con) if one["ip"] == "192.168.1.48")
    assert (old["name"], old["here"]) == ("Salón", False)
    here.clear()
    here["192.168.1.48"] = ("living", "TV")  # back at home, it is known which one it is
    televisions.follow(con, "192.168.1.2")
    televisions.follow(con, "192.168.1.2")
    known = {one["id"]: one["name"] for one in televisions.list_known(con)}
    assert known == {"bedroom": "Dormitorio", "living": "Salón"}


def test_one_that_the_router_moves_is_found_with_its_permission(con, monkeypatch):
    here = {IP: ("bedroom", "Dormitorio")}
    monkeypatch.setattr(televisions, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(televisions, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(televisions, "find_televisions", lambda address, port=0: list(here))
    monkeypatch.setattr(televisions, "find_network", lambda: "Casa")
    televisions.remember(con, IP)
    televisions.note_let(con, IP)
    here["192.168.1.77"] = here.pop(IP)
    asked = []

    def connect(ip: str):
        asked.append(ip)
        raise OSError

    televisions.Updates(connect, address=lambda: "192.168.1.2").look(con)
    assert asked == ["192.168.1.77"] and televisions.list_known(con)[0]["ip"] == "192.168.1.77"


def test_the_computers_of_the_house_know_the_same_televisions(tmp_path):
    from facefinder import db, sync

    one, two = (db.connect(tmp_path / f"{name}.db") for name in "ab")
    for con in (one, two):
        sync.turn_on(con)
    televisions._note(one, IP, "bedroom", "Dormitorio", "Casa")
    sync.read_message(two, sync.write_message(one))
    assert televisions.list_known(two) == televisions.list_known(one)
    televisions.rename(two, "bedroom", "Habitación")
    sync.read_message(one, sync.write_message(two))
    assert televisions.list_known(one)[0]["name"] == "Habitación"
    televisions.forget(one, "bedroom")
    sync.read_message(two, sync.write_message(one))
    assert not televisions.list_known(two)
    one.close()
    two.close()


def test_only_one_of_several_televisions_leads(saver, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("facefinder.saver.time.time", lambda: clock[0])
    assert saver.hear("a", 19) and not saver.hear("b", 18)
    assert saver.list_showing() == {"a": 19, "b": 18}
    clock[0] += 5
    assert saver.hear("a") and not saver.hear("b")
    clock[0] += 7  # the first one is off
    assert saver.hear("b") and not saver.hear("a")
    clock[0] += 60
    assert saver.list_showing() == {}


@pytest.mark.parametrize(
    ("build", "old"),
    [("PTT1.190515.001.S54", True), ("QTG3.200305", True), ("UTTA.260813.002", False),
     ("AP3A.1", False), ("", None)],
)  # fmt: skip
def test_the_guide_shows_the_menus_of_each_television(monkeypatch, build, old):
    told = {"build_info": {"system_build_number": build}} if build else {}
    answer = io.BytesIO(json.dumps(told).encode())
    monkeypatch.setattr(television.urllib.request, "urlopen", lambda *_, **more: answer)
    assert television.is_old(IP) is old


def test_the_television_of_another_home_is_offered_once(con, monkeypatch):
    here = {IP: ("bedroom", "Dormitorio")}
    monkeypatch.setattr(televisions, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(televisions, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(televisions, "find_televisions", lambda address, port=0: list(here))
    assert televisions.find_new(con, "192.168.1.2") is None  # nobody has used any yet
    televisions.remember(con, IP)
    here["192.168.1.48"] = ("living", "Salón")
    assert televisions.find_new(con, "192.168.1.2") is None  # there is one of those known
    del here[IP]
    found = televisions.find_new(con, "192.168.1.2")
    assert (found["ip"], found["name"]) == ("192.168.1.48", "Salón")
    televisions.turn_down(con, found["id"])
    assert televisions.find_new(con, "192.168.1.2") is None


def test_a_television_shows_only_the_time_until_the_photos_are_put_again(saver, con):
    con.execute("INSERT INTO settings VALUES ('tv_ip', ?)", (IP,))
    known = [{"id": "living", "ip": IP, "name": "Salón", "network": ""}]
    con.execute("INSERT INTO settings VALUES ('televisions', ?)", (json.dumps(known),))
    con.commit()
    wait_for_photos(saver)
    assert saver.hear(IP) and saver.watch(television=IP)["slide"]
    assert saver.rest(IP, True)  # it has the page open
    assert not saver.is_watched and not saver.list_showing()
    assert not saver.hear(IP)
    before = saver.watch(television=IP)
    assert before["hush"] and before["rests"] and not before["slide"] and not before["next"]
    assert saver._paused  # no photo is lost meanwhile
    assert [one["rests"] for one in saver.state()["teles"]] == [True]

    # Another one goes on with the photos, and the router gives the first one another address
    assert saver.hear("other") and saver.watch(television="other")["slide"]
    assert list(saver.list_showing()) == ["other"]
    televisions._note(con, "192.168.1.60", "living", "Salón")
    assert saver.rests("192.168.1.60")

    assert not saver.rest("192.168.1.60", False)  # that one has not asked for anything yet
    assert not saver.rests("192.168.1.60") and saver.watch(television="192.168.1.60")["slide"]
    with pytest.raises(ValueError):
        saver.rest("192.168.1.99", True)


class Told:
    """A television that goes to a computer, and only knows another one if it is told."""

    def __init__(self, goes_to: str, reaches: bool = True) -> None:
        self.goes_to, self.reaches, self.started = goes_to, reaches, []

    def start(self, address: str = "") -> None:
        self.started.append(address)
        self.goes_to = address or self.goes_to

    def asked(self, since: float) -> bool:
        return self.reaches and self.goes_to == "here"


def test_a_television_is_told_where_the_photos_are_if_it_goes_elsewhere(monkeypatch):
    monkeypatch.setattr(televisions, "ARRIVES", 0)
    ours = Told("here")
    televisions.put_photos(ours, "here", ours.asked)
    assert ours.started == [""]  # it does not forget the other computers
    lost = Told("the one that prepared it, which is off")
    televisions.put_photos(lost, "here", lost.asked)
    assert lost.started == ["", "here"]
    shut = Told("here", reaches=False)
    with pytest.raises(NotArrivingError, match="no consigue conectar"):
        televisions.put_photos(shut, "here", shut.asked)


def test_the_app_is_told_the_address_before_the_screensaver_starts(monkeypatch):
    said, has = [], {"app": True, "saver": television.DREAM}

    def shell(self, command: str) -> str:
        said.append(command)
        if "screensaver_components" in command:
            return has["saver"]
        return "" if has["app"] else "Error type 3"

    monkeypatch.setattr(Television, "_shell", shell)
    Television("adb", IP).start("http://192.168.1.2:8123/key/tv")
    assert "--es address 'http://192.168.1.2:8123/key/tv'" in said[1]
    assert "Somnambulator" in said[-1]
    has["saver"] = television.BACKDROP  # it would cover the photos
    Television("adb", IP).start("http://192.168.1.2:8123/key/tv")
    assert "Somnambulator" not in said[-1]
    has["app"] = False
    with pytest.raises(TelevisionError, match="le falta Facefinder"):
        Television("adb", IP).start("http://192.168.1.2:8123/key/tv")


def test_a_television_has_asked_only_if_it_was_since_then(saver, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("facefinder.saver.time.time", lambda: clock[0])
    saver.hear(IP)
    assert saver.has_asked(IP, 999) and not saver.has_asked(IP, 1001)
    assert not saver.has_asked("192.168.1.99", 999)


def test_a_television_with_no_network_is_not_looked_for_during_minutes(monkeypatch):
    monkeypatch.setattr(television, "answers", lambda ip, port, wait=1: False)
    asked = []
    monkeypatch.setattr(
        television.Television, "_run", lambda self, *args, **more: asked.append(args)
    )
    with pytest.raises(television.TelevisionError, match="No encuentro la tele"):
        television.Television("adb", IP).connect()
    assert not asked
