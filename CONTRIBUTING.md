# Contributing

Thank you for wanting to help. Problems and ideas go in the
[issues](https://github.com/Santi-49/Facefinder/issues); please do not attach photos of people
without their permission.

## Run it from the code

On Windows, double-click `Facefinder.bat`: it installs [uv](https://docs.astral.sh/uv/) if it is
missing and opens the program. On any system:

```powershell
uv sync
uv run faces app --browser
```

## Before sending a change

```powershell
uv run ruff check .
uv run ruff format .
uv run pytest
```

- Keep it simple, with type hints in public functions and comments in British English.
- Never write to the user's photos. They are only read.
- Never commit photos, faces or names of real people, nor the `data` folder.
- The interface is for people who are not technical: plain words, and few things at once.

## Commits and versions

Commits follow [Conventional Commits](https://www.conventionalcommits.org): `fix:` raises the last
number of the version, `feat:` the second and `feat!:` the first. On `main`, Release Please keeps a
pull request open with the next version and its changelog. Merging it creates the release, and
GitHub builds the installer and attaches it.

The installed program looks for a new release every six hours, checks its SHA-256 and offers to
update.

## Build

| What | How |
|---|---|
| The program, in `dist\Facefinder` | `tools\build_exe.bat` |
| The app for the television | `sh tv/build.sh path/to/android/sdk` |
| Leave the photos in a disk, for a television without the computer | See [docs/disco.md](docs/disco.md) |
| Share the names among several computers | See [docs/ordenadores.md](docs/ordenadores.md) |
| Install that app without the interface | `uv run --no-sync faces tv 192.168.1.20`, and `--remove` to go back |
