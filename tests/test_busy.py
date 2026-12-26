"""Several parts of the program write in the database at once, and none may fail for it."""

import sqlite3
import threading

import pytest

from facefinder import db
from facefinder.processing import Processor
from facefinder.stock import Stock


def test_one_that_reads_and_then_writes_waits_for_the_others(tmp_path):
    path = tmp_path / "faces.db"
    one, two = db.connect(path), db.connect(path)
    with one:
        one.execute("SAVEPOINT here")  # it is how share.py takes each photo
        one.execute("SELECT * FROM settings").fetchall()
        writes = threading.Thread(target=_write, args=(path, "other"))
        writes.start()  # before, it wrote now, and then the first one could not
        writes.join(0.3)
        assert writes.is_alive()
        one.execute("INSERT INTO settings VALUES ('own', 1)")
        one.execute("RELEASE here")
    writes.join(5)
    assert {row[0] for row in two.execute("SELECT key FROM settings")} >= {"own", "other"}


def _write(path, key):
    con = db.join(path)
    with con:
        con.execute("INSERT INTO settings VALUES (?, 1)", (key,))
    con.close()


def test_opening_the_database_waits_for_nobody(tmp_path, monkeypatch):
    path = tmp_path / "faces.db"
    one = db.connect(path)
    monkeypatch.setattr(db, "TURN", 0)
    with one:
        one.execute("INSERT INTO settings VALUES ('own', 1)")
        db.connect(path).close()


def test_many_at_once(tmp_path):
    path = tmp_path / "faces.db"
    db.connect(path).close()
    failed = []

    def add():
        con = db.join(path)
        try:
            for _ in range(40):
                with con:
                    row = con.execute("SELECT value FROM settings WHERE key = 'n'").fetchone()
                    row = ((row[0] if row else 0) + 1,)
                    con.execute("INSERT OR REPLACE INTO settings VALUES ('n', ?)", row)
        except sqlite3.OperationalError as error:
            failed.append(error)
        finally:
            con.close()

    threads = [threading.Thread(target=add) for _ in range(6)]
    [one.start() for one in threads]
    [one.join() for one in threads]
    total = db.connect(path).execute("SELECT value FROM settings WHERE key = 'n'").fetchone()
    assert not failed and int(total[0]) == 240


@pytest.mark.parametrize("busy", [2, 99])
def test_the_work_goes_on_when_the_database_was_busy(tmp_path, monkeypatch, busy):
    monkeypatch.setattr("facefinder.processing.BUSY", 0)
    path = tmp_path / "faces.db"
    work = Processor.__new__(Processor)
    work._database, work.error, work.state, work.queued = path, "", "idle", False
    work._stop, work._to_share, work._returned, work._corrected = threading.Event(), 0, 0, 0
    con, other = db.connect(path), db.connect(path)
    tries = []

    def go(own):
        tries.append(1)
        own.execute("PRAGMA busy_timeout = 0")
        if len(tries) <= busy:
            with other:
                own.execute("INSERT INTO settings VALUES ('own', 1)")
        own.execute("INSERT INTO settings VALUES ('own', 1)")
        own.commit()

    work._run(go)
    done = con.execute("SELECT 1 FROM settings WHERE key = 'own'").fetchone()
    assert (len(tries), bool(done), bool(work.error)) == ((3, True, False) if busy == 2 else
                                                         (5, False, True))  # fmt: skip


def test_a_new_database_is_opened_by_several_at_once(tmp_path):
    failed = []

    def go(stock, name):
        try:
            for n in range(5):
                stock.note_read(tmp_path / f"{name} {n}", 1, "hash", "picture")
        except sqlite3.OperationalError as error:
            failed.append(error)

    for turn in range(15):
        (tmp_path / str(turn)).mkdir()
        stock = Stock(tmp_path / str(turn) / "faces.db")
        threads = [threading.Thread(target=go, args=(stock, name)) for name in range(4)]
        [one.start() for one in threads]
        [one.join() for one in threads]
    assert not failed
