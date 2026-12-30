"""Paths used by the project."""

import os
import sys
from pathlib import Path

# As an .exe, the data is next to it, so the folder can be moved or be in an external drive
FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "faces.db"
MODELS_DIR = DATA_DIR / "models"
# Thumbnails and backups live on the system drive, away from the photos
CACHE_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "facefinder"
DOOR = "open.port"  # where the program that is open says how to call it
RECOVER = "recover"  # next to the database, to begin again with its last good copy
EXPORT_DIR = Path.home() / "Pictures" / "Facefinder"
