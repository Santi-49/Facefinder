"""Build src/facefinder/static/places.tsv.gz from GeoNames (CC BY 4.0).

Download cities500.zip, admin1CodesASCII.txt, admin2Codes.txt and alternateNamesV2.zip from
https://download.geonames.org/export/dump/ and a JSON with the country names in Spanish by
code, then run: python tools/build_places.py FOLDER
"""

import csv
import gzip
import io
import json
import sys
import zipfile
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "src/facefinder/static/places.tsv.gz"
LARGE = 5000  # smaller towns keep their local name


def rows(folder: Path, archive: str, name: str):
    """Read a table inside a zip."""
    with zipfile.ZipFile(folder / archive) as zipped, zipped.open(name) as file:
        text = io.TextIOWrapper(file, "utf-8", newline="")
        yield from csv.reader(text, delimiter="\t", quoting=csv.QUOTE_NONE)


def main(folder: Path) -> None:
    """Write latitude, longitude, town, region and country for every town."""
    countries = json.loads((folder / "countries.json").read_text("utf-8"))
    towns = [
        town
        for town in rows(folder, "cities500.zip", "cities500.txt")
        if town[7] != "PPLX"  # districts: people look for the city
    ]
    towns.sort(key=lambda town: -int(town[14] or 0))  # searching a name finds the largest one
    regions = {}
    for name in ("admin1CodesASCII.txt", "admin2Codes.txt"):
        for line in (folder / name).read_text("utf-8").splitlines():
            code, text, _, geoname = line.split("\t")
            regions[code] = text, geoname
    wanted = {town[0] for town in towns if int(town[14] or 0) >= LARGE}
    wanted |= {geoname for _, geoname in regions.values()}

    spanish: dict[str, tuple[bool, str]] = {}
    for row in rows(folder, "alternateNamesV2.zip", "alternateNamesV2.txt"):
        _, geoname, language, name, preferred, short, colloquial, historic, *_ = row
        if language == "es" and geoname in wanted and not (short or colloquial or historic):
            if geoname not in spanish or preferred:
                spanish[geoname] = bool(preferred), name

    with gzip.open(OUTPUT, "wt", encoding="utf-8", newline="\n") as file:
        for town in towns:
            geoname, name, latitude, longitude = town[0], town[1], town[4], town[5]
            country, first, second = town[8], town[10], town[11]
            region = regions.get(f"{country}.{first}.{second}") if country == "ES" else None
            region = region or regions.get(f"{country}.{first}") or ("", "")
            region_name = spanish.get(region[1], (0, region[0]))[1].removeprefix("Provincia de ")
            name = spanish.get(geoname, (0, name))[1]
            values = (f"{float(latitude):.3f}", f"{float(longitude):.3f}", name, region_name,
                      countries.get(country, country))  # fmt: skip
            file.write("\t".join(values) + "\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
