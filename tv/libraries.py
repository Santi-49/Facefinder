"""Bring the library of Google Cast for televisions, and all that it needs: python libraries.py <folder>."""

import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

GOOGLE = "https://dl.google.com/dl/android/maven2"
CENTRAL = "https://repo1.maven.org/maven2"
WANTED = [
    ("com.google.android.gms", "play-services-cast-tv", "21.1.1"),
    ("androidx.media", "media", "1.7.0"),
]


def fetch(group: str, name: str, version: str, kind: str) -> bytes:
    """Download a file of a library."""
    site = GOOGLE if group.startswith(("androidx", "com.google.android")) else CENTRAL
    path = f"{group.replace('.', '/')}/{name}/{version}/{name}-{version}.{kind}"
    with urllib.request.urlopen(f"{site}/{path}", timeout=60) as answer:
        return answer.read()


def order(version: str) -> list[int]:
    """Return a version as something to compare."""
    return [int(part) if part.isdigit() else 0 for part in re.split(r"[.-]", version)]


def main(folder: Path) -> None:
    """Write the newest version that somebody asks for of each library."""
    known, left = {}, list(WANTED)
    while left:
        group, name, version = left.pop()
        version = version.strip("[]").split(",")[0]
        if (group, name) in known and order(known[group, name][0]) >= order(version):
            continue
        text = re.sub(r'\sxmlns="[^"]+"', "", fetch(group, name, version, "pom").decode(), count=1)
        project = ET.fromstring(text)
        known[group, name] = version, project.findtext("packaging") or "jar"
        for one in project.findall("dependencies/dependency"):
            asked = one.findtext("version")
            if (
                asked
                and (one.findtext("scope") or "compile") in ("compile", "runtime")
                and one.findtext("optional") != "true"
            ):
                left.append((one.findtext("groupId"), one.findtext("artifactId"), asked))
    folder.mkdir(parents=True, exist_ok=True)
    for (group, name), (version, kind) in known.items():
        (folder / f"{group}.{name}.{kind}").write_bytes(fetch(group, name, version, kind))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
