"""Write the licences of everything that goes inside the installer, which most of them ask for."""

import re
from importlib.metadata import distribution
from pathlib import Path

ABOUT = """FACEFINDER: LICENCIAS DE LO QUE LLEVA DENTRO

Facefinder usa el trabajo de otras personas. Aquí están sus licencias.

MODELOS, que se descargan la primera vez
- YuNet, de OpenCV Zoo, encuentra las caras: licencia MIT.
- MobileFaceNet de Progressive Teacher, de OpenCV Zoo, ve quién sonríe: licencia Apache 2.0.
- OCEC, de Katsuya Hyodo, ve si los ojos están abiertos: licencia MIT.
- SigLIP 2, de Google, describe lo que se ve: licencia Apache 2.0.
- buffalo_l, de InsightFace, distingue a las personas: sus autores solo lo dejan usar para
  investigación, sin fines comerciales.

VÍDEO
PyAV incluye FFmpeg, x264 y x265. Los dos últimos tienen licencia GPL.
"""


def _needed(name: str, found: dict[str, object]) -> dict[str, object]:
    """Add a library and those that it needs, if they are installed."""
    key = re.sub(r"[-_.]+", "-", name).lower()
    if key in found:
        return found
    try:
        found[key] = one = distribution(name)
    except ModuleNotFoundError:  # it is for another system
        return found
    for need in one.requires or ():
        if "extra ==" not in need:
            _needed(re.match(r"[\w.-]+", need)[0], found)
    return found


def write(path: Path) -> Path:
    """Write them all in a file."""
    parts = [ABOUT]
    for key, one in sorted(_needed("facefinder", {}).items()):
        if key == "facefinder":
            continue
        about = one.metadata
        kind = about.get("License-Expression") or (about.get("License") or "").split("\n")[0][:80]
        texts = [
            file.locate().read_text("utf-8", "replace")
            for file in one.files or ()
            if re.match(r"(LICEN[CS]E|COPYING|NOTICE)", file.name, re.IGNORECASE)
            and file.suffix not in (".py", ".pyc")
            and file.locate().is_file()
        ]
        parts.append(
            "\n".join(["=" * 80, f"{about['Name']} {one.version}  {kind}", "=" * 80, *texts])
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n\n".join(parts), "utf-8")
    return path


if __name__ == "__main__":
    print(write(Path("build/LICENCIAS.txt")))
