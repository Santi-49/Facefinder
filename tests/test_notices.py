import asyncio
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as xml

import pytest

from facefinder import db, idle, notices, remind, toast, watch
from facefinder.backup_page import Copier
from facefinder.notices import Button, Notice, Notices
from facefinder.watch import Watch


class Clock:
    def __init__(self, hour: int) -> None:
        self.at = datetime(2026, 12, 30, hour).timestamp()

    def __call__(self) -> float:
        return self.at


@pytest.fixture
def desk(tmp_path):
    """A desk where nobody looks at the program, at midday."""
    con = db.connect(tmp_path / "faces.db")
    shown, clock = [], Clock(12)
    here = SimpleNamespace(con=con, shown=shown, clock=clock, seen=False, came=0)

    def come() -> None:
        here.came += 1

    here.notices = Notices(
        con, lambda notice, ticket: shown.append((notice, ticket)), lambda: here.seen, come, clock
    )
    return here


def notice(kind: str = "copied", do=None) -> Notice:
    return Notice(kind, f"About {kind}", "", (Button("Do it", do), Button("No")))


def test_nothing_is_told_to_who_is_looking(desk):
    desk.seen = True
    desk.notices.tell(notice(), urgent=True)
    assert not desk.notices.suggest(notice("process"), 0)
    assert not desk.shown


def test_the_night_waits_for_the_morning_in_only_one(desk):
    desk.clock.at = Clock(2).at
    desk.notices.tell(notice("copied"))
    desk.notices.tell(notice("processed"))
    desk.notices.tell(notice("ending"), urgent=True)
    desk.notices.wake()
    assert [told.kind for told, _ in desk.shown] == ["ending"]
    desk.clock.at = Clock(9).at
    desk.notices.wake()
    desk.notices.wake()
    assert [told.kind for told, _ in desk.shown] == ["ending", "night"]
    assert "About copied" in desk.shown[-1][0].text and "About processed" in desk.shown[-1][0].text


def test_there_are_few_ideas_and_each_one_can_be_silenced(desk):
    assert desk.notices.suggest(notice("process"), 7 * notices.DAY)
    assert not desk.notices.suggest(notice("process"), 7 * notices.DAY)
    assert desk.notices.suggest(notice("bring"), 0)
    assert not desk.notices.suggest(notice("name"), 0), "two a day are enough"
    told, ticket = desk.shown[0]
    assert told.buttons[-1].text == "No avisar más de esto"
    assert asyncio.run(desk.notices.press(ticket, len(told.buttons) - 1))
    desk.clock.at += 30 * notices.DAY
    assert not desk.notices.suggest(notice("process"), 0)
    notices.set_wanted(desk.con, notices.IDEAS, True)
    assert desk.notices.suggest(notice("process"), 0)


def test_a_group_can_be_turned_off(desk):
    notices.set_wanted(desk.con, notices.TASKS, False)
    desk.notices.tell(notice(), urgent=True)
    assert not desk.shown


def test_a_button_works_once_and_only_with_its_number(desk):
    done = []
    desk.notices.tell(notice(do=lambda: done.append(1)))
    ticket = desk.shown[0][1]
    assert not asyncio.run(desk.notices.press("0" * 16, 0))
    assert asyncio.run(desk.notices.press(ticket, 0))
    assert not asyncio.run(desk.notices.press(ticket, 0))
    assert done == [1]


def test_pressing_a_notice_with_nothing_to_do_opens_the_program(desk):
    desk.notices.tell(notice())
    assert asyncio.run(desk.notices.press(desk.shown[0][1], 0))
    assert desk.came == 1


def test_what_windows_gets_cannot_be_broken_by_a_name():
    written = toast.write('El de "Ana" <&>', "a\nb", [("Sí", True), ("No", False)], "ab" * 8)
    root = xml.fromstring(written)
    assert [text.text for text in root.iter("text")] == ['El de "Ana" <&>', "a\nb"]
    first, second = root.iter("action")
    assert first.get("arguments") == f"facefinder:{'ab' * 8}/0" == root.get("launch")
    assert (second.get("activationType"), second.get("arguments")) == ("system", "dismiss")


@pytest.mark.parametrize(
    ("address", "asked"),
    [
        (f"facefinder:{'ab' * 8}/1", f"/facefinder/aviso/{'ab' * 8}/1"),
        ("facefinder:../../saver/on", "/facefinder/ven"),
        ("facefinder:", "/facefinder/ven"),
    ],
)
def test_an_address_only_carries_a_number(address, asked, tmp_path, monkeypatch):
    calls = []

    class Browser:
        def open(self, url, data, timeout):
            calls.append(url)
            raise OSError

    monkeypatch.setattr(toast.config, "CACHE_DIR", tmp_path)
    (tmp_path / toast.config.DOOR).write_text("8123")
    monkeypatch.setattr(toast.urllib.request, "build_opener", lambda *_: Browser())
    assert not toast.pass_on(address)
    assert calls == [f"http://127.0.0.1:8123{asked}"]


@pytest.fixture
def house(desk, tmp_path):
    """The program, with nothing going on."""
    work = SimpleNamespace(
        running=False, is_alone_here=False, state="idle", error="", paused=False,
        work=(0, 0, 0), counts={db.DONE: 0, db.PENDING: 0}, start=lambda: None,
    )  # fmt: skip
    show = SimpleNamespace(on=True, guests=[], since=0.0, until=0.0)
    saver = SimpleNamespace(settings=show, is_watched=True, stayed=[])
    saver.stay_until = saver.stayed.append
    lib = SimpleNamespace(
        con=desk.con, work=work, sharing=None, doors=None, copier=None, filler=None,
        reminder=None, corrected=None, absent=[], put_off=0, database=tmp_path / "faces.db",
        asks_to_process=lambda: True, people=list,
        should_stay_awake=lambda: lib.is_copying(),
        is_copying=lambda: any(one and one.running for one in (lib.copier, lib.filler)),
    )  # fmt: skip
    went = []
    desk.lib, desk.saver, desk.went = lib, saver, went
    desk.watch = Watch(lib, saver, desk.notices, went.append)
    return desk


def look(house) -> list[str]:
    """Look once, and return the titles of what was told."""
    house.shown.clear()
    asyncio.run(house.watch.look())
    return [told.title for told, _ in house.shown]


def press(house, number: int = 0) -> None:
    asyncio.run(house.notices.press(house.shown[-1][1], number))


def process(house, monkeypatch, **ends) -> list[str]:
    work = house.lib.work
    work.running, work.state = True, "indexing"
    look(house)
    house.watch._began = (house.watch._began[0] - 1000, *house.watch._began[1:])
    work.running, work.counts = False, {db.DONE: 1240, db.PENDING: 0}
    for name, value in ends.items():
        setattr(work, name, value)
    return look(house)


def test_the_end_of_a_long_processing_is_told_once(house, monkeypatch):
    assert process(house, monkeypatch) == ["Ya está: 1.240 fotos procesadas"]
    press(house)
    assert house.went == ["/"]
    assert look(house) == []


def test_what_the_user_stops_or_did_not_ask_for_is_not_told(house, monkeypatch):
    assert process(house, monkeypatch, paused=True) == []
    house.lib.work.is_alone_here = house.lib.work.running = True
    assert look(house) == []
    house.lib.work.running = False
    assert look(house) == []


def test_a_processing_that_fails_is_told(house, monkeypatch):
    told = process(house, monkeypatch, error="No queda sitio en el disco.")
    assert told == ["Se ha parado el procesado de tus fotos"]


def finish(house, copier, work) -> list[str]:
    copier._start(work, 0)
    look(house)
    copier._thread.join()
    began, ended = house.watch._copies.get(id(copier), (0, 0))
    house.watch._copies[id(copier)] = (time.monotonic() - 1000, 0 if ended else ended)
    return look(house)


def test_a_copy_that_ends_or_is_cut_is_told_but_not_one_that_is_stopped(house):
    copier = house.lib.copier = Copier(house.lib.database)
    look(house)
    assert finish(house, copier, lambda con: None) == ["La copia ha terminado"]

    def cut(con) -> None:
        raise watch.backup.BackupError("El disco se ha desconectado.")

    copier = house.lib.copier = Copier(house.lib.database)
    look(house)
    assert finish(house, copier, cut) == ["La copia se ha parado"]
    assert house.shown[-1][0].text == "El disco se ha desconectado."

    def stop(con) -> None:
        raise KeyboardInterrupt

    copier = house.lib.copier = Copier(house.lib.database)
    look(house)
    assert finish(house, copier, stop) == []


def test_another_computer_is_told_once_and_can_wait(house):
    answers = []
    other = SimpleNamespace(name="EQUIPO", computer="abc")
    house.lib.doors = SimpleNamespace(
        waiting=lambda: ("ticket", other), answer=lambda *told: answers.append(told)
    )
    assert look(house) == ["EQUIPO quiere unirse a tu casa"]
    press(house, 1)
    assert answers == [("ticket", False)]
    assert look(house) == []


def test_the_guests_are_told_before_they_come_and_before_they_go(house, monkeypatch):
    show, now = house.saver.settings, time.time()
    show.guests, show.since, show.until = [1], now + 3 * 3600, now + 6 * 3600
    assert look(house) == [] and not house.watch._awake.on
    show.since = now + 3000
    assert look(house) == [] and house.watch._awake.on, "it is kept awake an hour before"
    show.since = now + 840
    assert look(house) == ["Los invitados llegan en 14 minutos"]
    assert look(house) == []
    show.since, show.until = now - 7200, now + 600
    assert look(house) == ["La visita acaba en 10 minutos"]
    press(house)
    assert house.saver.stayed == [show.until + 3600]
    show.until += 3600
    assert look(house) == [] and house.watch._awake.on
    show.guests = []
    assert look(house) == [] and not house.watch._awake.on


def test_the_guests_only_matter_where_the_photos_are(house):
    show, now = house.saver.settings, time.time()
    show.guests, show.since, show.until = [1], now + 600, now + 7200
    house.lib.sharing = SimpleNamespace(elsewhere=lambda: ("id", "Otro"))
    assert look(house) == [] and not house.watch._awake.on


def test_a_laptop_without_power_is_told_once_in_a_visit(house, monkeypatch):
    show, now = house.saver.settings, time.time()
    show.guests, show.since, show.until = [1], now - 60, now + 7200
    monkeypatch.setattr(idle, "has_battery", lambda: True)
    monkeypatch.setattr(idle, "is_plugged", lambda: False)
    assert look(house) == ["Enchufa el ordenador"]
    assert look(house) == []


def test_it_can_be_kept_awake_on_any_day(house):
    assert look(house) == [] and not house.watch._awake.on
    watch.awake.set_wanted(house.con, True)
    assert look(house) == [] and house.watch._awake.on
    house.saver.is_watched = False
    assert look(house) == [] and not house.watch._awake.on


def test_it_does_not_sleep_in_the_middle_of_a_copy(house, monkeypatch):
    house.saver.settings.on = False
    copier = house.lib.copier = SimpleNamespace(running=True, ended=0)
    assert look(house) == [] and house.watch._awake.on
    monkeypatch.setattr(idle, "is_plugged", lambda: False)
    assert look(house) == [] and not house.watch._awake.on, "the battery would run out"
    monkeypatch.setattr(idle, "is_plugged", lambda: True)
    copier.running = False
    assert look(house) == [] and not house.watch._awake.on


def test_the_disk_of_the_backup_is_told_when_it_is_plugged_in(house):
    told = remind.Reminder(remind.BACKUP, True, "El disco está", "Hay 340 fotos.", "/disco?ahora=1")
    house.lib.reminder = told
    assert look(house) == ["El disco está"]
    press(house)  # where it was is not known, so it has to be looked at
    assert house.went == ["/disco?ahora=1"]
    house.lib.reminder = None
    assert look(house) == []
    house.lib.reminder = told
    assert look(house) == [], "it was told today"


def test_saving_begins_without_opening_the_program(house, tmp_path, monkeypatch):
    disk, begun = tmp_path / "disk", []
    disk.mkdir()
    remind.note(house.con, remind.BACKUP, str(disk), 0)
    house.lib.media = SimpleNamespace(away=None)
    monkeypatch.setattr(
        Copier, "copy", lambda self, plan, whole: begun.append((plan.folder, whole))
    )
    house.lib.reminder = remind.Reminder(remind.BACKUP, True, "El disco está", "", "/copia")
    look(house)
    press(house)
    assert begun == [(disk / "Copia de Facefinder", True)] and not house.went


def think(house) -> list[str]:
    house.watch._thought = -1e9
    return look(house)


def test_only_many_new_photos_are_an_idea(house):
    look(house)
    house.lib.work.counts[db.PENDING] = 199
    assert think(house) == []
    house.lib.work.counts[db.PENDING] = 260
    assert think(house) == ["Hay 260 fotos nuevas sin procesar"]
    press(house, 1)
    assert house.lib.put_off == 260


def test_names_are_asked_for_only_to_who_has_forgotten(house, monkeypatch):
    def person(name: str, photos: int) -> SimpleNamespace:
        return SimpleNamespace(name=name, photos=photos, hidden=False)

    some = [person(f"Grupo {i}", 50) for i in range(6)]
    house.lib.people = lambda: [person("Ana", 300), *some]
    assert think(house) == []  # it begins to count
    assert think(house) == []
    now = time.time()
    monkeypatch.setattr(watch.time, "time", lambda: now + 15 * notices.DAY)
    assert think(house) == ["Pon nombre a más gente"]
    house.clock.at += 40 * notices.DAY
    house.lib.people = lambda: [person("Ana", 3000), *some]
    assert think(house) == [], "almost everybody has a name"


def test_the_plug_of_a_disk_is_not_asked_for_in_a_folder():
    assert not watch.drives.is_external(Path("/tmp"))


def remember(house) -> list[str]:
    house.watch._thought = -1e9
    return look(house)


def test_a_day_like_this_is_told_only_if_it_is_wanted(house, monkeypatch, tmp_path):
    today = watch.date.today()
    old = today.replace(year=today.year - 4) if (today.month, today.day) != (2, 29) else None
    if not old:
        pytest.skip("there is no such day in most years")
    photos = [
        SimpleNamespace(id=i, taken=old.isoformat(), year=old.year, who={1}, title="", quality=i)
        for i in range(4)
    ]
    house.lib.media = SimpleNamespace(path=lambda kind, item: tmp_path / f"{item}.jpg")
    (tmp_path / "3.jpg").write_bytes(b"")
    queued = []
    house.lib.live = SimpleNamespace(queue=lambda some: queued.append(some) or ("", 0))
    house.lib.has_television = lambda: True
    house.saver.usual_photos = lambda now, search: photos
    house.lib.work.counts[db.PENDING] = 0
    assert remember(house) == []
    notices.set_wanted(house.con, notices.MEMORIES, True)
    assert remember(house) == ["Hoy hace 4 años"]
    told = house.shown[-1][0]
    assert told.picture.endswith("3.jpg") and str(old.year) in told.text
    press(house, 1)
    assert queued == [[0, 1, 2, 3]]
    assert remember(house) == []


def test_a_birthday_is_told_the_day_before_and_can_be_forgotten(house):
    tomorrow = watch.date.today() + watch.timedelta(1)
    ana = SimpleNamespace(
        id=7, name="Ana", photos=40, hidden=False, born=f"1950{tomorrow.isoformat()[4:]}"
    )
    house.lib.people = lambda: [ana]
    house.saver.settings.birthdays = False
    house.saver.show_birthdays = house.went.append
    house.saver.usual_photos = lambda now, search: []
    house.lib.work.counts[db.PENDING] = 0
    notices.set_wanted(house.con, notices.MEMORIES, True)
    assert remember(house) == ["Mañana es el cumpleaños de Ana"]
    press(house, 1)
    assert house.went == [tomorrow.isoformat()]
    house.clock.at += 2 * notices.DAY
    assert remember(house) == ["Mañana es el cumpleaños de Ana"]
    press(house, 2)
    house.clock.at += 2 * notices.DAY
    assert remember(house) == []
