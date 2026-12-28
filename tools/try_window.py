"""Open the program on Windows with some made-up photos, and take pictures of its window."""

import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

OUT = Path(sys.argv[1]).absolute()
OUT.mkdir(exist_ok=True)
place = Path(tempfile.mkdtemp())
for i in range(12):
    folder = place / "fotos" / str(2010 + i)
    folder.mkdir(parents=True)
    cv2.imwrite(str(folder / f"{i}.jpg"), np.full((600, 800, 3), 40 + i * 15, np.uint8))

CODE = f"""
from pathlib import Path
from facefinder import config, db
config.DB_PATH = Path({str(place)!r}) / "faces.db"
config.CACHE_DIR = Path({str(place)!r}) / "cache"
config.CACHE_DIR.mkdir(exist_ok=True)
SLOW = 4
from facefinder import splash
from facefinder.folders import add_folder
if __name__ == "__main__":
    splash.show(config.CACHE_DIR)
    con = db.connect(config.DB_PATH)
    add_folder(con, Path({str(place / "fotos")!r}))
    con.close()
    import time
    from facefinder import app, pages
    page = pages.photos_page

    def slow(*args):  # as with many photos: the window asks for it again before it has come
        print("page", round(time.time(), 1), flush=True)
        time.sleep(SLOW)
        page(*args)

    pages.photos_page = slow
    app.launch()
"""


def picture(name: str) -> None:
    order = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$s=[Windows.Forms.Screen]::PrimaryScreen.Bounds;"
        "$b=New-Object Drawing.Bitmap $s.Width,$s.Height;"
        "[Drawing.Graphics]::FromImage($b).CopyFromScreen(0,0,0,0,$b.Size);"
        f"$b.Save('{OUT / name}')"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", order], check=True)


SPLASH = """
import time
from pathlib import Path
from facefinder import splash
splash.show(Path("nowhere"))
time.sleep(3)
splash.reach("program")
time.sleep(27)
"""
before = subprocess.Popen([sys.executable, "-c", SPLASH])
time.sleep(12)
picture("0-splash.png")
before.kill()

script = place / "open.py"
script.write_text(CODE, "utf-8")
log = open(OUT / "log.txt", "w")
program = subprocess.Popen([sys.executable, str(script)], stdout=log, stderr=log, env=os.environ)
began = time.time()
for i in range(40):  # the splash has to be over the window until it goes
    picture(f"1-{i:02}-opening.png")
    print(i, round(time.time() - began, 1), flush=True)
time.sleep(max(0, 45 - (time.time() - began)))
picture("1-open.png")
port = int((place / "cache" / "open.port").read_text())


def ask(action: str) -> None:
    urllib.request.urlopen(f"http://127.0.0.1:{port}/window/{action}", b"").close()
    time.sleep(3)


ask("maximize")
picture("2-large.png")
ask("maximize")
picture("3-again.png")
ask("minimize")
picture("4-small.png")
urllib.request.urlopen(f"http://127.0.0.1:{port}/facefinder/ven", b"").close()
time.sleep(9)
picture("5-back.png")


def left() -> None:
    names = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-Process python,msedgewebview2 -ErrorAction SilentlyContinue |"
         " Select-Object Name,Id,CPU,@{n='MB';e={[int]($_.WorkingSet64/1MB)}} | Format-Table"],
        capture_output=True, text=True,
    )  # fmt: skip
    print(names.stdout, flush=True)


left()
ask("close")
time.sleep(8)
picture("6-background.png")
print("goes on without a window:", program.poll() is None)
left()
time.sleep(30)
left()
urllib.request.urlopen(f"http://127.0.0.1:{port}/facefinder/ven", b"").close()
time.sleep(20)
picture("7-reopened.png")
con = sqlite3.connect(place / "faces.db")
with con:
    con.execute("INSERT OR REPLACE INTO settings VALUES ('stays', 0)")
con.close()
ask("close")
time.sleep(12)
print("closed:", program.poll())
program.kill()
