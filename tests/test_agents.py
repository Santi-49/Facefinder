"""What an AI agent can do, and that it changes nothing without being told to."""

import argparse
import json

import pytest

from facefinder import agents, config, db
from facefinder.cli import main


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
    assert done["to_copy"] == plan["photos"] - 1 and done["failed"] == 0
    assert len(list(out.iterdir())) == plan["photos"]
    assert kept.read_bytes() == b"something else"
    assert sorted(root.rglob("*")) == before


def test_the_answer_can_be_left_in_a_file(con, ask, tmp_path, capsys):
    main(["agent", "--out", str(tmp_path / "answer.json"), "people"])
    assert len(json.loads((tmp_path / "answer.json").read_text("utf-8"))["people"]) == 2
    with pytest.raises(SystemExit):
        main(["agent", "--out", str(tmp_path / "photo.jpg"), "people"])
    main(["agent", "trips"])
    assert json.loads(capsys.readouterr().out) == {"trips": []}
