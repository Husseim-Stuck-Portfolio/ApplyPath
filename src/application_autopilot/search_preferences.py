"""Shared, editable defaults for job-search titles and exclusions."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


CUSTOM_FAMILIES_FILE = "role_families_custom.json"


def _custom_store(directory=None) -> dict:
    from application_autopilot.private_store import load_json

    value = load_json(CUSTOM_FAMILIES_FILE, {}, directory)
    value = value if isinstance(value, dict) else {}
    families = [item for item in value.get("families", []) if isinstance(item, dict) and str(item.get("id") or "").startswith("custom-")]
    hidden = [str(item) for item in value.get("hidden", []) if str(item).strip()]
    return {"families": families, "hidden": hidden}


def _save_custom_store(store: dict, directory=None) -> None:
    from application_autopilot.private_store import save_json

    save_json(CUSTOM_FAMILIES_FILE, store, directory)


def builtin_role_family_ids() -> set[str]:
    path = PROJECT_ROOT / "data" / "role_families.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    return {str(item.get("id")) for item in payload.get("families", []) if isinstance(item, dict) and item.get("id")}


def add_custom_family(name: str, titles: list[str], description: str = "", directory=None) -> str:
    """Save a job family the user wrote (a name plus the job titles it covers) for future searches. Returns its id."""
    name = " ".join(str(name or "").split())[:80]
    terms = list(dict.fromkeys(" ".join(str(item).split())[:120] for item in titles if str(item).strip()))[:60]
    if not name:
        raise ValueError("Give the family a name, for example Data Analytics.")
    if not terms:
        raise ValueError("Add at least one job title, for example Data Analyst.")
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "family"
    store = _custom_store(directory)
    taken = {str(item["id"]) for item in store["families"]}
    family_id, number = f"custom-{slug}", 2
    while family_id in taken:
        family_id, number = f"custom-{slug}-{number}", number + 1
    store["families"].append({"id": family_id, "name": name, "description": " ".join(str(description or "").split())[:200],
                              "languages": {"any": terms}})
    _save_custom_store(store, directory)
    return family_id


def remove_family(family_id: str, directory=None) -> None:
    """Delete one of your own families, or hide a built-in one (it can be restored)."""
    store = _custom_store(directory)
    family_id = str(family_id)
    if family_id.startswith("custom-"):
        store["families"] = [item for item in store["families"] if str(item.get("id")) != family_id]
    elif family_id not in store["hidden"]:
        store["hidden"].append(family_id)
    _save_custom_store(store, directory)


def restore_builtin_families(directory=None) -> int:
    store = _custom_store(directory)
    count = len(store["hidden"])
    store["hidden"] = []
    _save_custom_store(store, directory)
    return count


def hidden_builtin_families(directory=None) -> list[str]:
    return list(_custom_store(directory)["hidden"])


def load_role_families(directory=None) -> tuple[dict, ...]:
    """Built-in families (data/role_families.json) you did not remove, then the families you created."""
    path = PROJECT_ROOT / "data" / "role_families.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        payload = {}
    store = _custom_store(directory)
    hidden = set(store["hidden"])
    builtin = [item for item in (payload.get("families", []) if isinstance(payload, dict) else [])
               if isinstance(item, dict) and str(item.get("id") or "") not in hidden]
    families = [*builtin, *({**item, "custom": True} for item in store["families"])]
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

