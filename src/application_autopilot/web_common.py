"""Helpers shared by the dashboard pages: navigation, project paths, local settings, page headers, widget keys, dates."""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
import tempfile
from datetime import date, datetime
from pathlib import Path

import streamlit as st

from application_autopilot.ai_provider import selected_ai_provider
from application_autopilot.db import database_path
from application_autopilot.filesystem_security import restrict_file_descriptor


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _timestamp_date(value: object) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


def _application_is_rejected(application: dict) -> bool:
    status = _rxresume_status_key(application)
    reason = str(application.get("closedReason") or "").strip().casefold().replace("_", "-")
    return status == "rejected" or (status == "closed" and reason == "not-selected")


def _settings_path() -> Path:
    return database_path().parent / "dashboard_settings.json"


def _load_local_settings() -> dict:
    try:
        value = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    value["custom_keywords"] = [str(item).strip() for item in value.get("custom_keywords", []) if str(item).strip()] if isinstance(value.get("custom_keywords", []), list) else []
    value["disabled_keywords"] = [str(item).strip() for item in value.get("disabled_keywords", []) if str(item).strip()] if isinstance(value.get("disabled_keywords", []), list) else []
    value["company_boards"] = [item for item in value.get("company_boards", []) if isinstance(item, dict)] if isinstance(value.get("company_boards", []), list) else []
    value["feed_sources"] = [item for item in value.get("feed_sources", []) if isinstance(item, dict)] if isinstance(value.get("feed_sources", []), list) else []
    value["selected_role_families"] = [str(item) for item in value.get("selected_role_families", []) if str(item).strip()] if isinstance(value.get("selected_role_families", []), list) else []
    for key in ("selected_search_phrases", "selected_search_skills", "selected_search_sources", "selected_search_places"):
        if key in value and not isinstance(value[key], list):
            value[key] = []
        if isinstance(value.get(key), list):
            value[key] = [str(item).strip() for item in value[key] if str(item).strip()]
    if not isinstance(value.get("place_radii_km", {}), dict):
        value["place_radii_km"] = {}
    return value


def _save_local_settings(settings: dict) -> None:
    path = _settings_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    descriptor, temporary_name = tempfile.mkstemp(prefix=".dashboard-settings-", dir=path.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def _page_hero(kicker: str, title: str, description: str) -> None:
    st.markdown(
        '<div class="autopilot-hero"><div class="autopilot-kicker">'
        f'{html_lib.escape(kicker)}</div><h1>{html_lib.escape(title)}</h1>'
        f'<p>{html_lib.escape(description)}</p></div>',
        unsafe_allow_html=True,
    )


def _rxresume_status_key(application: dict) -> str:
    return str(application.get("status") or "unknown").strip().casefold().replace(" ", "_")


def _candidate_profile_path() -> Path:
    return database_path().parent / "candidate_profile.json"


STATUS_LABELS = {
    "discovered": "New",
    "reviewing": "Reviewing",
    "shortlisted": "Shortlisted",
    "preparing": "Preparing",
    "ready_for_review": "Ready for review",
    "submitted_verified": "Submitted (verified)",
    "submission_unknown": "Applied · check confirmation",
    "rxresume_saved": "Saved in RxResume",
    "screening": "Screening",
    "interview": "Interview",
    "offer": "Offer",
    "rejected": "Rejected",
    "not_interested": "Not interested",
    "closed": "Closed",
}


def _preferred_ai_provider() -> str:
    return selected_ai_provider()


def _skill_learning_path() -> Path:
    return database_path().parent / "skill_learning.json"


def _load_skill_learning() -> dict:
    try:
        value = json.loads(_skill_learning_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    skills = value.get("skills") if isinstance(value.get("skills"), dict) else {}
    sessions = value.get("sessions") if isinstance(value.get("sessions"), list) else []
    custom_skills = value.get("custom_skills") if isinstance(value.get("custom_skills"), list) else []
    return {
        "schema_version": 1,
        "skills": {str(name): record for name, record in skills.items() if isinstance(record, dict)},
        "sessions": [record for record in sessions if isinstance(record, dict)],
        "custom_skills": [record for record in custom_skills if isinstance(record, dict)],
    }


def _stable_widget_key(prefix: str, identity: str) -> str:
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:14]
    return f"{prefix}_{digest}"


NAV_SECTIONS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("Home", (("Command center", "🏠"),)),
    ("Find", (("Discover jobs", "🔎"), ("Rank & shortlist", "🎯"), ("Job overview", "🗂️"))),
    ("Apply", (("Application desk", "📝"), ("Apply now", "🚀"), ("Answer library", "💬"), ("Follow-ups", "⏰"), ("Interview prep", "🎤"))),
    ("Grow", (("Applications & insights", "📈"), ("Reports & salary", "📊"), ("Skill intelligence", "🧠"))),
    ("Setup", (("Positioning", "🧭"), ("Candidate profile", "👤"), ("Sources & settings", "⚙️"), ("Connections", "🔌"), ("System & sync", "🛠️"))),
)


PAGE_NAMES = tuple(name for _, pages in NAV_SECTIONS for name, _ in pages)


PAGE_ALIASES = {"Overview": "Command center", "Infrastructure": "System & sync", "Saved for later": "Discover jobs",
                "Rank & triage": "Rank & shortlist", "Match & shortlist": "Rank & shortlist", "Pipeline": "Application desk",
                "How it works": "Command center"}


def _page_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


def _navigate(page: str) -> None:
    if page == "Saved for later":  # lives inside Discover jobs: open that section
        st.session_state["open_saved_for_later"] = True
    if page == "How it works":  # lives inside Command center: open the guide
        st.session_state["open_how_it_works"] = True
    page = PAGE_ALIASES.get(page, page)
    if page not in PAGE_NAMES:
        page = "Command center"
    st.session_state["autopilot_page"] = page
    try:
        st.query_params["page"] = _page_slug(page)
    except Exception:  # query params are a convenience only
        pass


def _save_setting_changes(**changes) -> None:
    """Save only these keys, on top of the latest file.

    Widgets call this from on_change, i.e. only when the user changes them in this tab. Saving whenever a
    widget differs from the file let an old tab, reconnecting with its old values, undo choices made in
    another tab.
    """
    settings = _load_local_settings()
    settings.update(changes)
    _save_local_settings(settings)
