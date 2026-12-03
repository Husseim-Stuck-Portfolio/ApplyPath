from __future__ import annotations

import json
import math
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import tempfile
from pathlib import Path

from application_autopilot.db import database_path


_LANGUAGE_NAMES_DE = {
    "english": "Englisch",
    "spanish": "Spanisch",
    "czech": "Tschechisch",
    "german": "Deutsch",
    "french": "Französisch",
    "italian": "Italienisch",
    "portuguese": "Portugiesisch",
    "arabic": "Arabisch",
    "dutch": "Niederländisch",
    "polish": "Polnisch",
    "russian": "Russisch",
    "turkish": "Türkisch",
}
_LANGUAGE_NAMES_EN = {value.casefold(): key.title() for key, value in _LANGUAGE_NAMES_DE.items()}


def _text(value: object, limit: int) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()[:limit]


def _checked(value: object) -> bool:
    return str(value).strip().casefold() in {"true", "yes", "1"}


def candidate_profile_edits_path(data_dir: str | Path | None = None) -> Path:
    directory = Path(data_dir).expanduser() if data_dir else database_path().parent
    return directory / "candidate_profile_edits.json"


def _language_rows_from_profiles(candidate_profile: dict, german_profile: dict) -> list[dict]:
    english_languages = candidate_profile.get("languages") if isinstance(candidate_profile.get("languages"), dict) else {}
    german_languages = german_profile.get("languages") if isinstance(german_profile.get("languages"), list) else []
    german_by_english: dict[str, dict] = {}
    for item in german_languages:
        if not isinstance(item, dict):
            continue
        label = str(item.get("language") or "").strip()
        english_key = _LANGUAGE_NAMES_EN.get(label.casefold(), label).casefold()
        german_by_english[english_key] = item

    rows = []
    for language, item in english_languages.items():
        if not isinstance(item, dict):
            continue
        german_item = german_by_english.get(str(language).casefold(), {})
        rows.append({
            "language_en": str(language).strip(),
            "level_en": str(item.get("level") or "").strip(),
            "language_de": str(german_item.get("language") or _LANGUAGE_NAMES_DE.get(str(language).casefold(), "")).strip(),
            "level_de": str(german_item.get("level") or item.get("level") or "").strip(),
            "confirmed": item.get("verification_state") == "user_confirmed",
        })
    return rows


def _experience_rows_from_profiles(candidate_profile: dict, german_profile: dict) -> list[dict]:
    english_roles = candidate_profile.get("experience") if isinstance(candidate_profile.get("experience"), list) else []
    german_roles = german_profile.get("experience") if isinstance(german_profile.get("experience"), list) else []
    german_by_source = {
        str(item.get("title_original") or "").strip().casefold(): item
        for item in german_roles
        if isinstance(item, dict)
    }
    rows = []
    for index, item in enumerate(english_roles):
        if not isinstance(item, dict):
            continue
        source_title = str(item.get("source_title") or item.get("title") or "").strip()
        german_item = german_by_source.get(source_title.casefold(), german_roles[index] if index < len(german_roles) and isinstance(german_roles[index], dict) else {})
        rows.append({
            "source_title": source_title,
            "title_en": str(item.get("title") or source_title).strip(),
            "title_de": str(german_item.get("title_de") or source_title).strip(),
            "confirmed": item.get("verification_state") == "user_confirmed",
        })
    return rows


def load_candidate_profile_edits(
    candidate_profile: dict | None = None,
    german_profile: dict | None = None,
    data_dir: str | Path | None = None,
) -> dict:
    """Load private profile overrides, defaulting to the selected local CV profiles."""
    candidate_profile = candidate_profile if isinstance(candidate_profile, dict) else {}
    german_profile = german_profile if isinstance(german_profile, dict) else {}
    try:
        value = json.loads(candidate_profile_edits_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    languages = value.get("languages") if isinstance(value.get("languages"), list) else None
    experience = value.get("experience") if isinstance(value.get("experience"), list) else None
    return {
        "schema_version": 1,
        "profile_summary_en": str(value.get("profile_summary_en") or "")[:4000],
        "profile_summary_de": str(value.get("profile_summary_de") or "")[:4000],
        "languages": [dict(item) for item in languages if isinstance(item, dict)] if languages is not None else _language_rows_from_profiles(candidate_profile, german_profile),
        "experience": [dict(item) for item in experience if isinstance(item, dict)] if experience is not None else _experience_rows_from_profiles(candidate_profile, german_profile),
    }


def apply_candidate_profile_edits(candidate_profile: dict, german_profile: dict, edits: dict) -> tuple[dict, dict]:
    """Apply only user-entered wording and language overrides to working copies."""
    english = json.loads(json.dumps(candidate_profile))
    german = json.loads(json.dumps(german_profile))
    languages = edits.get("languages") if isinstance(edits.get("languages"), list) else []
    english_language_map = english.get("languages") if isinstance(english.get("languages"), dict) else {}
    updated_languages: dict[str, dict] = {}
    german_language_rows = []
    for row in languages:
        if not isinstance(row, dict):
            continue
        language_en = str(row.get("language_en") or "").strip()[:100]
        if not language_en:
            continue
        existing = english_language_map.get(language_en)
        item = dict(existing) if isinstance(existing, dict) else {}
        item.update({
            "level": str(row.get("level_en") or "").strip()[:200],
            "verification_state": "user_confirmed" if bool(row.get("confirmed")) else "needs_review",
            "profile_wording_en": str(row.get("level_en") or "").strip()[:200],
        })
        updated_languages[language_en] = item
        language_de = str(row.get("language_de") or "").strip()[:100]
        if language_de:
            german_language_rows.append({
                "language": language_de,
                "level": str(row.get("level_de") or "").strip()[:200],
                "source_note_de": "Vom Nutzer im lokalen Kandidatenprofil bearbeitet.",
            })
    english["languages"] = updated_languages
    german["languages"] = german_language_rows

    experience_edits = edits.get("experience") if isinstance(edits.get("experience"), list) else []
    edited_by_source = {
        str(item.get("source_title") or "").strip().casefold(): item
        for item in experience_edits
        if isinstance(item, dict) and str(item.get("source_title") or "").strip()
    }
    for role in english.get("experience", []) if isinstance(english.get("experience"), list) else []:
        if not isinstance(role, dict):
            continue
        source_title = str(role.get("source_title") or role.get("title") or "").strip()
        override = edited_by_source.get(source_title.casefold())
        if override:
            role["title"] = str(override.get("title_en") or source_title).strip()[:200]
            role["verification_state"] = "user_confirmed" if bool(override.get("confirmed")) else "needs_review"
    german_source_roles = german.get("experience") if isinstance(german.get("experience"), list) else []
    for index, role in enumerate(german_source_roles):
        if not isinstance(role, dict):
            continue
        source_title = str(role.get("title_original") or "").strip()
        override = edited_by_source.get(source_title.casefold())
        if override is None and index < len(experience_edits) and isinstance(experience_edits[index], dict):
            override = experience_edits[index]
        if override:
            role["title_de"] = str(override.get("title_de") or source_title).strip()[:200]
    if edits.get("profile_summary_en"):
        english["profile_summary_en"] = str(edits["profile_summary_en"]).strip()[:4000]
    if edits.get("profile_summary_de"):
        german["profile_summary_de"] = str(edits["profile_summary_de"]).strip()[:4000]
    return english, german


def save_candidate_profile_edits(value: dict, data_dir: str | Path | None = None) -> Path:
    languages = value.get("languages") if isinstance(value.get("languages"), list) else []
    cleaned_languages = []
    seen_languages: set[str] = set()
    for item in languages:
        if not isinstance(item, dict):
            continue
        language_en = _text(item.get("language_en"), 100)
        level_en = _text(item.get("level_en"), 200)
        language_de = _text(item.get("language_de"), 100)
        level_de = _text(item.get("level_de"), 200)
        confirmed = _checked(item.get("confirmed"))
        if not any((language_en, level_en, language_de, level_de)):
            continue
        if not language_en:
            raise ValueError("Every language row needs an English language name. Remove a blank row or add its name.")
        if not language_de:
            raise ValueError(f"Add a German name for ‘{language_en}’ so both profile versions stay aligned.")
        normalized = language_en.casefold()
        if normalized in seen_languages:
            raise ValueError(f"The language ‘{language_en}’ appears more than once. Keep one row per language.")
        seen_languages.add(normalized)
        cleaned_languages.append({
            "language_en": language_en,
            "level_en": level_en,
            "language_de": language_de,
            "level_de": level_de,
            "confirmed": confirmed,
        })

    experiences = value.get("experience") if isinstance(value.get("experience"), list) else []
    cleaned_experience = []
    for item in experiences:
        if not isinstance(item, dict):
            continue
        source_title = _text(item.get("source_title"), 200)
        if not source_title:
            continue
        title_en = _text(item.get("title_en"), 200)
        title_de = _text(item.get("title_de"), 200)
        if not title_en or not title_de:
            raise ValueError(f"Add both English and German wording for ‘{source_title}’.")
        cleaned_experience.append({"source_title": source_title, "title_en": title_en, "title_de": title_de, "confirmed": _checked(item.get("confirmed"))})

    target = candidate_profile_edits_path(data_dir)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        target.parent.chmod(0o700)
    except OSError:
        pass
    payload = {
        "schema_version": 1,
        "profile_summary_en": _text(value.get("profile_summary_en"), 4000),
        "profile_summary_de": _text(value.get("profile_summary_de"), 4000),
        "languages": cleaned_languages,
        "experience": cleaned_experience,
    }
    descriptor, temp_name = tempfile.mkstemp(prefix=".candidate-profile-edits-", dir=target.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        target.chmod(0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return target
