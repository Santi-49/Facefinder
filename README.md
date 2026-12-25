# Facefinder

Index a large collection of photos and videos once, then find anyone, anything or any
place in it in seconds. It runs entirely on your computer: no photo is uploaded anywhere.

## Getting started

On Windows, double-click `Facefinder.bat`. It installs what is missing, puts a
shortcut next to this folder and opens the program. Then add your folders of photos in
**Procesar** (top right).

On other systems, install [uv](https://docs.astral.sh/uv/) and run `uv run faces app`.

The first time it processes photos it downloads the models that are missing (up to
650 MB), and the first search with words downloads another one (300 MB).

## Moving to another computer

**Preparar copia para otro equipo**, in Procesar, creates a zip with the program, the
names and the faces, but no photos. Unzip it there, open it and say where each folder of
photos is. Nothing is processed again: photos are recognised by their content (SHA-256),
even if they were moved or renamed.

If the program and the photos share an external drive, just plug it in.

## The interface

- **Fotos**: choose one or more people, and years by dragging over the bars. Enlarge
  a photo to see who each face is, or copy the results to `Pictures\Facefinder`.
  Photos almost equal are shown as one pile. **Filtros** hides the less common options:
  nobody else in the photo, their age, and showing every copy.
- **Search box**: write what you look for, such as snow, a cake, a town, a word of the
  file name or somebody's name. Results come in sections: by place, by name and by what
  is seen. The last one is ordered by likeness and can be wrong.
- **Videos** appear among the photos. Opening one shows who is in it and when; choose a
  moment to jump to it. The formats the window cannot play open in your usual player.
- **Mapa**: the photos that know where they were taken, and those of the area in view.
- **Salvapantallas**: shows the photos of the people you choose on an Android television.
  What is on, what comes next and the settings can also be changed from a phone in the same
  network. To install it: `uv run --no-sync faces tv 192.168.1.20`, with the address of the
  television, and `--remove` to go back. The app is in `tv/`, and `tv/build.sh` builds it.
- **Other screens** of the house can show the same as the television, from the link in
  Salvapantallas. While there are guests, they can also search all the photos of those guests,
  and only those, with words, places, years and filters. If the user lets them, in
  **Otras pantallas**, they also go to the photo before or after and put photos in the queue. With the
  PIN of the settings, a screen can search all the photos for an hour.
- **Buscar con una foto**: bring any photo to find the people in it, named or not.
- **Personas**: answer whether two groups are the same person, and name the groups found. Writing an existing name joins both.
  People can be put in groups, to choose them all at once here, in **Fotos** and on the
  television. Those of the house go first and in no other group. Inside a person, choose the wrong faces to move, separate or remove them.
- **Procesar** (top right): how much is processed, how long is left, start and pause, and
  the folders with photos. Everything is saved every few photos, so you can pause, close the
  program or lose power: it carries on where it was.

Every correction is saved at once, can be undone and is never overwritten. Facefinder
also learns from it.

## Versions and the installer

Commits follow [Conventional Commits](https://www.conventionalcommits.org): `fix:` raises the
last number of the version, `feat:` the second and `feat!:` the first. On `main`, Release Please
keeps a pull request open with the next version and its changelog. Merging it creates the
release, and GitHub builds `Facefinder-Setup-X.Y.Z.exe` and attaches it.

The installed program looks for a new release every six hours, downloads it, checks its SHA-256
and offers to update. That needs the repository to be public.

`tools\build_exe.bat` builds the program in this computer, in `dist\Facefinder`. The data is
next to the `.exe`, in `data`, and updating or uninstalling never touches it.

## Commands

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

## How it works

1. **YuNet** finds the faces in each photo.
2. **ArcFace** (`w600k_r50`) turns each face into 512 numbers. Faces of the same
   person get similar numbers, even years apart.
3. `identify` compares every face with examples of each person, balanced by year. The
   faces it is very sure of become examples too, so it can follow children as they grow.
   It leaves a face without a name when it is not sure, and never uses a name twice in one
   photo.
4. The faces left are grouped by likeness when the same one appears four times or more.

5. **SigLIP 2** turns each photo, and each phrase you write, into 768 numbers, so that a
   photo is close to the words that describe it.
6. Videos are looked at about once per second. The faces in them only become examples
   once you confirm them.
7. The date and the position come from the file itself. The names of places come from a
   list included in the program, so no position is sent anywhere.

The map is the only part that needs the internet once the models are downloaded: it asks
OpenStreetMap for the drawing of the area in view.

Everything is stored in `data/faces.db` (SQLite). The original photos are only
read, never modified. Thumbnails and a daily backup of the database for each of the
last seven days live in `%LOCALAPPDATA%\facefinder`, next to `facefinder.log`.

| File | Purpose |
|---|---|
| `src/facefinder/model.py` | Downloading and running a model, on the graphics card if it can |
| `src/facefinder/engine.py` | Finding and recognising faces |
| `src/facefinder/look.py` | What is seen in a photo, and what a phrase means |
| `src/facefinder/index.py` | Finding and processing the photos and videos |
| `src/facefinder/video.py` | Reading videos |
| `src/facefinder/saver.py`, `saver_web.py`, `television.py` | The screensaver |
| `src/facefinder/metadata.py`, `places.py` | When and where, and the names of places |
| `src/facefinder/search.py` | Searching with words |
| `src/facefinder/folders.py` | The folders with photos |
| `src/facefinder/export.py` | The copy for another computer |
| `src/facefinder/upgrade.py` | Converting the first version of the database |
| `src/facefinder/identify.py` | Deciding who is who |
| `src/facefinder/group.py` | Grouping unknown faces |
| `src/facefinder/suggest.py` | Pairs that may be the same person |
| `src/facefinder/duplicates.py` | Copies and photos almost equal |
| `src/facefinder/dates.py` | Partial dates and ages |
| `src/facefinder/people.py` | Corrections, with undo |
| `src/facefinder/db.py` | Database and searches |
| `src/facefinder/media.py` | Thumbnails |
| `src/facefinder/processing.py` | Background work |
| `src/facefinder/app.py`, `shell.py`, `pages.py`, `viewer.py`, `lookup.py`, `atlas.py` | Interface |
| `src/facefinder/gallery.py` | Copying photos and faces out |
| `src/facefinder/cli.py` | Commands |

`data/` and `legacy/` hold personal data and are ignored by git. The
ArcFace model is licensed for non-commercial use only. Places come from
[GeoNames](https://www.geonames.org) (CC BY 4.0); `tools/build_places.py` builds the list.

## Development

```powershell
uv run ruff check .
uv run pytest
```
