"""Shared, editable defaults for job-search titles and exclusions."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def load_role_families() -> tuple[dict, ...]:
    path = PROJECT_ROOT / "data" / "role_families.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    families = payload.get("families", []) if isinstance(payload, dict) else []
    result = []
    for family in families:
        if not isinstance(family, dict) or not str(family.get("id") or "").strip():
            continue
        languages = family.get("languages", {})
        terms = []
        if isinstance(languages, dict):
            for phrases in languages.values():
                if isinstance(phrases, list):
                    terms.extend(str(item).strip() for item in phrases if str(item).strip())
        result.append({**family, "terms": list(dict.fromkeys(terms))})
    return tuple(result)


def family_terms(family_ids: list[str] | tuple[str, ...]) -> list[str]:
    wanted = {str(item) for item in family_ids}
    return list(dict.fromkeys(
        phrase
        for family in load_role_families() if str(family.get("id")) in wanted
        for phrase in family.get("terms", [])
    ))


@lru_cache(maxsize=1)
def default_excluded_job_types() -> tuple[str, ...]:
    path = PROJECT_ROOT / "data" / "job_type_exclusions.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    terms = payload.get("title_only_terms", []) if isinstance(payload, dict) else []
    if not isinstance(terms, list):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in terms if str(item).strip()))


def excluded_title_hits(title: str, terms: list[str] | tuple[str, ...]) -> list[str]:
    lowered_title = str(title or "").casefold()
    return [
        phrase for phrase in terms
        if str(phrase).strip() and re.search(r"(?<!\w)" + re.escape(str(phrase).strip().casefold()) + r"(?!\w)", lowered_title)
    ]

