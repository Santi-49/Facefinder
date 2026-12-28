"""A file with what is needed to find a problem from another computer, without private things."""

import csv
import io
import json
import os
import platform
import re
import shutil
import sqlite3
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from . import db, journal, starts

MEDIA = r"(?:jpe?g|png|heic|heif|gif|bmp|tiff?|webp|avif|dng|cr2|nef|arw|mp4|mov|avi|mkv|m4v|3gp|mpe?g|wmv|mts|m2ts)"  # noqa: E501
# What of ours says a path of the program, which helps and tells nothing
OUR_PATH = re.compile(
    r"""[^\s"']*(?:[^\n"']*?)[\\/]((?:site-packages|_internal|facefinder|Lib|lib)[\\/][^\n"']*\.py[a-z]?)"""
)  # noqa: E501
PATH = re.compile(r"""(?:\b[A-Za-z]:[\\/]|\\\\|(?<![\w/:.])/(?=[^/\s]+/))[^\n"'<>|:*?]*""")
FILE = re.compile(rf"""(?m)(^|: |["'])((?:[A-Z][a-z]+ )?)([^\n:"'\[\]]*\.({MEDIA}))\b""", re.I)
ADDRESS = re.compile(r"\b(?!127\.0\.0\.1\b)\d{1,3}(?:\.\d{1,3}){3}\b")
HARDWARE = re.compile(r"\b[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}\b", re.I)
KEY = re.compile(r"(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{16,}(?![\w-])")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

COMMON = {"facefinder", "users", "fotos", *starts.STEPS}  # they say nothing, and are in the log

ABOUT = """INFORME DE FACEFINDER

Sirve para encontrar un fallo, o por qué algo va lento, desde otro ordenador. Se lo puedes pasar a
una persona o a un asistente de IA, junto con lo que has notado y a qué hora ha sido.

No lleva fotos. Antes de guardarlo se quitan los nombres de personas, carpetas, archivos y
ordenadores, las direcciones y las claves. En su lugar pone [nombre], [ruta], [archivo],
[dirección] o [clave]. Son archivos de texto: puedes leerlos antes de enviarlo.

- informe.txt: este resumen.
- arranques.csv: cuánto ha tardado en abrirse cada vez. Son segundos desde que se pulsa el icono.
- ajustes.json: los ajustes que son números o sí o no. Los textos no están.
- registro: lo que ha ido pasando, en inglés. El más nuevo es facefinder.log, y cada número es más
  antiguo. En crash.log queda lo que cierra el programa de golpe, aunque Windows también anota ahí
  avisos sin importancia.
"""


class Cleaner:
    """Takes out of a text what is of the family. What is not sure is taken out too."""

    def __init__(self, private: Iterable[str]) -> None:
        words = sorted({word.strip() for word in private if word and len(word.strip()) > 2},
                       key=len, reverse=True)  # fmt: skip
        self._names = [
            re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, words[i : i + 500])) + r")(?!\w)",
                       re.IGNORECASE)
            for i in range(0, len(words), 500)
        ]  # fmt: skip
        self._addresses: dict[str, str] = {}

    def clean(self, text: str) -> str:
        """Return the text without private things."""
        kept: list[str] = []

        def keep(found: re.Match) -> str:
            kept.append(found[1].replace("\\", "/"))
            return f"\0{len(kept) - 1}\0"

        text = OUR_PATH.sub(keep, text)
        text = PATH.sub(_hide_path, text)
        text = FILE.sub(lambda found: f"{found[1]}{found[2]}[archivo].{found[4]}", text)
        text = EMAIL.sub("[correo]", text)
        for names in self._names:
            text = names.sub("[nombre]", text)
        text = HARDWARE.sub("[aparato]", text)
        text = ADDRESS.sub(self._hide_address, text)
        text = KEY.sub("[clave]", text)
        return re.sub("\0(\\d+)\0", lambda found: kept[int(found[1])], text)

    def _hide_address(self, found: re.Match) -> str:
        """Give each address a number, to be able to tell one from another."""
        return self._addresses.setdefault(found[0], f"[dirección {len(self._addresses) + 1}]")


def _hide_path(found: re.Match) -> str:
    end = re.search(rf"\.{MEDIA}\b", found[0], re.I)
    return f"[ruta]{end[0]}" if end else "[ruta] "


def _strings(value: object) -> Iterator[str]:
    """Return every text in a setting, however deep it is."""
    if isinstance(value, dict):
        for key, inside in value.items():
            yield str(key)
            yield from _strings(inside)
    elif isinstance(value, list):
        for inside in value:
            yield from _strings(inside)
    elif isinstance(value, str):
        yield value


def _load(value: object) -> object:
    try:
        return json.loads(value) if isinstance(value, (str, bytes)) else value
    except ValueError:
        return value if isinstance(value, str) else None


def list_private(con: sqlite3.Connection) -> set[str]:
    """Return the names that are known here, whoever or whatever they belong to."""
    found = {name for (name,) in con.execute("SELECT name FROM people WHERE name IS NOT NULL")}
    found |= {part for name in found for part in name.split()}
    for (path,) in con.execute("SELECT path FROM folders"):
        found |= {path, *(part for part in re.split(r"[\\/]", path) if len(part) > 2)}
    for (value,) in con.execute("SELECT value FROM settings"):
        # A plain word in lower case is a choice of the program, as 'window'
        found |= {t for t in _strings(_load(value)) if not re.fullmatch(r"[a-z_]+|[\d.]*", t)}
    found |= {platform.node(), Path.home().name, os.environ.get("USERNAME", "")}
    return {name for name in found if name.lower() not in COMMON}


def _plain(key: str, value: object) -> object:
    """Leave only the numbers of a setting, and what is on or off."""
    if value and re.search(r"secret|library|key|pin|_id$|_ip$|^now$", key):
        return "(no se dice)"
    if isinstance(value, dict):
        if key == "saver":  # only here the names inside are of the program, and not of anybody
            return {name: _plain(name, one) for name, one in value.items()}
        return f"{len(value)} datos"
    if isinstance(value, list):
        return f"{len(value)} datos"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "(texto)" if value else ""


def _ram() -> str:
    if os.name != "nt":
        return f"{os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 1e9:.0f} GB"
    import ctypes

    found = (ctypes.c_ulonglong * 8)()
    found[0] = 64  # the size, and how much is used goes in the upper half
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(found))
    return f"{found[1] / 1e9:.0f} GB, {found[2] / 1e9:.1f} libres"


def describe(con: sqlite3.Connection, database: Path, cache: Path, version: str) -> list[str]:
    """Return what is known of the computer and of the library, in lines."""
    import onnxruntime

    def ask(query: str) -> int:
        return con.execute(query).fetchone()[0]

    def size(path: Path) -> str:
        return f"{path.stat().st_size / 1e6:.0f} MB" if path.exists() else "no hay"

    lines = [
        f"Versión: {version}",
        f"Hecho el: {datetime.now():%d/%m/%Y %H:%M}",
        f"Sistema: {platform.platform()}, {platform.machine()}",
        f"Procesador: {platform.processor() or 'desconocido'}, {os.cpu_count()} hilos",
        f"Memoria del ordenador: {_ram()}",
        f"Memoria que usa el programa: {journal.memory()} MB",
        f"Puede calcular con: {', '.join(onnxruntime.get_available_providers())}",
        f"Fotos y vídeos: {ask('SELECT COUNT(*) FROM photos')}",
        f"Caras: {ask('SELECT COUNT(*) FROM faces')}",
        f"Personas: {ask('SELECT COUNT(*) FROM people')}",
        f"Carpetas: {ask('SELECT COUNT(*) FROM folders')}",
        f"Base de datos: {size(database)}, sin pasar {size(database.with_name('faces.db-wal'))}",
    ]
    for what, place in (("los datos", database.parent), ("las miniaturas", cache)):
        try:
            lines.append(
                f"Libre en el disco de {what}: {shutil.disk_usage(place).free / 1e9:.0f} GB"
            )  # noqa: E501
        except OSError:
            lines.append(f"El disco de {what} no contesta")
    return lines


def write_starts(told: list[dict]) -> str:
    """Return the times that it took to open, as a table."""
    text = io.StringIO()
    table = csv.writer(text, delimiter=";", lineterminator="\n")
    table.writerow(["cuándo", "versión", "sin ventana", "segundos con el ordenador encendido",
                    *starts.STEPS.values(), "se cerró bien"])  # fmt: skip
    for one in told:
        steps = [str(one["steps"].get(step, "")).replace(".", ",") for step in starts.STEPS]
        hidden, closed = ("sí" if one.get(key) else "no" for key in ("hidden", "closed"))
        opened = [one.get("when"), one.get("version"), hidden, one.get("computer_on")]
        table.writerow([*opened, *steps, closed])
    return text.getvalue()


def summarise(text: str) -> list[str]:
    """Return what went wrong more often, which is where to begin."""
    said = re.findall(r"^\S+ \S+ (WARNING|ERROR|CRITICAL) (\S+): (.*)$", text, re.M)
    kinds = re.findall(r"^(?:\w+\.)*(\w+(?:Error|Exception|Interrupt))\b", text, re.M)
    lines = [f"{times:>5}  {level}  {who}: {what[:140]}"
             for (level, who, what), times in Counter(said).most_common(25)]  # fmt: skip
    if kinds:
        lines += ["", "Tipos de error: " + ", ".join(
            f"{kind} ({times})" for kind, times in Counter(kinds).most_common(12))]  # fmt: skip
    return lines or ["Nada"]


def build(database: Path, cache: Path, target: Path, version: str) -> Path:
    """Write the report in a folder, and return its file."""
    con = db.connect(database)
    try:
        cleaner = Cleaner(list_private(con))
        about = describe(con, database, cache, version)
        settings = {key: _plain(key, _load(value))
                    for key, value in con.execute("SELECT key, value FROM settings ORDER BY key")
                    if re.fullmatch(r"[a-z_]+", key)}  # fmt: skip
    finally:
        con.close()
    logs = {path.name: cleaner.clean(path.read_text("utf-8", "replace"))
            for path in journal.list_files(cache)}  # fmt: skip
    told = starts.read(cache)
    last = [f"{one['steps']['photos']:>6} s  {one.get('when')}  {one.get('version')}"
            for one in told if "photos" in one["steps"]][-10:]  # fmt: skip
    parts = [ABOUT, "EL ORDENADOR", *about, ""]
    parts += ["LO QUE HA TARDADO EN ENSEÑAR LAS FOTOS", *(last or ["Aún no se ha medido"]), ""]
    parts += ["AVISOS Y ERRORES, LOS MÁS REPETIDOS PRIMERO", *summarise("\n".join(logs.values()))]
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"Informe de Facefinder {datetime.now():%Y-%m-%d %H.%M.%S}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as pack:
        pack.writestr("informe.txt", "\r\n".join("\n".join(parts).splitlines()) + "\r\n")
        pack.writestr("arranques.csv", "\ufeff" + write_starts(told))  # Excel needs the mark
        pack.writestr("ajustes.json", json.dumps(settings, indent=2, ensure_ascii=False))
        for name, text in logs.items():
            pack.writestr(f"registro/{name}", text)
    return path
