"""Search phrases for Discover jobs: built-in phrases, your own, and the titles of the job families you chose."""

from __future__ import annotations

import json
from pathlib import Path

from application_autopilot.location_search import selected_places as resolve_selected_places
from application_autopilot.search_preferences import family_languages, family_terms, unique_phrases
from application_autopilot.web_common import _load_local_settings


SEARCH_CONFIG = json.loads(
    (Path(__file__).parent / "job_search_config.json").read_text(encoding="utf-8")
)


def _search_keywords() -> list[str]:
    settings = _load_local_settings()
    disabled = {item.casefold() for item in settings.get("disabled_keywords", [])}
    configured = [*SEARCH_CONFIG.get("keywords", []), *SEARCH_CONFIG.get("skill_keywords", [])]
    ordered = [item for item in configured if str(item).strip().casefold() not in disabled]
    ordered.extend(settings.get("custom_keywords", []))
    ordered.extend(_family_terms_for(settings.get("selected_role_families", []), settings))
    return unique_phrases(ordered)  # case-blind: each phrase gets one checkbox, keyed on its casefold


def _search_country_codes(settings: dict) -> list[str]:
    """Countries chosen on Discover jobs; before that setting existed, the countries of the saved places."""
    saved = settings.get("search_countries")
    if isinstance(saved, list):
        return [str(code).upper() for code in saved if str(code).strip()]
    places = settings.get("selected_search_places")
    places = resolve_selected_places([str(item) for item in places]) if isinstance(places, list) else []
    return sorted({str(place.get("country_code") or "").upper() for place in places if place.get("country_code")})


def _family_terms_for(family_ids: list[str], settings: dict | None = None) -> list[str]:
    """Titles of these job families in English and the languages of the countries searched."""
    settings = _load_local_settings() if settings is None else settings
    return family_terms(family_ids, family_languages(_search_country_codes(settings)))


def _built_in_search_keywords() -> list[str]:
    return unique_phrases([*SEARCH_CONFIG.get("keywords", []), *SEARCH_CONFIG.get("skill_keywords", [])])
