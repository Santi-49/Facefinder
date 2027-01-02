"""Open the whole program, as somebody would, and look at each page with nothing being processed."""

import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from facefinder import db

PAGES = [
    "/", "/mapa", "/foto", "/personas", "/persona/1", "/viajes", "/viaje", "/procesar",
    "/biblioteca", "/dispositivos", "/copia", "/disco", "/tutorial", "/como-funciona", "/ajustes",
    "/salvapantallas",
]  # fmt: skip
OPEN = """
import sys
import time
from pathlib import Path
from facefinder import app, config, fetch, nearby, saver_web, trips_page
home, port = Path(sys.argv[1]), int(sys.argv[2])
config.DATA_DIR, config.CACHE_DIR = home, home / "cache"
config.DB_PATH, config.MODELS_DIR = home / "faces.db", home / "models"
fetch.Fetcher.start = lambda self: None  # nothing is downloaded
def slowly(read):  # NiceGUI gives an error if a page takes 3 seconds to begin
    return lambda lib: (time.sleep(4), read(lib))[1]
trips_page._read, trips_page._read_all = slowly(trips_page._read), slowly(trips_page._read_all)
app.PORT = saver_web.PORT = port + 1
app.HOUSE_PORT = saver_web.HOUSE_PORT = port + 2
run = app.ui.run
app.ui.run = lambda *args, **more: run(*args, **{**more, "port": port, "show": False})
app.launch(native=False)
"""


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    home = tmp_path_factory.mktemp("program")
    photos = home / "photos"
    photos.mkdir()
    con = db.connect(home / "faces.db")
    with con:
        con.execute("INSERT INTO folders(id, path) VALUES (1, ?)", (str(photos),))
        con.execute("INSERT INTO photos(id, hash, year, taken) VALUES (1, x'01', 2015, '2015')")
        con.execute("INSERT INTO files VALUES (1, 1, 'a.jpg', 9, 0, 1, ?, 0)", (db.DONE,))
        con.execute("INSERT INTO people(id, name) VALUES (1, 'Ana')")
        con.execute("INSERT INTO faces(photo_id, person_id, source) VALUES (1, 1, 'manual')")
    con.close()
    (photos / "a.jpg").write_bytes(b"a")
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    # Else NiceGUI thinks that it is one of its own tests
    around = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST")}
    log = (home / "log.txt").open("w")
    opened = subprocess.Popen(
        [sys.executable, "-c", OPEN, str(home), str(port)], stdout=log, stderr=log, env=around
    )
    address, end = f"http://127.0.0.1:{port}", time.monotonic() + 60
    while time.monotonic() < end and opened.poll() is None:
        try:
            urllib.request.urlopen(address, timeout=5).close()
            break
        except urllib.error.HTTPError:
            break
        except OSError:
            time.sleep(0.3)
    yield address, home / "log.txt"
    opened.kill()
    opened.wait()
    log.close()


@pytest.mark.parametrize("page", PAGES)
def test_each_page_opens(program, page):
    address, log = program
    try:
        with urllib.request.urlopen(address + page, timeout=30) as answer:
            assert answer.status == 200
    except urllib.error.URLError as error:
        pytest.fail(f"{page}: {error}\n{log.read_text(errors='replace')[-3000:]}")


def test_all_the_pages_are_looked_at():
    text = Path("src/facefinder/app.py").read_text("utf-8")
    left = set(re.findall(r'@ui\.page\("([^"]+)"', text)) - set(PAGES)
    assert left == {"/persona/{person}"}
