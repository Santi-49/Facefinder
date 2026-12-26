"""Televisions that let the computer in with a code, and a computer that goes to another home."""

import json

import pytest

from facefinder import television
from facefinder.television import NotPairedError, Television, TelevisionError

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
    monkeypatch.setattr(television, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(television, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(television, "find_televisions", lambda address, port=0: list(here))
    shared = "SELECT value FROM settings WHERE key = 'tv_ip'"
    television.remember(con, "192.168.1.48")
    con.execute("INSERT INTO settings VALUES ('pairs', ?)", (json.dumps({"other": {}}),))
    con.commit()
    assert television.follow(con, "192.168.1.2") == ""

    here.clear()
    here[IP] = ("bedroom", "Dormitorio")  # in another home
    television.remember(con, IP)
    assert television.current(con) == IP
    assert con.execute(shared).fetchone() == ("192.168.1.48",)  # the others go on with theirs

    here.clear()
    assert television.follow(con, "192.168.1.2") == "" and television.current(con) == IP  # off
    here[IP] = ("somebody", "Otra")  # back at home, where that address is of another one
    here["192.168.1.60"] = ("living", "Salón")  # and the router changed the one of the house
    assert television.follow(con, "192.168.1.2") == "192.168.1.60"
    assert television.current(con) == "192.168.1.60"
    assert con.execute(shared).fetchone() == ("192.168.1.60",)


def test_a_television_that_came_from_another_computer_is_used_again_at_home(con, monkeypatch):
    here = {IP: ("bedroom", "Dormitorio")}
    monkeypatch.setattr(television, "ask_name", lambda ip: here.get(ip, ("", "")))
    monkeypatch.setattr(television, "answers", lambda ip, port, wait=1: ip in here)
    monkeypatch.setattr(television, "find_televisions", lambda address, port=0: list(here))
    con.execute("INSERT INTO settings VALUES ('tv_ip', '192.168.1.48')")
    con.execute("INSERT INTO settings VALUES ('pairs', ?)", (json.dumps({"other": {}}),))
    con.commit()
    television.remember(con, IP)
    assert television.current(con) == IP
    here.clear()
    here["192.168.1.48"] = ("", "")  # it does not tell who it is
    assert television.follow(con, "192.168.1.2") == "192.168.1.48"
