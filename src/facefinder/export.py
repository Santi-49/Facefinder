"""Pack the program and everything it knows, to use it in another computer."""

import sqlite3
import tempfile
import zipfile
from pathlib import Path
from uuid import uuid4

from .config import DB_PATH, FROZEN, MODELS_DIR, ROOT
from .engine import DETECTOR, RECOGNISER

SOURCE = ("Facefinder.bat", "README.md", "pyproject.toml", "uv.lock", "src", "tools")
PROGRAM = ("Facefinder.exe", "_internal") if FROZEN else SOURCE


def export(target: Path) -> Path:
    """Write a zip with the program, the names, the faces and the models, but no photos."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as folder,
        zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as pack,
    ):
        copy = Path(folder, "faces.db")
        source, copied = sqlite3.connect(DB_PATH), sqlite3.connect(copy)
        source.backup(copied)
        # From now on the two databases differ, so they must not share thumbnails
        with copied:
            copied.execute(
                "INSERT OR REPLACE INTO settings VALUES ('library', ?)", (uuid4().hex[:8],)
            )
        source.close()
        copied.close()
        pack.write(copy, "Facefinder/data/faces.db")
        for name in PROGRAM:
            path = ROOT / name
            for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
                if file.is_file() and "__pycache__" not in file.parts:
                    pack.write(file, Path("Facefinder", file.relative_to(ROOT)))
        for name in (DETECTOR, RECOGNISER):  # the others are quicker to download again
            if (MODELS_DIR / name).exists():
                pack.write(MODELS_DIR / name, f"Facefinder/data/models/{name}")
    return target
