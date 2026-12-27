"""What an AI agent can do, and that it changes nothing without being told to."""

import argparse
import json
from types import SimpleNamespace

import pytest
from test_trips import HOME, ROME, SEGOVIA, shoot

from facefinder import agents, config, db, folders, people
from facefinder.cli import main
from facefinder.gallery import copy_photos


@pytest.fixture
def ask(con, family, tmp_path, monkeypatch):
    """Return a function that asks as an agent, with the library of 'family'."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "faces.db")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path / "models")

    def ask(*words):
        parser = argparse.ArgumentParser()
        agents.add_commands(parser)
        return agents.answer(parser.parse_args([str(word) for word in words]), con)

    return ask


def test_an_agent_finds_people_and_photos(con, family, ask):
    ana, ben = family
    assert {person["id"] for person in ask("people")["people"]} == {ana, ben}
    found = ask("search", "--person", ana, "--limit", 2)
    assert found["total"] == len(db.find_photos(con, [ana])) and len(found["photos"]) == 2
    assert "error" in ask("search", "--person", 999)
    assert "error" in ask("search", "--trip", "2020-01-01|2020-01-02|Roma")


def test_a_name_is_only_given_when_told_and_can_be_undone(con, family, ask):
    ana, ben = family
    before = [con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("people", "faces")]
    plan = ask("name", ana, "Ben")
    assert plan["joins"] == ben and not plan["applied"]
    assert [person.id for person in db.list_people(con)] == [ana, ben]
    assert ask("name", ana, "Ben", "--apply")["applied"]
    assert [person.id for person in db.list_people(con)] == [ben]
    assert not ask("undo")["applied"] and len(db.list_people(con)) == 1
    ask("undo", "--apply")
    after = [con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("people", "faces")]
    assert after == before
    assert "error" in ask("undo", "--apply")
    assert "error" in ask("name", ana, "Grupo 7", "--apply") and "error" in ask("name", ana, " ")


def test_photos_are_copied_out_but_never_among_those_of_the_user(ask, con, family, tmp_path):
    ana, _ = family
    photo = db.find_photos(con, [ana])[0]
    root = tmp_path / "mine"
    con.execute("UPDATE folders SET path = ?", (str(root),))
    for photo in db.find_photos(con, [ana]):
        photo.file.parent.mkdir(parents=True, exist_ok=True)
        photo.file.write_bytes(b"photo")
    before = sorted(root.rglob("*"))
    assert "error" in ask("export", root / "new", "--person", ana, "--apply")
    out = tmp_path / "out"
    plan = ask("export", out, "--person", ana)
    assert plan["to_copy"] == plan["photos"] > 0 and not out.exists()
    out.mkdir()
    kept = out / photo.path.replace("/", " - ")
    kept.write_bytes(b"something else")
    done = ask("export", out, "--person", ana, "--apply")
    assert done["to_copy"] == plan["photos"] and done["failed"] == 0
    assert len(list(out.iterdir())) == plan["photos"] + 1
    assert kept.read_bytes() == b"something else"
    assert sorted(root.rglob("*")) == before


def test_the_answer_can_be_left_in_a_file(con, ask, tmp_path, capsys):
    main(["agent", "--out", str(tmp_path / "answer.json"), "people"])
    assert len(json.loads((tmp_path / "answer.json").read_text("utf-8"))["people"]) == 2
    with pytest.raises(SystemExit):
        main(["agent", "--out", str(tmp_path / "photo.jpg"), "people"])
    main(["agent", "trips"])
    assert json.loads(capsys.readouterr().out) == {"trips": []}


def test_an_old_change_is_not_undone_on_top_of_somebody_else(con, family, ask):
    group = people.new_group(con)
    con.execute("UPDATE faces SET person_id = ? WHERE id = 1", (group,))
    con.commit()
    ask("name", group, "Eva", "--apply")
    again = people.new_group(con)  # it takes the name that was free
    con.commit()
    assert "error" in ask("undo", "--apply")
    con.execute("DELETE FROM people WHERE id = ?", (again,))
    con.commit()
    assert ask("undo", "--apply")["applied"]
    ask("name", group, "Ben", "--apply")
    con.execute("INSERT INTO people(id, name) VALUES (?, 'Lola')", (group,))
    con.commit()
    assert "error" in ask("undo", "--apply")


def test_nothing_is_written_among_the_photos_nor_on_top_of_another(con, ask, photos, tmp_path):
    folders.add_folder(con, photos)
    before = {path: path.read_bytes() for path in photos.rglob("*") if path.is_file()}
    with pytest.raises(SystemExit):
        main(["agent", "--out", str(photos / "one.jpg.json"), "people"])
    with pytest.raises(SystemExit):
        main(["find", "Ana", "--copy", str(photos / "2012")])
    assert {path: path.read_bytes() for path in photos.rglob("*") if path.is_file()} == before
    out = tmp_path / "out"
    twins = []
    for root, data in (("a", b"first"), ("b", b"the second")):
        file = tmp_path / root / "one.jpg"
        file.parent.mkdir()
        file.write_bytes(data)
        twins.append(SimpleNamespace(path="one.jpg", file=file, size=len(data), is_away=False))
    for _ in range(2):
        assert copy_photos(twins, out) == 0
    assert sorted(path.read_bytes() for path in out.iterdir()) == [b"first", b"the second"]


def test_the_copies_are_not_left_among_the_photos_even_if_they_are_in_pictures(
    con, tmp_path, monkeypatch
):
    pictures = tmp_path / "Pictures"
    pictures.mkdir()
    monkeypatch.setattr(folders, "EXPORT_DIR", pictures / "Facefinder")
    monkeypatch.setattr(folders.Path, "home", lambda: tmp_path)
    assert folders.place_for_copies(con, "Ana") == pictures / "Facefinder/Ana"
    folders.add_folder(con, pictures)
    assert folders.place_for_copies(con, "Ana") == tmp_path / "Facefinder/Ana"
    (tmp_path / "Facefinder/Ana").mkdir(parents=True)  # an old copy, that is now of the user
    folders.add_folder(con, tmp_path / "Facefinder/Ana")
    with pytest.raises(ValueError, match="no se escribe"):
        folders.place_for_copies(con, "Ana")
    assert folders.clean_name("../a:b") == "ab" and folders.clean_name("..") == "Fotos"


def test_an_agent_arranges_the_trips(con, ask, tmp_path) -> None:
    for month in range(1, 13):
        shoot(con, f"2018-{month:02}-05", HOME, 2)
    rome = shoot(con, "2018-08-10", ROME, 6) + shoot(con, "2018-08-12", ROME, 5)
    outing = shoot(con, "2018-10-20", SEGOVIA, 7)
    day, trip = ask("trips")["trips"]
    assert (trip["photos"], day["photos"], trip["labels"]) == (11, 7, ["Viaje"])

    def titles() -> list[tuple[str, int]]:
        return [(one["title"], one["photos"]) for one in ask("trips")["trips"]]

    was = titles()
    split = "trip-put", "--trip", trip["key"], "--from-day", "2018-08-12", "--new", "Playa"
    for words in (
        split,
        ("trip-join", trip["key"], day["key"]),
        ("trip-name", trip["key"], "Verano"),
        ("trip-labels", trip["key"], "Mar"),
        ("trip-remove", day["key"]),
        ("trip-put", "--photo", outing[0], "--into", trip["key"]),
    ):
        plan = ask(*words)
        assert plan["applied"] is False and titles() == was  # it only rehearses
        assert ask(*words, "--apply")["applied"] is True
        assert ask("trips")["trips"] != [day, trip]
        assert ask("undo")["applied"] is False
        assert ask("undo", "--apply")["applied"] is True
        assert ask("trips")["trips"] == [day, trip]

    made = ask(*split, "--apply")["into"]["key"]
    assert sorted(titles()) == [("Playa", 5), ("Roma", 6), ("Segovia", 7)]
    ask("trip-join", trip["key"], made, "--apply")
    assert sorted(titles()) == [("Roma", 11), ("Segovia", 7)]
    ask("trip-put", "--photo", rome[0], "--none", "--apply")
    con.execute("DELETE FROM trip_photos WHERE photo_id = ?", (rome[0],))  # the user, meanwhile
    con.commit()
    assert "changed since then" in ask("undo", "--apply")["error"]
    for words in (
        ("trip-name", "nothing", "Verano"),
        ("trip-name", trip["key"], " "),
        ("trip-join", trip["key"], trip["key"]),
        ("trip-put", "--none"),
        ("trip-put", "--photo", 9999, "--none"),
        ("trip-put", "--photo", outing[0], "--new", " "),
        ("trip-put", "--photo", outing[0], "--from-day", "2018-01-01", "--none"),
        ("trip-put", "--trip", trip["key"], "--from-day", "2020-01-01", "--none"),
    ):
        assert "error" in ask(*words, "--apply"), words
