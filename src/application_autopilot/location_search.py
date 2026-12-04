"""Offline place lookup and job-location matching for Discover jobs."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GAZETTEER_PATH = PROJECT_ROOT / "data" / "places.json"
EARTH_RADIUS_KM = 6371.0088


def _normalise(value: str) -> str:
    folded = unicodedata.normalize("NFKD", str(value or "").casefold())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    folded = folded.replace("ß", "ss")
    return " ".join(re.findall(r"[a-z0-9]+", folded))


@lru_cache(maxsize=1)
def load_places() -> tuple[dict, ...]:
    try:
        value = json.loads(GAZETTEER_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    places = value.get("places", []) if isinstance(value, dict) else []
    return tuple(item for item in places if isinstance(item, dict) and item.get("id"))


@lru_cache(maxsize=1)
def places_by_id() -> dict[str, dict]:
    return {str(item["id"]): item for item in load_places()}


def display_place(place: dict) -> str:
    name = str(place.get("name") or place.get("label") or "").strip()
    kind = str(place.get("kind") or "place")
    if kind == "country":
        return name
    parts = [str(place.get("region") or "").strip(), str(place.get("country") or "").strip()]
    detail = ", ".join(dict.fromkeys(item for item in parts if item and item.casefold() != name.casefold()))
    return f"{name} — {detail}" if detail else name


def place_options() -> tuple[str, ...]:
    return tuple(str(item["id"]) for item in load_places())


def get_place(value: str | dict) -> dict:
    if isinstance(value, dict):
        return value
    key = str(value or "").strip()
    place = places_by_id().get(key)
    if place:
        return place
    if key.startswith("custom:"):
        name = key.partition(":")[2]
        return {"id": key, "kind": "custom", "name": name, "aliases": [name]}
    name = key.split("—", 1)[0].split(",", 1)[0].strip()
    normalized_name = _normalise(name)
    if normalized_name:
        matches = [
            item for item in load_places()
            if normalized_name in {_normalise(alias) for alias in place_aliases(item)}
        ]
        if matches:
            # Prefer populated places for a plain city entry, then keep the
            # deterministic first record when the same name exists worldwide.
            matches.sort(key=lambda item: (item.get("kind") != "city", str(item.get("id"))))
            return matches[0]
    return {"id": "custom:" + key.casefold(), "kind": "custom", "name": key, "aliases": [key]}


def place_aliases(place: dict) -> list[str]:
    aliases = [str(place.get("name") or ""), str(place.get("ascii_name") or "")]
    aliases.extend(str(item) for item in place.get("aliases", []) if isinstance(item, str))
    # Keep search fan-out and matching bounded while preserving the main translated names.
    seen: set[str] = set()
    result: list[str] = []
    for alias in aliases:
        clean = " ".join(alias.split())
        normalized = _normalise(clean)
        if clean and normalized and normalized not in seen:
            seen.add(normalized)
            result.append(clean)
        if len(result) >= 12:
            break
    return result


def selected_places(values: list[str] | tuple[str, ...]) -> list[dict]:
    result: list[dict] = []
    seen: set[str] = set()
    for value in values:
        place = get_place(value)
        if not str(place.get("name") or "").strip():
            continue
        key = str(place.get("id") or _normalise(str(place.get("name"))))
        if key not in seen:
            seen.add(key)
            result.append(place)
    return result


def _contains_alias(text: str, aliases: list[str]) -> bool:
    normalized_text = f" {_normalise(text)} "
    return any(f" {_normalise(alias)} " in normalized_text for alias in aliases if _normalise(alias))


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    value = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(value)))


@lru_cache(maxsize=1)
def _city_alias_index() -> dict[str, tuple[dict, ...]]:
    aliases: dict[str, list[dict]] = {}
    for place in load_places():
        if place.get("kind") != "city":
            continue
        for alias in place_aliases(place):
            normalized = _normalise(alias)
            if normalized:
                aliases.setdefault(normalized, []).append(place)
    return {key: tuple(value) for key, value in aliases.items()}


def _mentioned_cities(text: str) -> list[dict]:
    words = _normalise(text).split()
    index = _city_alias_index()
    found: dict[str, dict] = {}
    for start in range(len(words)):
        for width in range(1, min(6, len(words) - start + 1)):
            phrase = " ".join(words[start:start + width])
            for place in index.get(phrase, ()):
                found[str(place["id"])] = place
    return list(found.values())


def _country_or_region_matches(place: dict, location: str, named_cities: list[dict]) -> bool:
    aliases = place_aliases(place)
    if _contains_alias(location, aliases):
        return True
    if place.get("kind") == "country":
        code = str(place.get("country_code") or "").upper()
        if code and re.search(rf"(?<![A-Z]){re.escape(code)}(?![A-Z])", location.upper()):
            return True
        return any(str(city.get("country_code") or "").upper() == code for city in named_cities)
    region_code = str(place.get("region_code") or "")
    return bool(region_code and any(str(city.get("region_code") or "") == region_code for city in named_cities))


def matches_selected_places(
    job: dict,
    places: list[dict],
    *,
    radius_by_id: dict[str, int] | None = None,
    include_description: bool = False,
) -> bool:
    """Match selected cities, regions, or countries against the posting location.

    Text matches are exact aliases on word boundaries after accent/punctuation
    normalisation. A city radius is applied only when the posting names a city
    from the bundled gazetteer and has coordinates.
    """
    if not places:
        return True
    location = " ".join(str(job.get(key) or "") for key in ("location", "workplace_type"))
    if include_description:
        location += " " + str(job.get("description_text") or "")[:4000]
    named_cities = _mentioned_cities(location)
    radius_by_id = radius_by_id or {}
    for place in places:
        aliases = place_aliases(place)
        if _contains_alias(location, aliases):
            return True
        kind = str(place.get("kind") or "")
        if kind in {"region", "country"} and _country_or_region_matches(place, location, named_cities):
            return True
        if kind == "city":
            try:
                radius = max(0, int(radius_by_id.get(str(place.get("id") or ""), 0)))
                latitude, longitude = float(place["latitude"]), float(place["longitude"])
            except (TypeError, ValueError, KeyError):
                radius = 0
            if radius:
                for city in named_cities:
                    try:
                        distance = _distance_km(latitude, longitude, float(city["latitude"]), float(city["longitude"]))
                    except (TypeError, ValueError, KeyError):
                        continue
                    if distance <= radius:
                        return True
    return False

