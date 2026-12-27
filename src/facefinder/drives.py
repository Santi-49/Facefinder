"""Questions about a drive that may be damaged. None of them can stop the program.

When a drive is not connected, Python answers no. When it is failing, Windows gives an error even
if it is only asked whether a folder exists, and here that is also a no.
"""

import os
from pathlib import Path


def is_there(path: Path) -> bool:
    """Tell whether something can be reached."""
    try:
        return path.exists()
    except OSError:
        return False


def is_folder(path: Path) -> bool:
    """Tell whether a folder can be reached."""
    try:
        return path.is_dir()
    except OSError:
        return False


def is_file(path: Path) -> bool:
    """Tell whether a file can be reached."""
    try:
        return path.is_file()
    except OSError:
        return False


def settle(path: Path) -> Path:
    """Return the whole path of something, following the links if they can be read."""
    try:
        return path.resolve()
    except OSError:
        return Path(os.path.abspath(path))
