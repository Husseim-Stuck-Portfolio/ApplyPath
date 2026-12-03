"""Bring-your-own-data salary benchmarking.

Autopilot does not ship or scrape salary data. The user imports a CSV they are
allowed to use (union tables, a Glassdoor/Kununu export, own notes). Rows are
stored privately and matched to a job title by shared words, optionally
filtered by city. If no data exists, the feature simply stays empty.
"""

from __future__ import annotations

import csv
import re
import statistics
from io import StringIO

from application_autopilot.private_store import load_json, save_json

SALARY_FILE = "salary_benchmarks.json"
COLUMN_ALIASES = {
    "title": ("title", "role", "job", "job title", "position", "stelle", "jobtitel"),
    "city": ("city", "location", "ort", "stadt"),
    "company": ("company", "employer", "firma", "unternehmen"),
    "min": ("min", "minimum", "low", "salary min", "von"),
    "median": ("median", "salary", "avg", "average", "mean", "gehalt", "mittelwert"),
    "max": ("max", "maximum", "high", "salary max", "bis"),
    "currency": ("currency", "währung", "waehrung"),
    "year": ("year", "jahr"),
    "source": ("source", "quelle"),
}
STOP_WORDS = {"m", "w", "d", "f", "x", "in", "and", "und", "the", "of", "for", "junior", "senior", "mid", "level"}


def _number(value: object) -> float | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    raw = re.sub(r"[^\d,.\-k]", "", raw.casefold())
    multiplier = 1000 if raw.endswith("k") else 1
    raw = raw.rstrip("k")
    if raw.count(",") and raw.count("."):
        raw = raw.replace(".", "").replace(",", ".") if raw.rfind(",") > raw.rfind(".") else raw.replace(",", "")
    elif raw.count(",") == 1 and len(raw.split(",")[1]) == 3:
        raw = raw.replace(",", "")
    elif raw.count(".") == 1 and len(raw.split(".")[1]) == 3:
        raw = raw.replace(".", "")
    else:
        raw = raw.replace(",", ".")
    try:
        return float(raw) * multiplier
    except ValueError:
        return None


def parse_salary_csv(text: str, default_source: str = "Imported CSV") -> list[dict]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        raise ValueError("The CSV needs a header row.")
    mapping: dict[str, str] = {}
    for field in reader.fieldnames:
        key = field.strip().casefold()
        for target, aliases in COLUMN_ALIASES.items():
            if key in aliases and target not in mapping:
                mapping[target] = field
    if "title" not in mapping or not ({"median", "min", "max"} & mapping.keys()):
        raise ValueError("The CSV needs a title/role column and at least one of median/salary, min or max.")
    rows = []
    for raw in reader:
        title = str(raw.get(mapping["title"]) or "").strip()
        if not title:
            continue
        low = _number(raw.get(mapping.get("min", ""), ""))
        mid = _number(raw.get(mapping.get("median", ""), ""))
        high = _number(raw.get(mapping.get("max", ""), ""))
        if mid is None and low is not None and high is not None:
            mid = (low + high) / 2
        if mid is None and low is None and high is None:
            continue
        rows.append({
            "title": title[:200],
            "city": str(raw.get(mapping.get("city", ""), "") or "").strip()[:100],
            "company": str(raw.get(mapping.get("company", ""), "") or "").strip()[:150],
            "min": low,
            "median": mid,
            "max": high,
            "currency": str(raw.get(mapping.get("currency", ""), "") or "EUR").strip()[:8] or "EUR",
            "year": str(raw.get(mapping.get("year", ""), "") or "").strip()[:8],
            "source": str(raw.get(mapping.get("source", ""), "") or default_source).strip()[:120],
        })
    return rows


def load_salary_rows(directory=None) -> list[dict]:
    return [row for row in load_json(SALARY_FILE, [], directory) if isinstance(row, dict)]


def save_salary_rows(rows: list[dict], directory=None):
    return save_json(SALARY_FILE, rows, directory)


def _words(value: str) -> set[str]:
    return {word for word in re.findall(r"[a-zäöüß0-9]+", value.casefold()) if word not in STOP_WORDS and len(word) > 1}


def lookup_salary(rows: list[dict], title: str, city: str = "", *, min_overlap: float = 0.5) -> dict:
    wanted = _words(title)
    if not wanted:
        return {"count": 0, "matches": []}
    matches = []
    for row in rows:
        words = _words(str(row.get("title") or ""))
        if not words:
            continue
        overlap = len(wanted & words) / len(wanted | words)
        if overlap < min_overlap and not (words <= wanted or wanted <= words):
            continue
        if city and row.get("city") and city.casefold() not in str(row["city"]).casefold():
            continue
        matches.append({**row, "similarity": round(overlap, 2)})
    values = [row["median"] for row in matches if isinstance(row.get("median"), (int, float))]
    result = {"count": len(matches), "matches": sorted(matches, key=lambda row: -row["similarity"])[:25]}
    if values:
        values.sort()
        result.update({
            "low": min(values),
            "median": statistics.median(values),
            "high": max(values),
            "p25": values[max(0, round(0.25 * (len(values) - 1)))],
            "p75": values[min(len(values) - 1, round(0.75 * (len(values) - 1)))],
            "currency": matches[0].get("currency") or "EUR",
        })
    return result
