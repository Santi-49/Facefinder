<div align="center">

<img src="docs/icon.png" width="112" alt="">

# Facefinder

**Find anyone in your photos, and enjoy them on your television.**

Everything runs on your own computer. No photo is ever uploaded, changed or moved.

[![Release](https://img.shields.io/github/v/release/Santi-49/Facefinder?color=08734f&label=release)](https://github.com/Santi-49/Facefinder/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/Santi-49/Facefinder/total?color=08734f)](https://github.com/Santi-49/Facefinder/releases)
[![Tests](https://img.shields.io/github/actions/workflow/status/Santi-49/Facefinder/ci.yml?branch=facefinder&label=tests)](https://github.com/Santi-49/Facefinder/actions/workflows/ci.yml)
![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078d4)
![Android TV](https://img.shields.io/badge/Android%20TV-Google%20TV-3ddc84)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab)

[Download](#get-started) &nbsp;·&nbsp; [What you get](#what-you-get) &nbsp;·&nbsp; [How it works](#how-it-works) &nbsp;·&nbsp; [Contributing](CONTRIBUTING.md)

<img src="docs/people.jpg" width="820" alt="The photos of one person, found by their face, and who else is in them">

</div>

## What you get

**Everyone, from baby to today.** Name a face once and see every photo of that person. Choose two
people to see them together.

**What you remember, in words.** Snow, a cake, a town or a name. Nobody has written it anywhere: it
looks at the pictures.

<div align="center">
<img src="docs/search.jpg" width="760" alt="Looking for Florencia finds the photos taken there, and who is in them">
</div>

**Your trips, already made.** It finds them on its own, by date and place, and says who went and what
is seen. Join them, move photos from one to another or make your own.

<div align="center">
<img src="docs/trip.jpg" width="760" alt="A trip to Funchal, day by day, with who went and the labels beach and island">
</div>

**Your photos on the television.** A screensaver for Android TV and Google TV with the people you
choose. When somebody comes, it shows the photos they are in, and they take home the ones they like.

**Every computer at home.** Pair them once and each one shows the photos of the others, without
copying them. The names and the faces are shared too, so the work is done only once.

**Nothing lost.** Keep a copy on an external disk, with the names and the faces, and check later that
it is still whole. It knows each disk in all your computers, and
which photos are nowhere else.

## What it costs

- **The first time takes a while.** It downloads about 1 GB and looks at every photo once. With tens
  of thousands it takes hours, and the computer works harder meanwhile. You can pause it, or turn the
  computer off, and use what is ready. A graphics card makes it much faster.
- **You name the faces.** It puts together those of each person, and you say who they are.
- **The computer has to be on** to show photos on the television, unless you leave them in
  [a disk connected to it](docs/disco.md).

The interface is in Spanish for now.

## Get started

1. Download `Facefinder-Setup` from the [latest release](https://github.com/Santi-49/Facefinder/releases/latest) and open it.
2. Choose the folder with your photos. Everything inside it is used too.
3. Let it look at them. It does it once, and you can pause or turn the computer off.
4. Name the faces that appear most. With your family and closest friends, most of the work is done.

<div align="center">
<img src="docs/welcome.png" width="640" alt="The first screen, with one button to choose the folders">
</div>

> [!NOTE]
> Windows may warn that it does not know the program, as it is not signed. Choose
> **More info** and then **Run anyway**.

## Photos on the television

Open **Salvapantallas** and choose **Preparar la tele**. A guide shows each step, with what you
will see on the screen and the button to press.

<div align="center">
<img src="docs/television-guide.png" width="560" alt="One step of the guide, with a drawing of the television and its remote">
</div>

You need a television with Android TV or Google TV on the same Wi-Fi as the computer, and the
computer on while the photos are shown, or [a disk in the television](docs/disco.md).

## When you have guests

<div align="center">
<img src="docs/visits-guide.png" width="560" alt="The guide for visits: OK keeps a photo for the guests">
</div>

- **Before**: choose who is coming, and from what time to what time.
- **During**: every photo has at least one of them. With the remote, go back and forth or keep one.
- **On their phones**: they scan the code to see what is on, go back, search and download.
- **After**: the television goes back to your usual photos. Their link stops working the next morning.

Guests only reach the photos they are in, or only those you keep for them. The rest needs a PIN.

## How it works

```mermaid
flowchart LR
    A[Your folders] -->|read only| B[Find the faces]
    A --> C[Understand the picture]
    B --> D[(Local database)]
    C --> D
    D --> E[Search on the computer]
    D --> F[Television]
    F --> G[Phones on the same Wi-Fi]
```

1. **YuNet** finds the faces and **ArcFace** turns each one into 512 numbers, alike for the same
   person even years apart.
2. Faces are given to the people you have named only when it is sure. When it is not, it asks, or
   leaves them without a name.
3. **SigLIP 2** places photos and phrases in the same space, so words find what is seen.
4. Dates and places come from the files. The names of the places are looked up offline.

Photos are recognised by their content, so moving or renaming them loses nothing. Corrections are
saved at once and can be undone.

<details>
<summary><b>Where things are kept</b></summary>

- `data/faces.db`, next to the program: people, faces and settings. Updating never touches it.
- `%LOCALAPPDATA%\facefinder`: thumbnails, the log, and a copy of the database for each of the last
  seven days.
- The map is the only part that needs the internet once the models are downloaded. It asks
  OpenStreetMap for the drawing of the area in view.

</details>

<details>
<summary><b>Commands</b></summary>

| Command | What it does |
|---|---|
| `uv run faces app --browser` | Open the interface in the browser instead of a window |
| `uv run faces folder D:\Photos` | Add a folder with photos |
| `uv run faces index` | Process new photos; Ctrl+C to stop, run again to carry on |
| `uv run faces people` | List the people and how many photos they are in |
| `uv run faces find Ana Ben` | Photos with Ana and Ben together |
| `uv run faces find Ana Ben --any` | Photos with either of them |
| `uv run faces find Ana --from 2010 --to 2015 --copy C:\Temp\ana` | Filter by year and copy the photos |
| `uv run faces similar photo.jpg` | Find the person in a photo, even without a name |
| `uv run faces add Ana C:\photos-of-ana` | Learn a person from a photo or a folder of photos |
| `uv run faces rename "Grupo 24" Ana` | Name a group, or merge two people |
| `uv run faces gallery` | Save one face per person and year in `data/people` |
| `uv run faces identify --threshold 0.45` | Name the faces again; higher is stricter |

Put names with spaces in quotes.

</details>

<details>
<summary><b>Project structure</b></summary>

```text
src/facefinder/
├── index.py  engine.py  look.py  video.py      Look at the photos and videos
├── identify.py  group.py  absorb.py  suggest.py  Decide who is who
├── db.py  people.py  families.py  folders.py   What is known, and correcting it
├── search.py  dates.py  places.py  trips.py    Find it again
├── app.py  shell.py  pages.py  viewer.py       The program, and its window in window.py
├── saver.py  saver_web.py  explore.py          The screensaver, the phones and the guests
├── television.py  update.py                    Set up the television, and new versions
├── agents.py  cli.py                           The commands, also for AI agents
├── share.py  sync.py  news.py  recall.py       Other computers of the house
├── disks.py  hidden.py  register.py  vault.py  The disks of the house, known in all of them
├── disk.py  drives.py  externals.py  backup.py  The disk of the television, and the copies
└── static/                                     Pages, styles and icons
tv/       The app for the television
tools/    The Windows installer
tests/    The tests
```

</details>

## Contributors

<a href="https://github.com/Santi-49/Facefinder/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Santi-49/Facefinder" alt="Contributors">
</a>

Ideas and problems are welcome in the [issues](https://github.com/Santi-49/Facefinder/issues). To
change the code, start with [CONTRIBUTING.md](CONTRIBUTING.md).

## Credits

[YuNet](https://github.com/opencv/opencv_zoo) ·
[InsightFace](https://github.com/deepinsight/insightface) ·
[Progressive Teacher](https://github.com/opencv/opencv_zoo) ·
[OCEC](https://github.com/PINTO0309/OCEC) ·
[SigLIP 2](https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX) ·
[NiceGUI](https://nicegui.io) ·
[Leaflet](https://leafletjs.com) ·
[OpenStreetMap](https://www.openstreetmap.org/copyright)

The photos of the pictures above are free ones from [Burst](https://burst.shopify.com). The names,
the dates and the places are invented, and have nothing to do with the people in them.

> [!IMPORTANT]
> The face recognition model of InsightFace is for **non-commercial research purposes only**. It is
> downloaded from its authors and is not part of this repository.
