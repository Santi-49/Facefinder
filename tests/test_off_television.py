import asyncio
from types import SimpleNamespace

from facefinder import off_television
from facefinder.shell import photo_tile


def test_photos_are_taken_out_of_the_television_and_put_back(con, saver, tmp_path, monkeypatch):
    con.execute("UPDATE photos SET stack = 1 WHERE id IN (1, 2)")  # almost equal
    con.commit()
    told, marked = [], []

    async def now(work):
        return work()

    monkeypatch.setattr(off_television.run, "io_bound", now)
    monkeypatch.setattr(off_television.background_tasks, "create", asyncio.run)
    monkeypatch.setattr(off_television, "tell", lambda *args: told.append(args))

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    page = SimpleNamespace(context=SimpleNamespace(client=Client()), run_javascript=marked.append)
    monkeypatch.setattr(off_television, "ui", page)
    lib = SimpleNamespace(con=con, saver=saver, database=tmp_path / "faces.db")

    def turn(*photos):
        asyncio.run(off_television.turn(lib, list(photos)))
        return off_television.find(con)

    assert off_television.text(lib, [1]) == "No sacar en la tele"
    assert turn(1) == {1, 2}
    assert marked == ["markOff([1], true)"]
    assert off_television.text(lib, [2]) == "Volver a sacar en la tele"
    assert turn(1, 5) == {1, 2, 5}  # some were in: all of them go out
    told[-1][2]()  # undo touches only what changed
    assert off_television.find(con) == {1, 2}
    assert turn(2) == set()  # the mark was in the other one


def test_without_the_screensaver_nothing_is_out(con):
    assert off_television.find(con) == set()


def test_a_tile_says_that_it_is_out():
    photo = SimpleNamespace(id=12, duration=None, is_away=False)
    from facefinder.reach import Reach

    lib = SimpleNamespace(reach=Reach())
    assert photo_tile(lib, photo, 3, True) == "-12x3"
    assert photo_tile(lib, photo) == "12"
    lib.reach._of[12] = lib.reach._number(["disk:3C"])  # which is not plugged in
    assert photo_tile(lib, photo, 1, True) == "-c0_12"
    assert lib.reach.list_closed(lambda place: False) == [0]
    assert lib.reach.list_closed(lambda place: True) == []
