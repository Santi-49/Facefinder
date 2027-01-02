"""The disk for the television: whole copies, only in a folder of its own, that can be resumed."""

import hashlib
import json
import shutil
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from facefinder import disk
from facefinder.disk_page import Filler
from facefinder.index import list_files
from facefinder.saver import Saver
from facefinder.saver_web import network_app


@pytest.fixture
def ready(con, index, photos, tmp_path, monkeypatch):
    """Return a disk that has the photos of the user in it, and what is needed to fill it."""
    drive = tmp_path / "drive"
    drive.mkdir()
    shutil.copytree(photos, drive / "mine")
    index()
    made = Saver(tmp_path / "faces.db", index.media)
    made.change(everything=True)
    monkeypatch.setattr(disk, "FREE", 0)
    monkeypatch.setattr(disk.Path, "is_mount", lambda path: path.name == "drive")
    assert len(made.usual_photos()) == 2
    return drive, made, index.media


def files(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_looking_writes_nothing_and_filling_only_in_its_folder(ready):
    drive, saver, media = ready
    before = files(drive)
    plan = disk.look(drive, saver)
    assert len(plan.missing) == 2 and plan.fits and files(drive) == before
    assert disk.fill(plan, saver, media) == 0
    after = files(drive)
    assert {k: v for k, v in after.items() if not k.is_relative_to(disk.OURS)} == before
    listed = json.loads(after[disk.OURS / disk.LIST])["photos"]
    assert len(listed) == 2 and all(disk.OURS / one["file"] in after for one in listed)
    again = disk.look(drive, saver)
    assert not again.missing and not again.old


def test_it_goes_on_after_being_cut(ready, monkeypatch):
    drive, saver, media = ready
    monkeypatch.setattr(disk, "AT_ONCE", 1)

    def cut(done):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        disk.fill(disk.look(drive, saver), saver, media, cut)
    folder = drive / disk.OURS
    assert len(json.loads((folder / disk.LIST).read_text("utf-8"))["photos"]) == 1
    kept = next(folder.glob("photos/*/*.jpg"))
    (kept.parent / "half.jpg.part").write_bytes(b"ha")
    moment = kept.stat().st_mtime_ns
    plan = disk.look(drive, saver)
    assert len(plan.missing) == 1
    disk.fill(plan, saver, media)
    assert kept.stat().st_mtime_ns == moment and not list(folder.rglob("*.part"))
    assert not disk.look(drive, saver).missing


def test_photos_go_before_videos_and_a_piece_that_was_made_is_used(ready, monkeypatch):
    drive, saver, media = ready
    monkeypatch.setattr(disk, "AT_ONCE", 1)
    wanted = disk.list_wanted(saver)
    first = next(iter(wanted))
    video = "0" * 24 + ".mp4"
    wanted = {video: replace(wanted.pop(first), duration=2.0)} | wanted
    monkeypatch.setattr(disk, "list_wanted", lambda _: wanted)
    monkeypatch.setattr(disk, "make_clip", lambda *_: pytest.fail("it is made again"))
    clip = saver.clip_path(wanted[video].id)
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(b"a piece")
    folder, seen = drive / disk.OURS, []

    def going(_):
        assert (folder / disk.LIST).exists()  # from the beginning
        seen.append({path.suffix for path in folder.glob("photos/*/*")})

    plan = disk.look(drive, saver)
    assert plan.missing[0] == video
    assert disk.fill(plan, saver, media, going) == 0
    assert seen == [{".jpg"}, {".jpg", ".mp4"}]
    assert next(folder.glob("photos/*/*.mp4")).read_bytes() == b"a piece"


def test_what_is_not_wanted_any_more_goes_and_the_rest_stays(ready):
    drive, saver, media = ready
    disk.fill(disk.look(drive, saver), saver, media)
    folder = drive / disk.OURS
    stranger = folder / "photos" / "holidays.jpg"
    stranger.write_bytes(b"of the user")
    with saver._con as con:
        con.execute("UPDATE photos SET hash = NULL WHERE id = (SELECT MIN(id) FROM photos)")
    plan = disk.look(drive, saver)
    assert len(plan.old) == 1
    disk.fill(plan, saver, media)
    assert stranger.exists() and len(list(folder.glob("photos/*/*.jpg"))) == 1


def test_the_television_brings_what_is_new_once_there_is_a_disk(ready):
    drive, saver, media = ready
    saver.settings.key, saver.settings.phone_key = "television", "phone"
    web = TestClient(network_app(saver, media, None))
    place = f"/{saver.settings.key}/tv/disk"
    assert web.get(place).status_code == 404
    disk.fill(disk.look(drive, saver), saver, media)
    listed = web.get(place).json()
    assert listed.pop("others") == []
    assert listed == json.loads((drive / disk.OURS / disk.LIST).read_text("utf-8"))
    name = listed["photos"][0]["file"]
    copy = web.get(f"{place}/{name}")
    assert copy.content == (drive / disk.OURS / name).read_bytes()
    assert not media.path("disk", 1).exists()
    assert web.get(f"{place}/photos/aa/{'a' * 24}.jpg").status_code == 404
    assert web.get("/another/tv/disk").status_code in (403, 404)


def test_it_complains_instead_of_spoiling(ready, monkeypatch):
    drive, saver, media = ready
    with pytest.raises(disk.DiskError, match="conectado"):
        disk.look(drive / "nothing", saver)
    plan = disk.look(drive, saver)
    monkeypatch.setattr(disk, "FREE", 1 << 62)
    with pytest.raises(disk.DiskError, match="lleno"):
        disk.fill(plan, saver, media)
    assert not (drive / "Android").exists()
    monkeypatch.setattr(disk, "FREE", 0)
    plan = disk.look(drive, saver)

    def unplug(done):
        if (drive / disk.OURS).parent.is_dir():
            shutil.rmtree(drive / disk.OURS)
            (drive / disk.OURS).parent.rmdir()
            (drive / disk.OURS).parent.write_text("nothing can be made here")

    with pytest.raises(disk.DiskError, match="desconectado"):
        disk.fill(plan, saver, media, going=unplug)
    (drive / disk.OURS).parent.unlink()
    other = drive / disk.OURS
    other.mkdir(parents=True)
    (other / "thesis.doc").write_text("mine")
    with pytest.raises(disk.DiskError, match="no son de Facefinder"):
        disk.look(drive, saver)


def test_only_a_whole_disk_is_filled_and_its_copies_are_not_new_photos(ready):
    drive, saver, media = ready
    with pytest.raises(disk.DiskError, match="disco entero"):
        disk.look(drive / "mine", saver)
    before = list_files(drive)
    disk.fill(disk.look(drive, saver), saver, media)
    assert list_files(drive) == before


def test_a_full_disk_can_still_be_tidied(ready, monkeypatch):
    drive, saver, media = ready
    disk.fill(disk.look(drive, saver), saver, media)
    saver.reject(1)
    monkeypatch.setattr(disk, "FREE", 1 << 62)
    disk.fill(disk.look(drive, saver), saver, media)
    listed = json.loads((drive / disk.OURS / disk.LIST).read_text("utf-8"))["photos"]
    assert len(listed) == 1 == len(list((drive / disk.OURS).glob("photos/*/*.jpg")))


def test_the_disk_has_what_is_seen_without_guests(con, saver):
    con.execute("UPDATE photos SET year = 2000, taken = '2000' WHERE id <= 6")
    con.commit()
    saver.change(years=[2000])
    photos = saver.usual_photos()
    assert photos and all(photo.year == 2000 for photo in photos)
    told = disk.describe({f"{photo.id:024x}.jpg": photo for photo in photos}, saver)
    assert all(one["event"].split()[1].isdigit() and "year" not in one for one in told["photos"])


def test_a_link_to_another_place_is_not_followed(ready):
    drive, saver, _ = ready
    folder = drive / disk.OURS
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.symlink_to(drive / "mine", target_is_directory=True)
    except OSError:
        pytest.skip("this Windows does not let programs make links")
    with pytest.raises(disk.DiskError, match="otro sitio"):
        disk.look(drive, saver)


def test_what_is_not_wanted_leaves_room_and_what_was_copied_is_of_use(ready, monkeypatch):
    drive, saver, media = ready
    disk.fill(disk.look(drive, saver), saver, media)
    folder = drive / disk.OURS
    next(folder.glob("photos/*/*.jpg")).unlink()
    old = folder / "photos/ab" / ("ab" * 12 + ".jpg")
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"old")
    (folder / disk.LIST).unlink()
    monkeypatch.setattr(disk.shutil, "disk_usage", lambda path: SimpleNamespace(free=-1))
    plan = disk.look(drive, saver)
    disk.fill(plan, saver, media)  # nothing else fits, and it says so
    assert plan.left_out == 1 and not old.exists()
    assert len(json.loads((folder / disk.LIST).read_text("utf-8"))["photos"]) == 1


def test_the_television_is_asked_to_use_its_disk_and_tells_how_it_goes(ready):
    _, saver, media = ready
    saver.settings.key, saver.settings.phone_key = "television", "phone"
    web = TestClient(network_app(saver, media, None))
    place = f"/{saver.settings.key}"
    assert web.get(f"{place}/tv/state").json()["disk"] == ""
    assert web.get(f"{place}/tv/disk").status_code == 404
    web.post(f"{place}/saver/use-disk", json={"value": 0})
    state = web.get(f"{place}/tv/state").json()
    assert state["disk"] == "on"
    saver.limit_disk(1)  # and then the television looks again
    assert web.get(f"{place}/tv/state").json()["disk_mark"] != state["disk_mark"]
    saver.limit_disk(0)
    assert len(web.get(f"{place}/tv/disk").json()["photos"]) == 2
    web.post(f"{place}/saver/use-disk", json={"value": 1})
    assert len(web.get(f"{place}/tv/disk").json()["photos"]) == 1
    told = {"there": True, "used": True, "busy": True, "copied": 1, "total": 2}
    state = web.post(f"{place}/saver/disk", json={"value": told}).json()
    assert state["disk"] == told and state["disk_on"]
    web.post(f"{place}/saver/use-disk", json={"value": None})
    assert web.get(f"{place}/tv/state").json()["disk"] == "off"
    assert web.get(f"{place}/tv/disk").status_code == 404


def test_a_disk_is_filled_in_the_background_and_can_be_stopped(ready):
    drive, saver, media = ready
    filler = Filler(saver, media)
    filler.start(drive, 1)
    filler.stop()
    filler._thread.join()
    assert "Parado" in filler.text or "Listo" in filler.text
    filler.start(drive, 0)
    filler._thread.join()
    assert filler.text.startswith("Listo: 2 fotos") and filler.done == filler.total == 2
    assert saver.has_disk and saver.disk_wish == ""  # the television does not take another disk
    filler.start(drive / "nothing", 0)
    filler._thread.join()
    assert "conectado" in filler.text


def test_the_disk_knows_who_can_be_a_guest_only_if_they_are_chosen(
    con, saver, tmp_path, monkeypatch
):
    monkeypatch.setattr(disk, "FREE", 0)
    monkeypatch.setattr(disk.Path, "is_mount", lambda path: path.name == "drive")
    ana, ben = (con.execute("SELECT id FROM people WHERE name = ?", (n,)).fetchone()[0]
                for n in ("Ana", "Ben"))  # fmt: skip
    saver.change(family=[ben])
    (tmp_path / "copy.jpg").write_bytes(b"picture")

    def write(con, media, photo, target, original, spare=None, *_):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"photo")

    monkeypatch.setattr(disk, "_copy", write)
    drive = tmp_path / "drive"
    drive.mkdir()

    def fill():
        disk.fill(disk.look(drive, saver), saver, saver._media)
        return json.loads((drive / disk.OURS / disk.LIST).read_text("utf-8"))

    told = fill()
    assert told["people"] == [] and "Ana" not in str(told) and "Ben" not in str(told)
    before = len(told["photos"])
    saver.choose_disk_people([ana])
    told = fill()
    assert [one["name"] for one in told["people"]] == ["Ana"]
    assert (drive / disk.OURS / told["people"][0]["face"]).read_bytes() == b"picture"
    theirs = [one for one in told["photos"] if one["who"] == [0]]
    assert theirs and not any(one["usual"] for one in theirs)  # never without her
    assert sum(one["usual"] for one in told["photos"]) == before
    saver.limit_disk(4)
    some = fill()["photos"]
    assert len(some) == 4 and any(one["who"] for one in some) and any(one["usual"] for one in some)
    saver.choose_disk_people([])
    assert fill()["people"] == [] and not any((drive / disk.OURS / "faces").iterdir())


def test_the_guests_chosen_in_the_television_reach_the_computer(con, saver):
    saver.settings.key, saver.settings.phone_key = "television", "phone"
    web = TestClient(network_app(saver, saver._media, None))
    ana = con.execute("SELECT id FROM people WHERE name = 'Ana'").fetchone()[0]
    saver.choose_disk_people([ana])
    until = time.time() + 3600
    told = {"names": ["Ana", "Somebody else"], "until": until}
    state = web.post("/television/saver/visitors", json={"value": told}).json()
    assert state["visitors"] and state["guests"] == [ana] and abs(state["until"] - until) < 1
    assert web.get("/television/tv/state").json()["visitors"] == ["Ana"]
    web.post("/television/saver/visitors", json={"value": {"names": [], "until": until}})
    assert web.get("/television/tv/state").json()["visitors"] == []


def test_the_photos_can_go_whole_and_what_they_take_up_is_known_before(ready):
    drive, saver, media = ready
    many, small, whole = disk.weigh(saver)
    sizes = [path.stat().st_size for path in (drive / "mine").rglob("*.png")]
    assert many == 2 and small == 2 * disk.USUAL["jpg"] and 0 < whole <= sum(sizes)
    disk.fill(disk.look(drive, saver), saver, media)
    before = {path.name for path in drive.glob(f"{disk.OURS.as_posix()}/photos/*/*")}
    saver.limit_disk(0, original=True)
    disk.fill(disk.look(drive, saver), saver, media)
    after = {path.name for path in drive.glob(f"{disk.OURS.as_posix()}/photos/*/*")}
    assert len(after) == 2 and not after & before  # the small ones were not enough
    assert not disk.look(drive, saver).missing


def test_only_what_fits_is_copied_and_it_says_how_many_are_left(ready, monkeypatch):
    drive, saver, media = ready
    room = SimpleNamespace(free=disk.USUAL["jpg"] * 1.5)
    monkeypatch.setattr(disk.shutil, "disk_usage", lambda path: room)
    filler = Filler(saver, media)
    filler.start(drive, 0)
    filler._thread.join()
    assert "1 foto" in filler.text and "No han cabido 1" in filler.text


def test_a_long_video_is_left_halfway_when_the_user_stops(ready, monkeypatch):
    drive, saver, media = ready
    monkeypatch.setattr(disk, "AT_ONCE", 1)
    wanted = {name: replace(p, duration=9.0) for name, p in disk.list_wanted(saver).items()}
    monkeypatch.setattr(disk, "list_wanted", lambda _: wanted)
    begun = threading.Event()

    def endless(source, target, start, length, going):
        target.write_bytes(b"half")
        begun.set()
        end = time.monotonic() + 20
        while going(0) and time.monotonic() < end:
            time.sleep(0.01)
        return False

    monkeypatch.setattr(disk, "make_clip", endless)
    filler = Filler(saver, media)
    filler.start(drive, 0)
    assert begun.wait(10)
    assert filler.running and not filler.stopping
    filler.stop()
    filler._thread.join(5)
    assert not filler.running and filler.stopped and "Parado" in filler.text
    folder = drive / disk.OURS
    assert (folder / disk.LIST).exists() and not [p for p in folder.glob("photos/*/*")]


def test_several_computers_fill_the_same_disk(ready):
    drive, saver, media = ready
    disk.fill(disk.look(drive, saver), saver, media)
    folder = drive / disk.OURS
    listed = json.loads((folder / disk.LIST).read_text("utf-8"))
    mine = listed["photos"]
    theirs = {  # brought by another computer, with somebody who is not known here
        "file": f"photos/ab/{'ab' * 12}.jpg", "id": "ab" * 12, "from": "another", "event": "x 0",
        "place": "", "date": "", "who": [0], "usual": True,
    }  # fmt: skip
    copy = folder / theirs["file"]
    copy.parent.mkdir(exist_ok=True)
    copy.write_bytes(b"photo")
    listed["photos"].append(theirs)
    listed["people"] = [{"name": "Eva", "group": "", "face": f"faces/{'0' * 24}.jpg"}]
    (folder / disk.LIST).write_text(json.dumps(listed), "utf-8")

    def refresh():
        disk.fill(disk.look(drive, saver), saver, media)
        return json.loads((folder / disk.LIST).read_text("utf-8"))["photos"]

    now = refresh()
    assert copy.exists() and [one["id"] for one in now] == [one["id"] for one in mine]
    assert now[-1] == theirs | {"who": []}  # who cannot be a guest is not remembered
    # What was brought from here goes when it is not wanted, and what others brought stays
    saver.reject(1)
    assert len(refresh()) == 2 and copy.exists()
    # The television asks the same, and what nobody wants to see goes whoever brought it
    told = disk.describe(disk.list_wanted(saver), saver)
    rejected = disk._find_gone(saver).pop()
    there = {
        "people": listed["people"],
        "photos": [*told["photos"], theirs, theirs | {"id": rejected}],
    }
    saver.settings.key = saver.settings.key or "key"
    web = TestClient(network_app(saver, media, None))
    answer = web.post(f"/{saver.settings.key}/tv/disk", json=there).json()
    assert [one["id"] for one in answer["photos"]] == [told["photos"][0]["id"], "ab" * 12]
    assert web.post(f"/{saver.settings.key}/tv/disk", json={"photos": [1]}).status_code == 400
    # With a limit, what is there stays
    saver.limit_disk(1)
    full = listed | {"photos": [theirs]}
    assert disk.merge(full, told, saver)["photos"] == [theirs | {"who": []}]


def test_the_disk_keeps_what_it_was_prepared_with(ready):
    _, saver, _ = ready
    saver.limit_disk(0)
    before = saver.usual_photos()
    saver.change(everything=False, years=[1990])
    assert before and saver.usual_photos() == before and not saver.usual_photos(now=True)


def test_a_photo_that_is_already_in_the_disk_is_not_copied(ready, con):
    import cv2
    import numpy as np

    from facefinder.folders import add_folder
    from facefinder.index import scan_folders

    drive, saver, media = ready
    disk.fill(disk.look(drive, saver), saver, media)
    copies = list((drive / disk.OURS).glob("photos/*/*.jpg"))
    # One of the photos is now in the disk as a JPEG. The other one is not of a kind to be shown
    own = drive / "mine" / "año 2008" / "a photo.jpg"
    own.parent.mkdir()
    own.write_bytes(cv2.imencode(".jpg", np.zeros((40, 40, 3), np.uint8))[1].tobytes())
    add_folder(con, drive / "mine")
    scan_folders(con)
    with con:
        folder = con.execute("SELECT MAX(id) FROM folders").fetchone()[0]
        con.execute("DELETE FROM files WHERE folder_id = ?", (folder,))
        con.execute(
            "INSERT INTO files(folder_id, path, photo_id, size, state) SELECT ?, ?, id, 9, 1"
            " FROM photos WHERE id = 1",
            (folder, "año 2008/a photo.jpg"),
        )
    assert not disk.look(drive, saver).own  # until the television says that it can
    saver.hear_disk({"originals": True, "version": 18})
    plan = disk.look(drive, saver)
    assert list(plan.own.values()) == ["mine/año 2008/a photo.jpg"]
    assert not plan.missing and len(plan.old) == 1
    disk.fill(plan, saver, media)
    assert own.exists() and len(list((drive / disk.OURS).glob("photos/*/*.jpg"))) == 1 < len(copies)
    listed = json.loads((drive / disk.OURS / disk.LIST).read_text("utf-8"))
    assert [one.get("original") for one in listed["photos"]].count(plan.own.popitem()[1]) == 1
    # The network does not make it copy it either
    told = disk.merge(listed, disk.describe(disk.list_wanted(saver), saver), saver)
    assert sum("original" in one for one in told["photos"]) == 1
    # And if it goes from there, it is copied again
    own.unlink()
    plan = disk.look(drive, saver)
    assert len(plan.missing) == 1 and not plan.own


def test_what_was_squeezed_in_the_disk_is_copied_again(ready, monkeypatch):
    drive, saver, media = ready
    disk.fill(disk.look(drive, saver), saver, media)
    wanted = {name: replace(photo, duration=2.0) for name, photo in disk.list_wanted(saver).items()}
    monkeypatch.setattr(disk, "list_wanted", lambda _: wanted)
    first = next(iter(wanted.values())).id
    monkeypatch.setattr(saver, "can_reshape", lambda video, copy: video == first)
    plan = disk.look(drive, saver)
    assert [wanted[name].id for name in plan.missing] == [first] and not plan.old


def test_the_program_knows_which_app_it_brings():
    import struct
    import zipfile
    from pathlib import Path

    from facefinder import television
    from facefinder.television import VERSION

    build = (Path(__file__).parents[1] / "tv" / "build.sh").read_text("utf-8")
    assert f"--version-code {VERSION} " in build
    # If not, the televisions would try to update again and again
    app = Path(television.__file__).parent / "static" / "fotos.apk"
    manifest = zipfile.ZipFile(app).read("AndroidManifest.xml")
    assert struct.pack("<IHBBI", 0xFFFFFFFF, 8, 0, 16, VERSION) in manifest


def test_what_is_only_for_this_computer_does_not_go_to_the_disk(ready, con):
    from facefinder import sync

    _, saver, _ = ready
    assert len(disk.list_wanted(saver)) == 2
    sync.turn_on(con)
    folders = json.dumps([folder for (folder,) in con.execute("SELECT id FROM folders")])
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES ('private_folders', ?)", (folders,))
    assert not disk.list_wanted(saver)


def test_only_the_folders_that_were_chosen_go(ready, con):
    _, saver, _ = ready
    paths = [path for (path,) in con.execute("SELECT path FROM files WHERE path LIKE '%.png'")]
    folder = con.execute("SELECT id FROM folders").fetchone()[0]
    top = paths[0].split("/")[0]
    assert all(path.startswith(f"{top}/") for path in paths)

    def many(**ours):
        return len(disk.list_wanted(saver, 0, [], {"first": ours} if ours else {}))

    every = {"in": [folder], "out": []}
    assert many() == many(**every) == 2
    assert many(**every | {"in": []}) == many(**every | {"out": [f"{folder}/{top}"]}) == 0
    assert many(**every | {"out": [f"{folder}/{top[:-1]}"]}) == 2  # only that begins the same
    before = saver.disk_mark
    saver.choose_disk_folders({"first": every | {"in": []}, "another": every})
    assert not disk.list_wanted(saver) and saver.disk_mark != before


def test_the_disk_can_be_a_search_and_only_what_fits_it_goes_later(con, saver):
    ids = {name: i for i, name in con.execute("SELECT id, name FROM people")}
    ana, ben = ids["Ana"], ids["Ben"]
    con.execute("UPDATE photos SET year = 2000, place = 'Cadaqués, Cataluña, España' WHERE id <= 6")
    con.commit()
    saver.change(everything=True)
    everything = {photo.id for photo in saver.usual_photos()}

    def found(**search):
        saver.choose_disk_search({"who": [], "any": True, "years": None, "place": ""} | search)
        return {photo.id for photo in saver.usual_photos()}

    def has(*people):
        rows = "SELECT photo_id FROM faces WHERE person_id = ?"
        return [{i for (i,) in con.execute(rows, (person,))} & everything for person in people]

    with_ana, with_ben = has(ana, ben)
    assert found() == everything and saver.disk_search == {}
    assert found(who=[ana]) == with_ana and found(who=[ana, ben]) == with_ana | with_ben
    assert found(who=[ana, ben], any=False) == with_ana & with_ben
    early = {i for i in everything if i <= 6}
    assert found(years=[1999, 2000]) == early == found(place="cadaques")
    assert found(place="Roma") == set()
    # What is chosen later for the television does not change it
    saver.change(everything=False, years=[1990])
    assert {photo.id for photo in saver.usual_photos()} == set()
    found(who=[ana])
    assert {photo.id for photo in saver.usual_photos()} == with_ana
    # A computer that does not know who it is about has nothing for it
    with con:
        con.execute("UPDATE settings SET value = '[]' WHERE key = 'disk_who'")
    assert saver.usual_photos() == []


def test_the_television_uses_the_photos_of_a_backup_in_the_same_disk(ready, con, monkeypatch):
    import cv2
    import numpy as np

    from facefinder import backup

    drive, saver, media = ready
    monkeypatch.setattr(backup, "FREE", 0)
    shutil.rmtree(drive / "mine")
    folder = Path(con.execute("SELECT path FROM folders").fetchone()[0])
    photo = saver.usual_photos()[0].id
    path = con.execute("SELECT path FROM files WHERE photo_id = ?", (photo,)).fetchone()[0]
    data = cv2.imencode(".jpg", np.full((40, 40, 3), 90, np.uint8))[1].tobytes()
    (folder / path).unlink()
    (folder / path).with_suffix(".jpg").write_bytes(data)
    with con:
        con.execute(
            "UPDATE files SET path = ?, size = ? WHERE photo_id = ?",
            (Path(path).with_suffix(".jpg").as_posix(), len(data), photo),
        )
        con.execute(
            "UPDATE photos SET hash = ? WHERE id = ?", (hashlib.sha256(data).digest(), photo)
        )
    backup.fill(backup.look(con, drive), con)
    copied = files(drive / backup.FOLDER)
    # The photos of the computer are not there any more, as if they were in a disk that broke
    shutil.rmtree(folder)
    shutil.rmtree(media._cache, ignore_errors=True)
    plan = disk.look(drive, saver)
    assert len(plan.own) == 1 and len(plan.missing) == 1  # the other one is a PNG
    assert next(iter(plan.own.values())).startswith(f"{backup.FOLDER}/{backup.PHOTOS}/")
    assert disk.fill(plan, saver, media) == 0
    listed = json.loads((drive / disk.OURS / disk.LIST).read_text("utf-8"))["photos"]
    assert len(listed) == 2 and sum("original" in one for one in listed) == 1
    assert files(drive / backup.FOLDER) == copied
    saver.hear_disk({"originals": False, "version": 18})
    assert not disk.look(drive, saver).own  # that television cannot


def test_it_says_that_photos_go_to_the_television(con, saver):
    assert not saver.filling
    saver.note_sent()
    assert saver.filling == "Enviando fotos a la tele"
    saver.watch()
    saver.hear_disk({"copied": 3, "total": 10})
    assert saver.filling == "Enviando fotos a la tele, faltan 7"
    saver._sent_at -= 60
    assert not saver.filling


def test_a_backup_does_not_rely_on_what_the_television_has(ready, con, monkeypatch):
    from facefinder import backup

    drive, saver, media = ready
    monkeypatch.setattr(backup, "FREE", 0)
    shutil.rmtree(drive / "mine")
    folder, path = con.execute(
        "SELECT d.path, f.path FROM files f JOIN folders d ON d.id = f.folder_id"
    ).fetchone()
    theirs = drive / disk.OURS / "photos" / "aa" / f"{'a' * 24}.jpg"
    theirs.parent.mkdir(parents=True)
    shutil.copy2(Path(folder, path), theirs)
    assert not backup.look(con, drive).outside


def test_the_television_has_all_less_what_was_taken_out(con, saver):
    from facefinder.choice import Choice

    def found(chosen):
        saver.choose_disk(chosen)
        assert saver.disk_choice == chosen
        return {photo.id for photo in saver.usual_photos()}

    ids = {name: i for i, name in con.execute("SELECT id, name FROM people")}
    ana = ids["Ana"]
    everything = found(Choice())
    before = saver.disk_mark
    saver.change(everything=False, years=[1990])  # what is chosen later does not change it
    assert found(Choice()) == everything
    without = found(Choice(without=(ana,)))
    rows = con.execute("SELECT photo_id FROM faces WHERE person_id = ?", (ana,))
    only = {i for (i,) in rows} - without
    assert without < everything and only and saver.disk_mark != before
    assert found(Choice(nobody=False)) <= everything


def test_who_was_chosen_before_stays_as_it_was(con, saver):
    ids = {name: i for i, name in con.execute("SELECT id, name FROM people")}
    saver.choose_disk_search({"who": [ids["Ana"]], "any": True, "years": [1999, 2000], "place": ""})
    old = saver.disk_choice
    assert ids["Ana"] not in old.without and ids["Ben"] in old.without
    assert old.years == (1999, 2000) and not old.nobody and not old.unnamed
