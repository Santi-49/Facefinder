"""Only what is new is told, and nothing is lost if somebody opens the program again."""

import json

from test_share import face, house  # noqa: F401

from facefinder import people, share
from facefinder.news import News


def cards(sent) -> list[int]:
    return [len(message["records"]) for message in sent]


def listen(house, monkeypatch):  # noqa: F811
    """Return the messages that go, and those that come."""
    sent, came, ask = [], [], share.Sharing._ask

    def heard(self, pair, path, body=None):
        answer = ask(self, pair, path, json.loads(json.dumps(body)))
        if path == "names":
            sent.append(body["message"])
            came.append(answer["message"])
        return answer

    monkeypatch.setattr(share.Sharing, "_ask", heard)
    return sent, came


def test_only_what_changes_is_told(house, monkeypatch):  # noqa: F811
    sent, came = listen(house, monkeypatch)
    house.bring()
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    for _ in range(3):
        house.two.sharing.round()
    assert sum(cards(sent)) + sum(cards(came)) >= 2 and "examples" in sent[0]
    assert "examples" not in sent[-1]
    sent.clear(), came.clear()
    people.move(house.two.con, [face(house.two, "b.png")], "Ben")
    house.two.sharing.round()
    assert cards(sent) == [2] and cards(came) == [0]  # who Ben is, and his face
    people.move(house.one.con, [face(house.one, "b.png")], "Berta")
    house.two.sharing.round()
    assert cards(sent[1:]) == [0] and cards(came[1:]) == [2]
    assert house.who(house.one) == house.who(house.two) == {
        ("2012/a.png", "Ana"), ("2012/b.png", "Berta")
    }  # fmt: skip


def test_whoever_opens_again_is_told_everything(house, monkeypatch):  # noqa: F811
    house.bring()
    people.move(house.one.con, [face(house.one, "a.png")], "Ana")
    house.two.sharing.round()
    house.two.sharing.round()
    sent, came = listen(house, monkeypatch)
    house.one.sharing._news = News()
    people.move(house.two.con, [face(house.two, "b.png")], "Ben")
    house.two.sharing.round()
    assert cards(sent)[0] >= 4 and cards(came)[0] >= 2


def test_what_did_not_arrive_is_told_again():
    one, two = News(), News()
    card = ["person", "x", {"name": "Ana"}, True, 1, "a"]
    message = {"from": "one", "records": [], "only": {}}
    answer = {"from": "two", "records": [card], "only": {}}
    for arrives in (False, True):
        asked, note = one.ask("two", "s", message)
        two.heard("one", asked)
        told = two.reply("one", asked, answer)
        assert told["records"] == [card]
        if arrives:
            one.answered(note, told)
    asked, note = one.ask("two", "s", message)
    two.heard("one", asked)
    assert two.reply("one", asked, answer)["records"] == []


def test_an_older_version_is_told_everything_each_time():
    news = News()
    message = {"from": "one", "records": [["person", "x", None, True, 1, "a"]], "only": {}}
    assert news.ask("two", "", message) == (message, None)
    news.heard("two", message)
    assert news.reply("two", message, message) == message


def test_what_begins_to_be_only_for_somebody_is_told_whole():
    news = News()
    card = ["face", "x:1", None, True, 1, "a"]
    message = {"from": "one", "records": [card], "only": {"photos": ["x"]}}
    asked, note = news.ask("two", "s", message)
    news.answered(note, {"records": []})
    assert not news.ask("two", "s", message)[0]["records"]
    assert news.ask("two", "s", message | {"only": {"photos": []}})[0]["records"] == [card]
