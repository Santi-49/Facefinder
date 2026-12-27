"""A folder can be shared with only some computers of the house, and they tell nobody."""

import json
import shutil
import threading
from types import SimpleNamespace

import pytest
from conftest import FakeEngine, FakeLooker
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_share import face

from facefinder import db, disk, people, share, sync
from facefinder.folders import add_folder
from facefinder.index import index_photos, scan_folders
from facefinder.media import Media


class Three:
    """The first one processed a party, which is in a folder of its own."""

    def __init__(self, tmp_path, photos, monkeypatch):
        self.old, self.heard = (
            set(),
            [],
        )  # versions without this, and all that goes from one to other
        self.all = {
            name: self.computer(tmp_path / name, photos) for name in ("one", "two", "three")
        }
        self.one, self.two, self.three = self.all.values()
        party = tmp_path / "one" / "party"
        party.mkdir()
        shutil.copy(photos / "2012" / "b.png", party / "party.png")
        with open(party / "party.png", "ab") as file:
            file.write(b"other")
        self.party = party / "party.png"
        add_folder(self.one.con, party)
        scan_folders(self.one.con)
        list(index_photos(self.one.con, FakeEngine(), FakeLooker(), self.one.media))
        people.move(self.one.con, [face(self.one, "party.png")], "Secreta")
        people.move(self.one.con, [face(self.one, "a.png")], "Ana")
        self.folder = self.one.con.execute(
            "SELECT id FROM folders WHERE path LIKE '%party'"
        ).fetchone()[0]
        self.hash = self.one.con.execute(
            "SELECT p.hash FROM photos p JOIN files f ON f.photo_id = p.id"
            " WHERE f.path = 'party.png'"
        ).fetchone()[0].hex()  # fmt: skip
        webs = {}
        for name, computer in self.all.items():
            app = FastAPI()
            app.include_router(computer.sharing.door())
            webs[name] = TestClient(app)

        def ask(sharing, pair, path, body=None):
            here = next(n for n, one in self.all.items() if one.sharing is sharing)
            if here in self.old:
                path = path.replace("&keeps=1", "").replace("?keeps=1", "")
            place = f"/compartir/{pair['key']}/{path}"
            web = webs[pair["name"]]
            answer = web.get(place) if body is None else web.post(place, json=body)
            if answer.status_code != 200:
                raise share.ShareError(str(answer.status_code))
            self.heard += [(here, answer.text), (pair["name"], json.dumps(body))]
            told = answer.json()
            if pair["name"] in self.old and isinstance(told, dict):
                told.pop("keeps", None)
            return told

        monkeypatch.setattr(share.Sharing, "_ask", ask)
        for calls, answers in (("two", "one"), ("three", "one"), ("three", "two"), ("one", "two")):
            if answers not in self.all[calls].sharing.pairs():
                key = self.all[answers].sharing.let(calls, calls)
                self.all[calls].sharing.keep(answers, answers, "192.0.2.1", key)

    def computer(self, place, photos):
        folder = place / "mine" / "fotos"
        shutil.copytree(photos, folder)
        con = db.connect(place / "faces.db")
        add_folder(con, folder)
        media = Media(place / "faces.db", place / "cache")
        sharing = share.Sharing(place / "faces.db", media)
        return SimpleNamespace(con=con, media=media, folder=folder, sharing=sharing)

    def give_file(self, *computers):
        for one in computers:
            shutil.copy(self.party, one.folder / "party.png")
            scan_folders(one.con)

    def meet(self):
        for _ in range(3):
            for one in self.all.values():
                one.sharing._decided.clear()
                one.sharing._stocked.clear()
                one.sharing._tried.clear()
                one.sharing.round()
                one.sharing.bring(one.con, threading.Event(), lambda con: None)

    def knows(self, name) -> bool:
        told = " ".join(text for who, text in self.heard if who == name)
        return "Secreta" in told or self.hash in told


@pytest.fixture
def three(tmp_path, photos, monkeypatch):
    monkeypatch.setattr("facefinder.stock.ROOM", 0)
    made = Three(tmp_path, photos, monkeypatch)
    yield made
    for one in made.all.values():
        one.con.close()


def names(computer) -> set[str]:
    rows = computer.con.execute(
        "SELECT n.name FROM faces f JOIN people n ON n.id = f.person_id"
        " JOIN files x ON x.photo_id = f.photo_id WHERE x.path LIKE '%party.png'"
    )
    return {name for (name,) in rows}


def test_what_is_only_for_one_does_not_reach_the_other_through_it(three, monkeypatch):
    three.one.sharing.share_with(three.folder, ["two"])
    three.give_file(three.two, three.three)
    three.meet()
    assert names(three.two) == {"Secreta"}
    assert three.knows("two") and not three.knows("three") and not names(three.three)
    # What two decides goes back to the one that told it, and to nobody else
    people.move(three.two.con, [face(three.two, "party.png")], "Otra Secreta")
    three.meet()
    assert names(three.one) == {"Otra Secreta"}
    print(
        "LEAK",
        [
            (
                t[:0],
                [x for x in t.split(chr(34)) if "Secreta" in x][:4],
                t[max(0, t.find("Secreta") - 300) : t.find("Secreta") + 150]
                if "Secreta" in t
                else (t[:60], t[max(0, t.find(three.hash) - 200) : t.find(three.hash) + 100]),
            )
            for w, t in three.heard
            if w == "three" and ("Secreta" in t or three.hash in t)
        ][:2],
    )
    assert not three.knows("three") and "Otra" not in str(
        [text for who, text in three.heard if who == "three"]
    )
    # Nor to the disk of the television, that is of all the house
    saver = SimpleNamespace(
        database=three.two.folder.parents[1] / "faces.db", disk_folders={}, disk_search={},
        disk_original=False, disk_people=[], disk_most=0,
        usual_photos=lambda now, search: [
            SimpleNamespace(id=i, duration=0) for i, in three.two.con.execute(
                "SELECT id FROM photos WHERE hash NOTNULL")],
    )  # fmt: skip
    assert three.hash[:24] + ".jpg" not in disk.list_wanted(saver)


def test_when_it_is_for_all_the_house_it_reaches_everybody(three):
    three.one.sharing.share_with(three.folder, ["two"])
    three.give_file(three.two, three.three)
    three.meet()
    assert three.one.sharing.shared_with(three.folder) == ["two"]
    three.one.sharing.share_with(three.folder, None)
    three.meet()
    assert three.one.sharing.shared_with(three.folder) is None
    assert names(three.three) == {"Secreta"}
    assert not three.two.con.execute("SELECT 1 FROM kept_here WHERE kind = 'person'").fetchall()


def test_when_it_is_not_for_it_any_more_it_still_tells_nobody(three):
    three.one.sharing.share_with(three.folder, ["two"])
    three.give_file(three.two, three.three)
    three.meet()
    three.one.sharing.share_with(three.folder, [])
    three.meet()
    assert names(three.two) == {"Secreta"}  # what it knew stays there
    assert not three.knows("three")


def test_what_is_kept_for_later_is_not_told_either(three):
    three.one.sharing.share_with(three.folder, ["two"])
    three.meet()  # two does not have the file yet
    assert three.knows("two") and not three.knows("three")
    three.give_file(three.two, three.three)
    three.meet()
    assert names(three.two) == {"Secreta"} and not three.knows("three")


def test_a_version_that_would_tell_the_others_is_told_nothing(three):
    three.old.add("two")
    three.one.sharing.share_with(three.folder, ["two"])
    three.give_file(three.two, three.three)
    three.meet()
    assert not three.one.sharing.keeps("two")
    assert not three.knows("two") and not three.knows("three")


def test_a_photo_that_was_already_here_is_not_affected(three):
    three.give_file(three.two)
    list(index_photos(three.two.con, FakeEngine(), FakeLooker(), three.two.media))
    three.one.sharing.share_with(three.folder, ["two"])
    three.meet()
    assert three.hash not in sync.find_private(three.two.con)[0]
