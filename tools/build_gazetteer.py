#!/usr/bin/env python3
"""Build Hirondesk's compact, offline GeoNames place index.

The upstream alternateNamesV2 archive is large. This script streams it and
keeps only alternate names for cities15000, first-level regions, and countries
in English, German, French, Spanish, and Italian.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import tempfile
import urllib.request
import zipfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "data" / "places.json"
DOWNLOADS = {
    "cities": "https://download.geonames.org/export/dump/cities15000.zip",
    "alternate_names": "https://download.geonames.org/export/dump/alternateNamesV2.zip",
    "admin1": "https://download.geonames.org/export/dump/admin1CodesASCII.txt",
    "countries": "https://download.geonames.org/export/dump/countryInfo.txt",
}
LANGUAGES = ("en", "de", "fr", "es", "it")


def download(url: str, destination: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "Hirondesk gazetteer builder"})
    with urllib.request.urlopen(request, timeout=90) as response, destination.open("wb") as target:
        while chunk := response.read(1024 * 1024):
            target.write(chunk)


@contextmanager
def open_zip_text(path: Path, preferred_name: str):
    with zipfile.ZipFile(path) as archive:
        member = next((name for name in archive.namelist() if name.endswith(preferred_name)), None)
        if member is None:
            raise ValueError(f"{path.name} does not contain {preferred_name}.")
        with archive.open(member) as binary_stream:
            with io.TextIOWrapper(binary_stream, encoding="utf-8", errors="replace") as stream:
                yield stream


def read_countries(path: Path) -> dict[str, dict]:
    result: dict[str, dict] = {}
    with path.open(encoding="utf-8", errors="replace") as stream:
        for row in csv.reader(stream, delimiter="\t"):
            if not row or row[0].startswith("#") or len(row) <= 16:
                continue
            code, name = row[0].strip(), row[4].strip()
            if not code or not name:
                continue
            result[code] = {
                "id": f"country:{code}",
                "kind": "country",
                "geoname_id": row[16].strip(),
                "name": name,
                "ascii_name": name,
                "country_code": code,
                "aliases": set(),
            }
    return result


def read_regions(path: Path, countries: dict[str, dict]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    with path.open(encoding="utf-8", errors="replace") as stream:
        for row in csv.reader(stream, delimiter="\t"):
            if len(row) < 4:
                continue
            code, name, ascii_name, geoname_id = (item.strip() for item in row[:4])
            country_code = code.split(".", 1)[0]
            if not name or country_code not in countries:
                continue
            result[code] = {
                "id": f"region:{code}",
                "kind": "region",
                "name": name,
                "ascii_name": ascii_name,
                "geoname_id": geoname_id,
                "country_code": country_code,
                "country": countries[country_code]["name"],
                "region_code": code,
                "aliases": set(),
            }
    return result


def read_cities(path: Path, countries: dict[str, dict], regions: dict[str, dict]) -> list[dict]:
    cities: list[dict] = []
    with open_zip_text(path, "cities15000.txt") as stream:
        for row in csv.reader(stream, delimiter="\t"):
            if len(row) < 15 or row[6] != "P":
                continue
            country_code = row[8].strip()
            if country_code not in countries:
                continue
            region_code = f"{country_code}.{row[10].strip()}" if row[10].strip() else ""
            region = regions.get(region_code)
            try:
                latitude, longitude = float(row[4]), float(row[5])
            except ValueError:
                continue
            cities.append({
                "id": f"city:{row[0].strip()}",
                "kind": "city",
                "name": row[1].strip(),
                "ascii_name": row[2].strip(),
                "country_code": country_code,
                "country": countries[country_code]["name"],
                "region": region["name"] if region else "",
                "region_code": region_code if region else "",
                "latitude": latitude,
                "longitude": longitude,
                "aliases": set(),
            })
    return cities


def add_alternate_names(path: Path, geoname_ids: dict[str, dict]) -> None:
    with open_zip_text(path, "alternateNamesV2.txt") as stream:
        for row in csv.reader(stream, delimiter="\t"):
            if len(row) < 4 or row[2].strip().lower() not in LANGUAGES:
                continue
            place = geoname_ids.get(row[1].strip())
            name = row[3].strip()
            if place is not None and name and len(name) <= 120:
                place["aliases"].add(name)
                language_aliases = place.setdefault("_aliases_by_language", {}).setdefault(row[2].strip().lower(), [])
                if name not in language_aliases:
                    language_aliases.append(name)


def serialise(place: dict) -> dict:
    result = dict(place)
    ordered_aliases: list[str] = []
    seen: set[str] = set()
    by_language = place.get("_aliases_by_language", {})
    for language in LANGUAGES:
        names = by_language.get(language, [])
        for name in sorted(names, key=str.casefold):
            if name.casefold() not in seen:
                seen.add(name.casefold())
                ordered_aliases.append(name)
    for name in sorted(place.get("aliases", ()), key=str.casefold):
        if name.casefold() not in seen:
            seen.add(name.casefold())
            ordered_aliases.append(name)
    result.pop("_aliases_by_language", None)
    result["aliases"] = ordered_aliases
    return result


def build(output: Path, source_files: dict[str, Path] | None = None) -> tuple[int, int]:
    with tempfile.TemporaryDirectory(prefix="hirondesk-geonames-") as temporary:
        temporary_path = Path(temporary)
        local_files: dict[str, Path] = dict(source_files or {})
        if not local_files:
            for name, url in DOWNLOADS.items():
                local_path = temporary_path / Path(url).name
                print(f"Downloading GeoNames {name}…")
                download(url, local_path)
                local_files[name] = local_path
        missing = set(DOWNLOADS) - set(local_files)
        if missing:
            raise ValueError("Missing GeoNames source files: " + ", ".join(sorted(missing)))

        countries = read_countries(local_files["countries"])
        regions = read_regions(local_files["admin1"], countries)
        cities = read_cities(local_files["cities"], countries, regions)
        country_by_id = {item["geoname_id"]: item for item in countries.values() if item.get("geoname_id")}
        region_by_id = {item["geoname_id"]: item for item in regions.values() if item.get("geoname_id")}
        selected_ids = {
            **country_by_id,
            **region_by_id,
            **{city["id"].split(":", 1)[1]: city for city in cities},
        }
        add_alternate_names(local_files["alternate_names"], selected_ids)

        places = [serialise(item) for item in countries.values()]
        places.extend(serialise(item) for item in regions.values())
        places.extend(serialise(item) for item in cities)
        places.sort(key=lambda item: (item["kind"], item["name"].casefold(), item["id"]))
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": "GeoNames cities15000, admin1CodesASCII, countryInfo, and alternateNamesV2",
            "license": "Creative Commons Attribution 4.0 (CC BY 4.0)",
            "attribution": "GeoNames geographical database, https://www.geonames.org/",
            "updated_on": date.today().isoformat(),
            "alternate_name_languages": list(LANGUAGES),
            "places": places,
        }
        output.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return len(cities), len(regions) + len(countries)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="output JSON path (default: data/places.json)")
    parser.add_argument("--cities-archive", type=Path, help="use a local cities15000.zip archive")
    parser.add_argument("--alternate-names-archive", type=Path, help="use a local alternateNamesV2.zip archive")
    parser.add_argument("--admin1-file", type=Path, help="use a local admin1CodesASCII.txt file")
    parser.add_argument("--country-file", type=Path, help="use a local countryInfo.txt file")
    args = parser.parse_args()
    supplied = (args.cities_archive, args.alternate_names_archive, args.admin1_file, args.country_file)
    source_files = None
    if any(supplied):
        if not all(supplied):
            parser.error("provide all four local GeoNames files, or none to download them")
        source_files = {
            "cities": args.cities_archive.expanduser().resolve(),
            "alternate_names": args.alternate_names_archive.expanduser().resolve(),
            "admin1": args.admin1_file.expanduser().resolve(),
            "countries": args.country_file.expanduser().resolve(),
        }
    cities, other_places = build(args.output.expanduser().resolve(), source_files)
    print(f"Wrote {cities:,} cities and {other_places:,} regions/countries to {args.output}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

