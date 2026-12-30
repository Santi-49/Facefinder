"""Three computers that share at the same time: nobody waits for the others, and nothing is lost."""

import threading

import pytest
from test_only_some import Three

from facefinder import share


@pytest.fixture
def ring(tmp_path, photos, monkeypatch):
    """Each computer asks the next one, and the last one the first."""
    made = Three(tmp_path, photos, monkeypatch)
    for one in made.all.values():
        for other in list(one.sharing.pairs()):
            one.sharing.part(other)
    for calls, answers in (("one", "two"), ("two", "three"), ("three", "one")):
        key = made.all[answers].sharing.let(calls, calls)
        made.all[calls].sharing.keep(answers, answers, "192.0.2.1", key)
    yield made
    for one in made.all.values():
        one.con.close()


def names(computer) -> set[str]:
    return {name for (name,) in computer.con.execute("SELECT name FROM people")}


def exchange(computer) -> None:
    sharing = computer.sharing
    ((other, pair),) = [(k, p) for k, p in sharing.pairs().items() if p["calls"]]
    pair |= sharing._ask(pair, "mark")
    sharing._exchange(computer.con, other, pair)


def test_nobody_waits_for_each_other(ring, monkeypatch):
    together, ask = threading.Barrier(3), share.Sharing._ask

    def at_once(self, pair, path, body=None):
        if path == "names":
            together.wait(10)  # the three have something to say, and nobody has answered yet
        return ask(self, pair, path, body)

    monkeypatch.setattr(share.Sharing, "_ask", at_once)
    done = []

    def work(sharing) -> None:
        con = sharing._open()
        ((other, pair),) = [(k, p) for k, p in sharing.pairs().items() if p["calls"]]
        pair |= ask(sharing, pair, "mark")
        sharing._exchange(con, other, pair)
        con.close()
        done.append(1)

    threads = [
        threading.Thread(target=work, args=(one.sharing,), daemon=True) for one in ring.all.values()
    ]
    for one in threads:
        one.start()
    for one in threads:
        one.join(15)
    assert len(done) == 3


@pytest.mark.parametrize("where", ["two", "three"])
def test_what_is_named_during_an_exchange_is_told_in_the_next(ring, monkeypatch, where):
    """In the one that asks, or in the one that has just answered."""
    asks, answers = ring.two, ring.three
    for _ in range(3):
        exchange(asks)
    ask, named = share.Sharing._ask, []

    def meanwhile(self, pair, path, body=None):
        answer = ask(self, pair, path, body)
        if path == "names" and not named:
            named.append(1)
            one = ring.all[where]
            with one.con:
                one.con.execute("INSERT INTO people (name) VALUES ('Eva')")
        return answer

    monkeypatch.setattr(share.Sharing, "_ask", meanwhile)
    with asks.con:
        asks.con.execute("INSERT INTO people (name) VALUES ('Leo')")
    for _ in range(3):
        exchange(asks)
    assert named and {"Leo", "Eva"} <= names(asks) & names(answers)
