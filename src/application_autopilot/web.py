from __future__ import annotations

import base64
import csv
import json
import hashlib
import html as html_lib
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import platform
import re
import shutil
import signal
import tempfile
import threading
import time
from io import StringIO
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import streamlit as st

from application_autopilot import job_portals, saved_for_later
from application_autopilot.cli import _platform_search_url
from application_autopilot.application_profile import PROFILE_FIELDS, load_application_profile, profile_path, save_application_profile
from application_autopilot.application_insights import attach_posting_url, get_rxresume_application_snapshot, import_label, import_linked_applications, imported_application_ids, imported_posting_urls, recent_rxresume_imports
from application_autopilot.application_answers import APPLICATION_ANSWER_CATEGORIES, CHOICE_TYPES, LEAVE_BLANK, answer_catalog_path, is_leave_blank, load_answer_catalog, matching_answer, normalize_answer_language, normalize_question, parse_question_phrasings, save_answer, save_answer_catalog, save_pending_question, save_translation_draft, save_translation_drafts, seed_default_questions, synchronize_translation_companions
from application_autopilot.application_preparation import build_application_brief, latest_unanswered_questions_file, load_unanswered_questions, save_prepared_pdf
from application_autopilot.ai_job_extraction import JobExtractionError, extract_public_job_posting_with_ai
from application_autopilot.ai_provider import claude_subscription_status, is_local_ai_endpoint, load_ai_settings, provider_label, provider_status, save_ai_settings, selected_ai_provider
from application_autopilot.agent_access import claude_code_path, open_claude_brief_terminal, open_claude_login_terminal
from application_autopilot.connections import CredentialStoreError, forget_provider_api_key, provider_key_source, provider_api_key, save_provider_api_key, secure_store_status
from application_autopilot.candidate_skills import load_skill_overrides, save_skill_overrides
from application_autopilot.candidate_profile_edits import apply_candidate_profile_edits, load_candidate_profile_edits, save_candidate_profile_edits
from application_autopilot.profile_import import import_resume_json
from application_autopilot.browser_apply import browser_support_status
from application_autopilot.config import load_local_environment
from application_autopilot.db import (
    allow_early_reapply,
    early_reapply_ids,
    STATUSES,
    connect,
    canonicalize_url,
    database_path,
    delete_jobs,
    get_job,
    list_activity,
    list_application_history,
    list_job_deduplications,
    list_integration_syncs,
    list_jobs,
    log_activity,
    mark_job_duplicate,
    record_application,
    restore_job_duplicate,
    update_status,
    upsert_job,
    set_integration_sync,
)
from application_autopilot.matching import load_candidate_evidence, match_job
from application_autopilot.fit_ranking import load_ranking_preferences, save_ranking_preferences
from application_autopilot.location_search import chip_label, country_places, display_place, get_place, matches_selected_places, place_aliases, place_label, place_options_for_countries, selected_places as resolve_selected_places
from application_autopilot.search_preferences import default_excluded_job_types, excluded_title_hits, family_terms, load_role_families
from application_autopilot.skill_intelligence import SKILL_ALIASES, SKILL_GROUPS, analyze_skill_demand
from application_autopilot.language_detection import detect_job_language
from application_autopilot.translation import TranslationError, translate_application_answer, translate_application_answers_batch
from application_autopilot.deduplication import add_months, role_group_key, same_role
from application_autopilot.sources import (
    HIRINGCAFE_SEARCH_SCOPES,
    SourceError,
    arbeitnow_job_record,
    arbeitnow_search_jobs,
    englishjobs_search_jobs,
    BOARD_PROVIDERS,
    greenhouse_jobs,
    portal_results_jobs,
    hiringcafe_job_details,
    hiringcafe_job_record,
    hiringcafe_search_jobs,
    lever_jobs,
    public_job_feed,
    read_public_job_posting_page,
    scrape_job_posting_url,
)
from application_autopilot import ui_theme as ui
from application_autopilot import launcher
from application_autopilot import self_update
from application_autopilot import update as app_update
from application_autopilot import web_pages
from application_autopilot.rxresume_applications import (
    RxResumeApplicationError,
    RxResumeApplicationsClient,
    sync_saved_jobs_to_rxresume,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEARCH_CONFIG = json.loads(
    (Path(__file__).parent / "job_search_config.json").read_text(encoding="utf-8")
)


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
LEARNING_STAGES = ("Not started", "Learning", "Practicing", "Ready to demonstrate")


def _load_jobs() -> list[dict]:
    connection = connect()
    try:
        jobs = [dict(row) for row in list_jobs(connection, limit=500)]
        sync_rows = list_integration_syncs(connection)
        application_rows = [dict(row) for row in list_application_history(connection)]
        early_reapply = early_reapply_ids(connection)
        duplicate_rows = [dict(row) for row in list_job_deduplications(connection)]
        integrations: dict[int, dict[str, dict]] = {}
        duplicate_map = {int(row["duplicate_job_id"]): row for row in duplicate_rows}
        for row in sync_rows:
            integrations.setdefault(int(row["job_id"]), {})[row["integration"]] = {
                "state": row["state"],
                "external_id": row["external_id"],
                "updated_at": row["updated_at"],
                "detail": row["detail"],
            }
        for job in jobs:
            job["integrations"] = integrations.get(int(job["id"]), {})
            duplicate = duplicate_map.get(int(job["id"]))
            job["duplicate_of_job_id"] = int(duplicate["kept_job_id"]) if duplicate else None
            job["duplicate_target_title"] = str(duplicate["kept_title"]) if duplicate else ""
            job["application_history"] = [application for application in application_rows if same_role(job, application)]
            latest = max(job["application_history"], key=lambda item: (str(item.get("applied_on") or ""), int(item.get("id") or 0)), default=None)
            if latest:
                applied_on = date.fromisoformat(str(latest["applied_on"])[:10])
                reapply_after = add_months(applied_on, 6)
                job["latest_applied_on"] = applied_on.isoformat()
                job["reapply_after"] = reapply_after.isoformat()
                job["reapplication_open"] = date.today() >= reapply_after or int(job["id"]) in early_reapply
                job["early_reapply_confirmed"] = date.today() < reapply_after and int(job["id"]) in early_reapply
            else:
                job["latest_applied_on"] = ""
                job["reapply_after"] = ""
                job["reapplication_open"] = False

        _annotate_potential_duplicates(jobs)
        return jobs
    finally:
        connection.close()


def _listing_day(job: dict) -> date | None:
    for field in ("published_at", "first_seen_at"):
        value = str(job.get(field) or "")
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            continue
    return None


def _duplicate_keep_rank(job: dict) -> tuple:
    status_rank = {
        "submitted_verified": 7,
        "submission_unknown": 6,
        "preparing": 5,
        "ready_for_review": 5,
        "shortlisted": 4,
        "reviewing": 3,
        "discovered": 2,
        "closed": 1,
    }
    return (
        status_rank.get(str(job.get("status") or ""), 0),
        len(str(job.get("description_text") or "")),
        str(job.get("published_at") or ""),
        str(job.get("first_seen_at") or ""),
        -int(job.get("id") or 0),
    )


def _annotate_potential_duplicates(jobs: list[dict]) -> None:
    groups: dict[tuple[str, str], list[dict]] = {}
    for job in jobs:
        job["potential_duplicate_of"] = None
        if not job.get("duplicate_of_job_id"):
            groups.setdefault(role_group_key(job), []).append(job)

    for group in groups.values():
        if len(group) < 2:
            continue
        for job in group:
            matches = [other for other in group if int(other["id"]) != int(job["id"]) and same_role(job, other)]
            if not matches:
                continue
            latest_application = max(
                job.get("application_history", []),
                key=lambda item: (str(item.get("applied_on") or ""), int(item.get("id") or 0)),
                default=None,
            )
            if latest_application:
                reapply_after = add_months(date.fromisoformat(str(latest_application["applied_on"])[:10]), 6)
                current_day = _listing_day(job)
                keep_matches = []
                for other in matches:
                    other_day = _listing_day(other)
                    same_posting_window = (
                        current_day is not None and other_day is not None
                        and abs((current_day - other_day).days) <= 45
                    )
                    same_reapplication_cycle = (
                        current_day is not None and other_day is not None
                        and ((current_day < reapply_after and other_day < reapply_after)
                             or (current_day >= reapply_after and other_day >= reapply_after))
                    )
                    if same_posting_window and same_reapplication_cycle:
                        keep_matches.append(other)
                matches = keep_matches
            if matches:
                keeper = max([job, *matches], key=_duplicate_keep_rank)
                if int(keeper["id"]) != int(job["id"]):
                    job["potential_duplicate_of"] = {
                        "job_id": int(keeper["id"]),
                        "title": str(keeper.get("title") or "Untitled role"),
                        "company": str(keeper.get("company") or "Company not listed"),
                    }


def _load_activity(limit: int = 20) -> list[dict]:
    connection = connect()
    try:
        return [dict(row) for row in list_activity(connection, limit=limit)]
    finally:
        connection.close()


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


def _application_has_been_submitted(application: dict) -> bool:
    status = str(application.get("status") or "").strip().casefold().replace(" ", "_")
    if application.get("appliedAt"):
        return True
    return status not in {"", "saved", "draft", "new", "wishlist", "interested", "closed"}


def _application_may_be_a_prior_attempt(application: dict) -> bool:
    status = str(application.get("status") or "").strip().casefold().replace(" ", "_")
    return status not in {"", "saved", "draft", "new", "wishlist", "interested"}


def _application_is_active(application: dict) -> bool:
    return _rxresume_status_key(application) in {"screening", "interview", "interviewing", "offer", "offered"}


def _application_is_rejected(application: dict) -> bool:
    status = _rxresume_status_key(application)
    reason = str(application.get("closedReason") or "").strip().casefold().replace("_", "-")
    return status == "rejected" or (status == "closed" and reason == "not-selected")


def _application_url_key(value: object) -> str:
    try:
        normalized = canonicalize_url(str(value or ""))
        parsed = urlsplit(normalized)
        tracking_names = {"fbclid", "gclid", "gbraid", "wbraid", "msclkid", "mc_cid", "mc_eid", "gh_src", "source", "ref", "referrer"}
        query = [
            (name, item)
            for name, item in parse_qsl(parsed.query, keep_blank_values=True)
            if not name.casefold().startswith("utm_") and name.casefold() not in tracking_names
        ]
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(sorted(query)), ""))
    except ValueError:
        return ""


def _same_role_in_rxresume(job: dict, application: dict) -> bool:
    return same_role(job, {**application, "title": application.get("role") or application.get("title") or ""})


def _reapply_key(job: dict) -> str:
    return _application_url_key(job.get("url")) or f"{job.get('company')}|{job.get('title')}|{job.get('location')}".casefold()


def _reapply_confirmed_keys() -> set[str]:
    keys = st.session_state.get("discovery_reapply_confirmed")
    return keys if isinstance(keys, set) else set()


def _confirm_discovery_reapply(job: dict) -> None:
    st.session_state["discovery_reapply_confirmed"] = _reapply_confirmed_keys() | {_reapply_key(job)}


def _annotate_discovery_applications(results: list[dict], applications: list[dict], local_jobs: list[dict]) -> None:
    """Mark discovered cards already tracked or applied to, preserving six-month reapplications."""
    submitted_apps = [application for application in applications if _application_may_be_a_prior_attempt(application)]
    tracked_apps = [application for application in applications if not _application_may_be_a_prior_attempt(application)]
    for job in results:
        job_url = _application_url_key(job.get("url"))
        local_exact = [saved for saved in local_jobs if job_url and _application_url_key(saved.get("canonical_url") or saved.get("url")) == job_url]
        rejected_local = [saved for saved in local_exact if saved.get("status") == "rejected"]
        rejected_remote = [
            application for application in applications
            if _application_is_rejected(application)
            and job_url
            and _application_url_key(application.get("sourceUrl")) == job_url
        ]
        if rejected_local or rejected_remote:
            prior = rejected_local[0] if rejected_local else rejected_remote[0]
            job["application_match"] = {
                "kind": "rejected",
                "source": "Local pipeline" if rejected_local else "Reactive Resume",
                "job_id": prior.get("id"),
                "status": "rejected",
                "blocked": True,
                "hide_by_default": True,
                "date_unknown": False,
            }
            continue
        exact_submitted = [application for application in submitted_apps if job_url and _application_url_key(application.get("sourceUrl")) == job_url]
        role_submitted = [application for application in submitted_apps if _same_role_in_rxresume(job, application)]
        history_matches: list[dict] = []
        for saved in local_jobs:
            if not (saved.get("application_history") or saved.get("status") in {"submitted_verified", "submission_unknown"}):
                continue
            if same_role(job, saved):
                history = saved.get("application_history") or []
                latest = max(history, key=lambda item: str(item.get("applied_on") or ""), default={})
                history_matches.append({
                    "company": saved.get("company", ""),
                    "role": saved.get("title", ""),
                    "location": saved.get("location", ""),
                    "status": saved.get("status", ""),
                    "appliedAt": latest.get("applied_on", ""),
                    "sourceUrl": saved.get("canonical_url") or saved.get("url", ""),
                    "_local_unknown": saved.get("status") == "submission_unknown",
                })

        matches_by_id = {
            str(application.get("id") or f"{application.get('sourceUrl')}|{application.get('appliedAt')}"): application
            for application in [*exact_submitted, *role_submitted]
        }
        matches = list(matches_by_id.values())
        source = "Reactive Resume" if matches else "Local history"
        if not matches and history_matches:
            matches = history_matches
        if matches:
            dates = [_timestamp_date(item.get("appliedAt")) for item in matches]
            unknown = any(item.get("_local_unknown") for item in matches) or any(value is None for value in dates)
            applied_on = max((value for value in dates if value is not None), default=None)
            reapply_after = add_months(applied_on, 6) if applied_on else None
            active = any(_application_is_active(item) for item in matches)
            within_window = bool(reapply_after and date.today() < reapply_after)
            # you confirmed on the card that you really want to apply again within six months
            reapply_confirmed = within_window and not unknown and not active and _reapply_key(job) in _reapply_confirmed_keys()
            blocked = unknown or active or (within_window and not reapply_confirmed)
            job["application_match"] = {
                "kind": "applied",
                "source": source,
                "application_date": applied_on.isoformat() if applied_on else "",
                "reapply_after": reapply_after.isoformat() if reapply_after else "",
                "blocked": blocked,
                "within_window": within_window,
                "reapply_confirmed": reapply_confirmed,
                "hide_by_default": blocked,
                "date_unknown": unknown,
                "active": active,
                "status": str(matches[0].get("status") or "applied"),
            }
            continue

        exact_tracked = [application for application in tracked_apps if job_url and _application_url_key(application.get("sourceUrl")) == job_url]
        if local_exact or exact_tracked:
            saved = local_exact[0] if local_exact else {}
            job["application_match"] = {
                "kind": "tracked",
                "source": "Local pipeline" if local_exact else "Reactive Resume",
                "job_id": saved.get("id"),
                "status": str(saved.get("status") or (exact_tracked[0].get("status") if exact_tracked else "saved")),
                "blocked": True,
                "hide_by_default": True,
                "date_unknown": False,
            }
            continue

        possible_local = [saved for saved in local_jobs if same_role(job, saved)]
        possible_tracked = [application for application in tracked_apps if _same_role_in_rxresume(job, application)]
        if possible_local or possible_tracked:
            saved = possible_local[0] if possible_local else {}
            tracked = possible_tracked[0] if possible_tracked else {}
            job["application_match"] = {
                "kind": "possible_duplicate",
                "source": "Local pipeline" if possible_local else "Reactive Resume",
                "job_id": saved.get("id"),
                "status": str(saved.get("status") or tracked.get("status") or "saved"),
                "blocked": False,
                "hide_by_default": True,
                "date_unknown": False,
            }
            continue

        job.pop("application_match", None)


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


def _save_setting_changes(**changes) -> None:
    """Save only these keys, on top of the latest file.

    Widgets call this from on_change, i.e. only when the user changes them in this tab. Saving whenever a
    widget differs from the file let an old tab, reconnecting with its old values, undo choices made in
    another tab.
    """
    settings = _load_local_settings()
    settings.update(changes)
    _save_local_settings(settings)


def _preferred_ai_provider() -> str:
    return selected_ai_provider()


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


def _save_skill_learning(value: dict) -> None:
    path = _skill_learning_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


@st.cache_data(show_spinner=False, max_entries=8)
def _cached_skill_demand(jobs: list[dict], candidate_skills: list[str], custom_skills: list[dict]) -> dict:
    return analyze_skill_demand(jobs, candidate_skills, custom_skills)


def _search_keywords() -> list[str]:
    settings = _load_local_settings()
    disabled = {item.casefold() for item in settings.get("disabled_keywords", [])}
    configured = [*SEARCH_CONFIG.get("keywords", []), *SEARCH_CONFIG.get("skill_keywords", [])]
    ordered = [item for item in configured if str(item).strip().casefold() not in disabled]
    ordered.extend(settings.get("custom_keywords", []))
    ordered.extend(family_terms(settings.get("selected_role_families", [])))
    return list(dict.fromkeys(str(item).strip() for item in ordered if str(item).strip()))


def _built_in_search_keywords() -> list[str]:
    ordered = [*SEARCH_CONFIG.get("keywords", []), *SEARCH_CONFIG.get("skill_keywords", [])]
    return list(dict.fromkeys(str(item).strip() for item in ordered if str(item).strip()))


def _log_event(action: str, **fields) -> None:
    connection = connect()
    try:
        with connection:
            log_activity(connection, action, **fields)
    finally:
        connection.close()


def _apply_theme() -> None:
    ui.apply_theme()


def _page_hero(kicker: str, title: str, description: str) -> None:
    st.markdown(
        '<div class="autopilot-hero"><div class="autopilot-kicker">'
        f'{html_lib.escape(kicker)}</div><h1>{html_lib.escape(title)}</h1>'
        f'<p>{html_lib.escape(description)}</p></div>',
        unsafe_allow_html=True,
    )


def _save_manual_job(company: str, title: str, url: str, location: str, description_text: str = "") -> int:
    connection = connect()
    try:
        with connection:
            job_id, _ = upsert_job(connection, {
                "source": "manual",
                "source_key": url.strip(),
                "company": company.strip(),
                "title": title.strip(),
                "location": location.strip(),
                "url": url.strip(),
                "description_text": description_text.strip(),
                "source_payload": {"added_from": "local_dashboard"},
            })
            log_activity(connection, "Job imported", source="Manual", outcome="completed", result_count=1)
        return job_id
    finally:
        connection.close()


def _save_hiringcafe_job(job_id: str, query: str, region: str) -> int:
    job = hiringcafe_job_details(job_id)
    record = hiringcafe_job_record(job, search_query=f"{query} | {region}")
    connection = connect()
    try:
        with connection:
            saved_id, _ = upsert_job(connection, record)
            log_activity(connection, "Job imported", source="HiringCafe", query=query, region=region, outcome="completed", result_count=1)
        return saved_id
    finally:
        connection.close()


def _save_arbeitnow_selection(jobs: list[dict], query: str, region: str) -> list[int]:
    saved_ids: list[int] = []
    connection = connect()
    try:
        with connection:
            for job in jobs:
                record = arbeitnow_job_record(job, search_query=f"{query} | {region}")
                saved_id, _ = upsert_job(connection, record)
                update_status(connection, saved_id, "shortlisted")
                saved_ids.append(saved_id)
            log_activity(connection, "Jobs imported and shortlisted", source="Arbeitnow", query=query, region=region, outcome="completed", result_count=len(saved_ids))
        return saved_ids
    finally:
        connection.close()


def _save_board_selection(records: list[dict], query: str, region: str) -> list[int]:
    saved_ids: list[int] = []
    connection = connect()
    try:
        with connection:
            for record in records:
                saved_record = {
                    **record,
                    "source_payload": {
                        **(record.get("source_payload") if isinstance(record.get("source_payload"), dict) else {}),
                        "autopilot_search_terms": record.get("matched_search_terms", []),
                        "autopilot_region": region,
                    },
                }
                saved_id, _ = upsert_job(connection, saved_record)
                update_status(connection, saved_id, "shortlisted")
                saved_ids.append(saved_id)
            provider = records[0].get("source", "Company board") if records else "Company board"
            log_activity(connection, "Jobs imported and shortlisted", source=str(provider), query=query, region=region, outcome="completed", result_count=len(saved_ids))
        return saved_ids
    finally:
        connection.close()


def _save_search_records(records: list[dict], query: str, region: str, target_status: str) -> list[int]:
    """Normalize a user-selected Python scan batch into the local pipeline."""
    if target_status not in {"discovered", "shortlisted"}:
        raise ValueError("Search results can only enter the pipeline as new or shortlisted.")
    prepared: list[tuple[dict, list[dict]]] = []
    for candidate in records:
        source = str(candidate.get("source") or "")
        if source == "arbeitnow":
            record = arbeitnow_job_record(candidate, search_query=f"{query} | {region}")
        elif source == "hiringcafe":
            detail = hiringcafe_job_details(str(candidate.get("id") or ""))
            record = hiringcafe_job_record(detail, search_query=f"{query} | {region}")
        else:
            record = dict(candidate)
            record["source_payload"] = dict(record.get("source_payload") or {})
        payload = dict(record.get("source_payload") or {})
        payload["autopilot_search_terms"] = candidate.get("matched_search_terms", [])
        payload["autopilot_region"] = region
        record["source_payload"] = payload
        source_rows = candidate.get("autopilot_sources")
        record["_reapply_confirmed"] = bool((candidate.get("application_match") or {}).get("reapply_confirmed"))
        prepared.append((record, source_rows[1:] if isinstance(source_rows, list) else []))

    saved_ids: list[int] = []
    connection = connect()
    try:
        with connection:
            for record, extra_sources in prepared:
                saved_id, _ = upsert_job(connection, record)
                for extra_source in extra_sources:
                    if not isinstance(extra_source, dict) or not extra_source.get("source") or not extra_source.get("source_key"):
                        continue
                    duplicate_source = {
                        **record,
                        "source": str(extra_source["source"]),
                        "source_key": str(extra_source["source_key"]),
                        "source_payload": extra_source.get("source_payload") if isinstance(extra_source.get("source_payload"), dict) else {},
                    }
                    upsert_job(connection, duplicate_source)
                update_status(connection, saved_id, target_status)
                if record.get("_reapply_confirmed"):
                    allow_early_reapply(connection, saved_id)  # you confirmed applying again within six months
                saved_ids.append(saved_id)
            provider_names = sorted({str(item.get("source") or "unknown") for item in records})
            log_activity(
                connection,
                "Jobs imported from Python scan",
                source=", ".join(provider_names),
                query=query,
                region=region,
                outcome="completed",
                result_count=len(saved_ids),
                detail=f"Destination stage: {STATUS_LABELS.get(target_status, target_status)}",
            )
        return saved_ids
    finally:
        connection.close()


def _record_matches_search(
    record: dict,
    keyword: str,
    region: str,
    location_filter: str = "",
    *,
    selected_places: list[dict] | None = None,
    radius_by_id: dict[str, int] | None = None,
    remote_places: list[dict] | None = None,
) -> bool:
    title = str(record.get("title") or "")
    location = str(record.get("location") or "")
    description = str(record.get("description_text") or "")
    workplace = str(record.get("workplace_type") or "")
    posting_text = " ".join((title, location, description, workplace)).casefold()
    query_tokens = [token for token in keyword.casefold().split() if token]
    if query_tokens and not all(token in posting_text for token in query_tokens):
        return False
    location_text = location.casefold()
    remote_terms = ("remote", "home office", "home-office", "homeoffice", "fully remote", "fully-remote")
    remote_exclusions = ("not remote", "no remote", "not fully remote", "remote work is not", "remote work isn't")
    is_remote = any(token in posting_text for token in remote_terms) and not any(token in posting_text for token in remote_exclusions)
    location_filter = " ".join(str(location_filter or "").split()).casefold()
    if region in {"local", "country"}:
        if remote_places and is_remote and matches_selected_places(record, remote_places, include_description=True):
            return True  # "Also remote jobs in my countries"
        if selected_places:
            return matches_selected_places(record, selected_places, radius_by_id=radius_by_id, include_description=is_remote)
        return bool(location_filter) and (
            location_filter in location_text or (is_remote and location_filter in posting_text)
        )
    if region == "region_remote":
        if not is_remote:
            return False
        if selected_places:
            return matches_selected_places(record, selected_places, radius_by_id=radius_by_id, include_description=True)
        return not location_filter or location_filter in posting_text
    if region == "worldwide_remote":
        global_terms = ("worldwide", "world-wide", "global remote", "anywhere", "work from anywhere", "remote anywhere")
        anywhere_terms = ("work from anywhere", "remote anywhere", "remote from anywhere", "anywhere in the world")
        global_remote = any(term in posting_text for term in global_terms) and (is_remote or any(term in posting_text for term in anywhere_terms))
        return global_remote and (not selected_places or matches_selected_places(record, selected_places, radius_by_id=radius_by_id, include_description=True))
    return True


def _match_summary(job: dict, evidence: dict) -> dict:
    return match_job(job, evidence, _search_keywords())


def _render_match_details(job: dict, evidence: dict) -> None:
    result = _match_summary(job, evidence)
    if not result.get("available"):
        st.warning(result.get("reason", "Candidate evidence is unavailable."))
        return
    matches = result["matched_search_terms"]
    st.metric("Shared search phrases", len(matches))
    if matches:
        st.markdown("**Found in both the job posting and your selected CV:** " + ", ".join(matches))
    else:
        st.write("No configured search phrases were found in both the job posting and CV text.")
    if result["candidate_skills_mentioned"]:
        st.markdown("**CV skill phrases mentioned in this posting:** " + ", ".join(result["candidate_skills_mentioned"]))
    if result["education_entries_mentioned"]:
        st.markdown("**Education phrases mentioned in this posting:** " + ", ".join(result["education_entries_mentioned"]))
        st.caption(evidence.get("education_note", "Education phrase is taken from CV text."))
    if result["confirmed_titles_mentioned"]:
        st.markdown("**Confirmed experience titles mentioned:** " + ", ".join(result["confirmed_titles_mentioned"]))
    if result["confirmed_languages_mentioned"]:
        st.markdown("**Confirmed language details mentioned:** " + ", ".join(result["confirmed_languages_mentioned"]))
    if result.get("skill_requirements"):
        st.markdown("**Skills and tools named in the job description**")
        st.dataframe([{
            "Skill / tool": item["skill"],
            "Posting wording": item["posting_language"],
            "Evidence in selected CV": ", ".join(item["candidate_evidence"]) or "No matching phrase found",
            "Review": "Confirm role fit" if item["in_selected_cv"] else "Check whether experience is missing from CV text",
        } for item in result["skill_requirements"]], hide_index=True, width="stretch")
        st.caption("Required/preferred labels are inferred from nearby words in the posting. Review the original text; a missing CV phrase does not mean you lack the skill.")
    if result.get("language_requirements"):
        st.markdown("**Language requirements and confirmed levels**")
        st.dataframe([{
            "Language": item["language"],
            "Posting wording": item["posting_language"],
            "Level stated in posting": item["stated_level"],
            "Your confirmed level": ", ".join(item["candidate_evidence"]) or "No confirmed level recorded",
        } for item in result["language_requirements"]], hide_index=True, width="stretch")
    if result["posting_terms_not_found_in_cv"]:
        st.markdown("**Posting phrases not found in the CV text:** " + ", ".join(result["posting_terms_not_found_in_cv"]))
        st.caption("Review these manually; absence from the CV text does not prove you lack the skill.")
    if not result["description_available"]:
        st.warning("This posting has no saved description, so the comparison uses the title and location only.")
    st.caption(result["summary"])


def _render_match_overview(jobs: list[dict], evidence: dict) -> None:
    """Show phrase overlap for every returned listing without turning it into a score."""
    if not jobs:
        return
    rows = []
    for job in jobs:
        result = _match_summary(job, evidence)
        requirements = result.get("skill_requirements", [])
        language_requirements = result.get("language_requirements", [])
        rows.append({
            "Job": str(job.get("title") or "Untitled"),
            "Company": str(job.get("company") or job.get("company_name") or "Not listed"),
            "Location": str(job.get("location") or "Not listed"),
            "Search terms": ", ".join(job.get("matched_search_terms", [])),
            "Skills named in posting": ", ".join(item["skill"] for item in requirements),
            "Skills with CV phrases": ", ".join(item["skill"] for item in requirements if item["in_selected_cv"]),
            "Required signals": ", ".join(item["skill"] for item in requirements if item["posting_language"] == "Required language in posting"),
            "Languages mentioned": ", ".join(item["language"] for item in language_requirements),
            "Confirmed language evidence": ", ".join(evidence for item in language_requirements for evidence in item["candidate_evidence"]),
            "Search phrases in both": ", ".join(result.get("matched_search_terms", [])),
            "Posting phrases to review": ", ".join(result.get("posting_terms_not_found_in_cv", [])),
        })
    st.dataframe(rows, hide_index=True, width="stretch")
    st.caption("Phrase matches and curated skill aliases are review clues, not an eligibility decision or fit score.")


def _rxresume_status(application: dict) -> str:
    if _application_is_rejected(application):
        return "Rejected · Not selected"
    return str(application.get("status") or "Unknown").strip().replace("_", " ").title()


def _rxresume_status_key(application: dict) -> str:
    return str(application.get("status") or "unknown").strip().casefold().replace(" ", "_")


def _application_activity_summary(applications: list[dict]) -> dict:
    today = date.today()
    recent_cutoff = today - timedelta(days=29)
    submitted = [item for item in applications if _application_has_been_submitted(item)]
    recent = [item for item in submitted if (applied := _timestamp_date(item.get("appliedAt"))) and applied >= recent_cutoff]
    in_hiring_process = sum(
        _rxresume_status_key(item) in {"screening", "interview", "interviewing", "offer", "offered"}
        for item in applications
    )
    return {
        "tracked": len(applications),
        "submitted": len(submitted),
        "recent_30_days": len(recent),
        "in_hiring_process": in_hiring_process,
        "submitted_without_date": sum(not _timestamp_date(item.get("appliedAt")) for item in submitted),
    }


def _application_monthly_rows(applications: list[dict]) -> list[dict]:
    today = date.today()
    current_month = date(today.year, today.month, 1)
    months = [add_months(current_month, offset) for offset in range(-11, 1)]
    counts = {month.strftime("%Y-%m"): 0 for month in months}
    for item in applications:
        if not _application_has_been_submitted(item):
            continue
        applied = _timestamp_date(item.get("appliedAt"))
        if applied:
            month_key = applied.strftime("%Y-%m")
            if month_key in counts:
                counts[month_key] += 1
    return [{"Month": month, "Applications": count} for month, count in counts.items()]


def _application_insights_tab(rx_snapshot: dict) -> None:
    _page_hero(
        "Reactive Resume · application history",
        "See every tracked application in one place",
        "Review application stages, recent activity and monthly progress. This page reads your RxResume Applications list and keeps only a private, minimal local snapshot for fast duplicate checks.",
    )
    refresh_col, refresh_note = st.columns([1, 3], vertical_alignment="center")
    if refresh_col.button("Refresh from Reactive Resume", type="primary", key="refresh_rxresume_applications"):
        with st.spinner("Reading your Reactive Resume Applications list…"):
            rx_snapshot = get_rxresume_application_snapshot(force_refresh=True)
    if rx_snapshot.get("error"):
        if rx_snapshot.get("applications"):
            st.warning("Showing your last saved snapshot; the newest read failed. " + str(rx_snapshot["error"]))
        else:
            st.error("Reactive Resume application history is not available yet. " + str(rx_snapshot["error"]))
    elif rx_snapshot.get("fetched_at"):
        st.success(f"Connected · last refreshed {rx_snapshot['fetched_at']}")
    else:
        st.info("Connect a Reactive Resume API key in the ignored project .env, then refresh this page.")
    if rx_snapshot.get("key_scope"):
        refresh_note.caption("Access used: " + str(rx_snapshot["key_scope"]) + ". This page makes GET requests only.")

    applications = rx_snapshot.get("applications", [])
    summary = _application_activity_summary(applications)
    metrics = st.columns(4)
    metrics[0].metric("Tracked applications", summary["tracked"])
    metrics[1].metric("Applied or progressed", summary["submitted"])
    metrics[2].metric("In hiring process", summary["in_hiring_process"])
    metrics[3].metric("Applied in the last 30 days", summary["recent_30_days"])
    if summary["submitted_without_date"]:
        st.caption(f"{summary['submitted_without_date']} submitted application(s) have no application date. They count in the totals but are left out of date-based charts and six-month checks.")

    data_dir = database_path().parent
    known_import_ids = imported_application_ids(data_dir)
    imported_urls = imported_posting_urls(data_dir)
    linked_records = []
    missing_links = []
    for item in applications:
        application_id = str(item.get("id") or "")
        source_url = str(item.get("sourceUrl") or imported_urls.get(application_id, "")).strip()
        try:
            canonicalize_url(source_url)
            linked_records.append(item)
        except ValueError:
            missing_links.append(item)
    pending_linked = [item for item in linked_records if str(item.get("id") or "") not in known_import_ids]
    pending_missing = [item for item in missing_links if str(item.get("id") or "") not in known_import_ids]
    with st.container(border=True):
        st.markdown("### Import RxResume jobs into the local pipeline")
        counts = st.columns(4)
        counts[0].metric("Already in local pipeline", len(known_import_ids))
        counts[1].metric("Importable from original posting links", len(pending_linked))
        counts[2].metric("Linkless awaiting import", len(pending_missing))
        counts[3].metric("Still need a real link", len(missing_links))
        st.caption("Importing copies tracker titles, companies, locations, dates and stages to your private local pipeline. It does not write to RxResume. Records with no original URL are kept as historical entries; no link is invented, and they cannot be applied to or synced until a real posting link is attached.")
        if pending_linked and st.button(f"Import {len(pending_linked)} linked posting(s)", type="primary", key="import_rxresume_linked_jobs"):
            try:
                result = import_linked_applications(pending_linked, data_dir)
                st.success(
                    f"Imported to the local pipeline: {result['created']} new, {result['matched']} matched to a local posting, "
                    f"{result['already_imported']} already imported. {result['skipped_missing_url']} had no usable URL."
                )
                st.rerun()
            except (OSError, ValueError) as exc:
                st.error(f"Could not import the selected RxResume records: {exc}")
        if pending_missing and st.button(
            f"Import {len(pending_missing)} historical record(s) without a link",
            key="import_rxresume_history_without_links",
        ):
            try:
                result = import_linked_applications(pending_missing, data_dir, include_missing_urls=True)
                st.success(
                    f"Added to the local pipeline: {result['created_without_url']} historical record(s) without links. "
                    f"{result['already_imported']} were already present."
                )
                st.rerun()
            except (OSError, ValueError) as exc:
                st.error(f"Could not import the historical tracker records: {exc}")
        if missing_links:
            st.markdown(f"### Add original posting links · {len(missing_links)} records")
            st.caption("Review the imported role and tracker stage, then paste each real employer posting URL in the last column. Fill as many rows as you have links for and save them together. These links are saved locally; RxResume is not changed.")
            link_query = st.text_input(
                "Find an unlinked role by company or title",
                placeholder=f"Search the {len(missing_links)} unlinked records",
                key="rxresume_missing_url_query",
            ).casefold().strip()
            visible_missing = [
                item for item in missing_links
                if not link_query or link_query in " ".join(str(item.get(field) or "") for field in ("role", "company", "location")).casefold()
            ]
            saved_links = st.session_state.pop("rxresume_posting_links_saved", 0)
            if saved_links:
                st.success(f"Saved {saved_links} original posting link(s) to the local pipeline.")
            saved_errors = st.session_state.pop("rxresume_posting_links_errors", [])
            if saved_errors:
                st.warning(f"{len(saved_errors)} link(s) still need attention.")
                with st.expander("Review link errors"):
                    for error in saved_errors[:20]:
                        st.error(error)
                    if len(saved_errors) > 20:
                        st.caption(f"{len(saved_errors) - 20} additional error(s) are hidden. Correct the visible rows and save again.")
            if not visible_missing:
                st.info("No unlinked records match this search.")
            else:
                draft_key = "rxresume_missing_posting_url_drafts"
                drafts = st.session_state.setdefault(draft_key, {})
                rows = []
                for item in visible_missing:
                    application_id = str(item.get("id") or "")
                    applied_on = _timestamp_date(item.get("appliedAt"))
                    rows.append({
                        "tracker_id": application_id,
                        "Role": str(item.get("role") or "Role not listed"),
                        "Company": str(item.get("company") or "Company not listed"),
                        "Location": str(item.get("location") or ""),
                        "RxResume stage": _rxresume_status(item),
                        "Applied": applied_on.isoformat() if applied_on else "Date not recorded",
                        "Tracker ID": "#" + application_id[-8:] if application_id else "ID unavailable",
                        "Original posting URL": str(drafts.get(application_id) or ""),
                    })
                import pandas as pd

                table_ids = [row["tracker_id"] for row in rows]
                editor_key = "rxresume_missing_links_" + hashlib.sha1("|".join(table_ids).encode("utf-8")).hexdigest()[:12]
                frame = pd.DataFrame(rows).set_index("tracker_id")
                edited = st.data_editor(
                    frame,
                    key=editor_key,
                    hide_index=True,
                    width="stretch",
                    num_rows="fixed",
                    row_height=46,
                    column_order=["Role", "Company", "Location", "RxResume stage", "Applied", "Tracker ID", "Original posting URL"],
                    column_config={
                        "Role": st.column_config.TextColumn("Role", disabled=True, width="large"),
                        "Company": st.column_config.TextColumn("Company", disabled=True, width="medium"),
                        "Location": st.column_config.TextColumn("Location", disabled=True, width="medium"),
                        "RxResume stage": st.column_config.TextColumn("RxResume stage", disabled=True, width="small"),
                        "Applied": st.column_config.TextColumn("Applied", disabled=True, width="small"),
                        "Tracker ID": st.column_config.TextColumn("Tracker ID", disabled=True, width="small"),
                        "Original posting URL": st.column_config.TextColumn(
                            "Original posting URL · paste here",
                            width="large",
                            help="Paste the real employer listing URL. Do not use a search page or invent a link.",
                        ),
                    },
                )
                pending_urls = []
                for application_id, row in edited.iterrows():
                    application_id = str(application_id)
                    posting_url = str(row.get("Original posting URL") or "").strip()
                    if posting_url:
                        drafts[application_id] = posting_url
                        pending_urls.append((application_id, posting_url))
                    else:
                        drafts.pop(application_id, None)
                if pending_urls and st.button(
                    f"Save {len(pending_urls)} posting link(s) to the local pipeline",
                    type="primary",
                    key=editor_key + "_save",
                ):
                    item_by_id = {str(item.get("id") or ""): item for item in visible_missing}
                    saved = 0
                    errors = []
                    for application_id, posting_url in pending_urls:
                        item = item_by_id.get(application_id, {})
                        try:
                            if not application_id:
                                raise ValueError("This tracker entry has no stable ID, so a link cannot be attached safely.")
                            canonicalize_url(posting_url)
                            if application_id in known_import_ids:
                                attach_posting_url(application_id, posting_url, data_dir)
                            else:
                                result = import_linked_applications(
                                    [item],
                                    data_dir,
                                    source_url_overrides={application_id: posting_url},
                                )
                                if result["skipped_missing_url"] or not (
                                    result["created"] or result["matched"] or result["already_imported"]
                                ):
                                    raise ValueError("This tracker entry could not be attached to the local pipeline.")
                            drafts.pop(application_id, None)
                            saved += 1
                        except (OSError, ValueError) as exc:
                            label = f"{item.get('role') or 'Role not listed'} — {item.get('company') or 'Company not listed'}"
                            errors.append(f"{label}: {exc}")
                    if saved:
                        st.session_state["rxresume_posting_links_saved"] = saved
                        if errors:
                            st.session_state["rxresume_posting_links_errors"] = errors
                        st.rerun()
                    if errors:
                        st.warning(f"{len(errors)} link(s) could not be attached. Correct the affected row(s) and save again.")
                        with st.expander("Review link errors"):
                            for error in errors[:20]:
                                st.error(error)
                            if len(errors) > 20:
                                st.caption(f"{len(errors) - 20} additional error(s) are hidden.")
                st.caption(f"Showing {len(visible_missing)} of {len(missing_links)} unlinked Reactive Resume records. Links you save are attached to local history only; adding a URL never changes the RxResume entry.")

    if not applications:
        st.info("No Reactive Resume application records were returned. Saved jobs and submitted applications will appear here after the next refresh.")
        return

    st.markdown("### Activity over time")
    chart_col, status_col = st.columns([1.5, 1], gap="large")
    with chart_col:
        monthly = _application_monthly_rows(applications)
        st.bar_chart(
            {"Month": [item["Month"] for item in monthly], "Applications": [item["Applications"] for item in monthly]},
            x="Month",
            y="Applications",
            height=280,
        )
        st.caption("Applications by the date recorded in RxResume, over the last 12 months.")
    with status_col:
        by_status: dict[str, int] = {}
        for application in applications:
            status = _rxresume_status(application)
            by_status[status] = by_status.get(status, 0) + 1
        statuses = sorted(by_status, key=str.casefold)
        st.bar_chart(
            {"Stage": statuses, "Applications": [by_status[status] for status in statuses]},
            x="Stage",
            y="Applications",
            height=280,
        )
        st.caption("Current stages reported by Reactive Resume.")

    st.markdown("### Application list")
    filter_col, search_col = st.columns([1, 2])
    status_options = ["All stages", *sorted({_rxresume_status(item) for item in applications}, key=str.casefold)]
    selected_status = filter_col.selectbox("Stage", status_options, key="rxresume_application_stage_filter")
    query = search_col.text_input("Find a company or role", key="rxresume_application_search").strip().casefold()
    rows = []
    for application in applications:
        if selected_status != "All stages" and _rxresume_status(application) != selected_status:
            continue
        company = str(application.get("company") or "Company not listed")
        role = str(application.get("role") or "Role not listed")
        if query and query not in company.casefold() and query not in role.casefold():
            continue
        applied_on = _timestamp_date(application.get("appliedAt"))
        updated_on = _timestamp_date(application.get("updatedAt"))
        rows.append({
            "Role": role,
            "Company": company,
            "Location": str(application.get("location") or ""),
            "Stage": _rxresume_status(application),
            "Applied": applied_on.isoformat() if applied_on else "Date not recorded",
            "Last updated": updated_on.isoformat() if updated_on else "",
            "Local pipeline": "Imported" if str(application.get("id") or "") in known_import_ids else "Not imported",
            "Posting link status": "Available" if str(application.get("sourceUrl") or imported_urls.get(str(application.get("id") or ""), "")).strip() else "Original link unavailable",
            "Posting": str(application.get("sourceUrl") or imported_urls.get(str(application.get("id") or ""), "")),
        })
    rows.sort(key=lambda row: _timestamp_date(row["Applied"]) or date.min, reverse=True)
    if rows:
        st.dataframe(
            rows,
            hide_index=True,
            width="stretch",
            column_config={"Posting": st.column_config.LinkColumn("Posting", display_text="Open posting")},
        )
        st.caption(f"Showing {len(rows)} of {len(applications)} Reactive Resume tracker records. Notes, contacts, salary and documents are not copied into this view.")
    else:
        st.info("No applications match these filters.")


def _answer_phrasing_cell(entry: dict) -> str:
    stream = StringIO()
    csv.writer(stream, lineterminator="").writerow([entry.get("question", ""), *(entry.get("aliases") or [])])
    return stream.getvalue()


def _translation_source(entry: dict, entries: list[dict]) -> tuple[str, list[str], str, bool]:
    source_entry = next((
        item for item in entries
        if item.get("pair_key") and item.get("pair_key") == entry.get("pair_key")
        and item.get("id") != entry.get("id")
    ), {})
    source_question = str(entry.get("translation_source_question") or source_entry.get("question") or "")
    source_aliases = list(entry.get("translation_source_aliases") or [])
    translate_question = bool(entry.get("translation_source_question"))
    if translate_question and not source_aliases:
        source_aliases = list(source_entry.get("aliases") or [])
    source_answer = str(entry.get("translation_source_answer") or source_entry.get("answer") or "")
    return source_question, source_aliases, source_answer, translate_question


def _answer_translation_queue(entries: list[dict], catalog: dict, data_dir: Path) -> None:
    pending = [item for item in entries if item.get("translation_state") in {"needs_translation", "question_translated"}]
    if not pending:
        return
    ai_provider = _preferred_ai_provider()
    ai_provider_name = provider_label(ai_provider)
    ai_provider_ready, readiness_message = provider_status(ai_provider)
    with st.expander(f"Language-pair translation queue · {len(pending)}", expanded=True):
        st.caption(f"When you update an answer in either language, its paired row receives the source text. {ai_provider_name} can draft the other-language version; that draft stays unapproved until you review and approve it in the table.")
        if not ai_provider_ready:
            st.info(readiness_message)
            if st.button("Open Connections to choose an AI provider", key="answer_translation_open_connections"):
                _navigate("Connections")
                st.rerun()
        else:
            german_sources = []
            for target in pending:
                if normalize_answer_language(target.get("language")) != "german":
                    continue
                source = next((
                    item for item in entries
                    if item.get("id") != target.get("id")
                    and item.get("pair_key")
                    and item.get("pair_key") == target.get("pair_key")
                    and normalize_answer_language(item.get("language")) == "english"
                    and str(item.get("answer") or "").strip()
                ), None)
                if source:
                    german_sources.append({"target": target, "source": source})
            if german_sources:
                import pandas as pd

                st.markdown("### Translate several English answers into German")
                st.caption(f"Select as many groups as you like; they wait in a queue and {ai_provider_name} translates them ten at a time in the background. {ai_provider_name} receives only the selected English questions, phrasings, and answers. Each returned German row remains an unapproved draft.")
                selection_rows = [{
                    "id": pair["target"]["id"],
                    "Translate": False,
                    "Question phrasings": _answer_phrasing_cell(pair["source"]),
                    "English answer": str(pair["source"].get("answer") or ""),
                    "German row": str(pair["target"].get("question") or ""),
                } for pair in german_sources]
                generation = int(st.session_state.get("answer_translation_batch_generation", 0))
                table_key = web_pages.table_select_all(f"answer_translation_batch_table_{generation}", selection_rows, [("Translate", "Select all")])
                frame = pd.DataFrame(selection_rows).set_index("id")
                edited = st.data_editor(
                    frame,
                    key=table_key,
                    hide_index=True,
                    width="stretch",
                    num_rows="fixed",
                    column_config={
                        "Translate": st.column_config.CheckboxColumn("Select", width="small"),
                        "Question phrasings": st.column_config.TextColumn("English question group", width="large", disabled=True),
                        "English answer": st.column_config.TextColumn("English answer", width="large", disabled=True),
                        "German row": st.column_config.TextColumn("German companion", width="medium", disabled=True),
                    },
                )
                selected_pairs = []
                for pair in german_sources:
                    try:
                        selected = bool(edited.loc[pair["target"]["id"]].get("Translate"))
                    except (KeyError, TypeError):
                        selected = False
                    if selected:
                        selected_pairs.append(pair)
                consent = st.checkbox(
                    f"I agree to send only the selected question groups and answers to {ai_provider_name} for German translation",
                    key=f"answer_translation_batch_consent_{generation}",
                    help=f"The candidate profile, CV, job description, and other answer groups are not included. {ai_provider_name} processes this content under its own privacy and billing terms.",
                )
                st.caption("Only the selected text is sent. Review every draft before approving exact-match reuse.")
                if st.button(
                    f"Queue {len(selected_pairs)} German translation(s) for {ai_provider_name}",
                    type="primary",
                    disabled=not selected_pairs or not consent,
                    key=f"answer_translation_batch_button_{generation}",
                ):
                    from application_autopilot import ai_task_queue

                    added = ai_task_queue.enqueue("translate_german", [pair["target"]["id"] for pair in selected_pairs], provider=ai_provider)
                    ai_task_queue.ensure_worker(PROJECT_ROOT)
                    st.session_state["answer_translation_batch_generation"] = generation + 1
                    st.toast(f"{added} translation(s) queued.")
                    st.rerun()
                web_pages.ai_queue_panel("translate_german", str(PROJECT_ROOT))
                st.divider()
        for entry in pending:
            source_question, source_aliases, source_answer, translate_question = _translation_source(entry, entries)
            target_language = str(entry.get("language") or "German")
            title = str(entry.get("question") or source_question or "Untranslated application question")
            with st.container(border=True):
                st.markdown(f"**{html_lib.escape(title)}** · {target_language} draft")
                if source_question:
                    st.caption("Source question: " + source_question)
                if source_answer:
                    st.markdown("**Source answer**")
                    st.write(source_answer)
                if not ai_provider_ready:
                    continue
                consent = st.checkbox(
                    f"Send only this question group and its answer to {ai_provider_name} for translation into {target_language}",
                    key=f"answer_translation_consent_{entry['id']}",
                    help=f"The job description, CV, and other library answers are not included. {ai_provider_name} receives only the selected question groups and answers; its billing and privacy terms apply.",
                )
                if st.button(
                    f"Draft with {ai_provider_name}",
                    disabled=not consent,
                    key=f"answer_translation_button_{entry['id']}",
                ):
                    try:
                        with st.spinner(f"Translating this question group into {target_language}…"):
                            translated = translate_application_answer(
                                question=source_question or title,
                                aliases=source_aliases,
                                answer=source_answer,
                                translate_question=translate_question,
                                target_language=target_language,
                                provider_key=ai_provider,
                            )
                            save_translation_draft(entry["id"], translated, data_dir=data_dir)
                        st.success("Translation saved as an unapproved draft. Review the wording and final approval checkbox in the table.")
                        st.rerun()
                    except (OSError, ValueError, TranslationError) as exc:
                        st.error(str(exc))


def _answer_review_table(entries: list[dict], catalog: dict, data_dir: Path, widget_key: str) -> None:
    if not entries:
        st.success("Nothing needs review in this section.")
        return
    import pandas as pd

    rows = []
    for entry in entries:
        rows.append({
            "id": entry["id"],
            "Question phrasings": _answer_phrasing_cell(entry),
            "Answer": "" if is_leave_blank(entry.get("answer")) else str(entry.get("answer") or ""),
            "Leave blank": is_leave_blank(entry.get("answer")),
            "Options": (f"{CHOICE_TYPES.get(entry.get('choice_type'), '')}: " + " / ".join(entry.get("choices") or [])) if entry.get("choices") else "",
            "Category": str(entry.get("category") or "Other"),
            "Language": str(entry.get("language") or "Not selected"),
            "Source": str(entry.get("source") or "user"),
            "Translation status": str(entry.get("translation_state") or ""),
            "Translation source answer": str(entry.get("translation_source_answer") or ""),
            "Review notes": str(entry.get("source_note") or ""),
            "Review state": str(entry.get("review_state") or "needs_review"),
            "Remove": False,
            "Confirm accurate + approve exact-match reuse": bool(entry.get("approved_for_reuse")),
        })
    approve_column, remove_column = "Confirm accurate + approve exact-match reuse", "Remove"
    editor_key = web_pages.table_select_all(widget_key, rows, [(approve_column, "Select all answered · approve"), (remove_column, "Select all · remove")])
    if (st.session_state.get(f"{widget_key}__forced") or {}).get(approve_column):
        # "approve all" only ticks rows that have an answer (or Leave blank); empty ones cannot be approved
        for row in rows:
            if not (str(row.get("Answer") or "").strip() or row.get("Leave blank")):
                row[approve_column] = False
    frame = pd.DataFrame(rows).set_index("id")
    column_order = [
        "Question phrasings", "Answer", "Leave blank", "Options", "Category", "Language", "Source", "Translation status", "Translation source answer", "Review notes", "Review state", "Remove",
        "Confirm accurate + approve exact-match reuse",
    ]
    edited = st.data_editor(
        frame,
        key=editor_key,
        hide_index=True,
        width="stretch",
        num_rows="fixed",
        row_height=86,
        column_order=column_order,
        column_config={
            "Question phrasings": st.column_config.TextColumn("Question phrasings · comma-separated", width="large", help="Use quoted CSV phrases or one phrase per line. All listed phrasings share this row’s answer."),
            "Answer": st.column_config.TextColumn("Answer", width="large", help="A blank answer keeps this item paused and unavailable for reuse, unless you tick Leave blank."),
            "Leave blank": st.column_config.CheckboxColumn("Leave blank", width="small",
                                                           help="Tick when the right answer is to leave the field empty (no middle name, no second address line). Approve it like any answer; autofill then skips the field."),
            "Options": st.column_config.TextColumn("Options on the form", width="medium", disabled=True,
                                                   help="For tick-box and choice questions: write one option exactly as shown (several: separated by |), or Yes/No for a single tick box."),
            "Category": st.column_config.TextColumn(
                "Category",
                width="medium",
                help="Type a category or a new category name. Common categories: " + ", ".join(APPLICATION_ANSWER_CATEGORIES) + ".",
            ),
            "Language": st.column_config.TextColumn("Language", width="small"),
            "Source": st.column_config.TextColumn("Found by", width="small", disabled=True),
            "Translation status": st.column_config.TextColumn("Translation", width="small", disabled=True),
            "Translation source answer": st.column_config.TextColumn("Copied source answer", width="large", disabled=True),
            "Review notes": st.column_config.TextColumn("Evidence / review notes", width="large", disabled=True),
            "Review state": st.column_config.TextColumn("State", width="small", disabled=True),
            "Remove": st.column_config.CheckboxColumn("Remove this question group", width="medium"),
            "Confirm accurate + approve exact-match reuse": st.column_config.CheckboxColumn(
                "I confirm this answer is accurate and approve exact-match reuse", width="large"
            ),
        },
    )
    remove_ids = {
        entry["id"] for entry in entries
        if bool(edited.loc[entry["id"]].get("Remove"))
    }
    confirm_removal = True
    if remove_ids:
        confirm_removal = st.checkbox(
            f"Confirm removing {len(remove_ids)} question group(s) from this local library",
            key=f"{widget_key}_confirm_removal",
        )
    if not st.button("Save table changes", type="primary", key=f"{widget_key}_save"):
        return
    if remove_ids and not confirm_removal:
        st.error("Confirm the selected removals before saving.")
        return
    updates: dict[str, dict] = {}
    changed_answer_ids: set[str] = set()
    errors: list[str] = []
    for entry in entries:
        if entry["id"] in remove_ids:
            continue
        try:
            row = edited.loc[entry["id"]]
        except (KeyError, TypeError):
            errors.append("A row could not be matched to its saved question. Reload the page and try again.")
            continue
        phrases = parse_question_phrasings(row.get("Question phrasings", ""))
        answer = LEAVE_BLANK if bool(row.get("Leave blank")) else str(row.get("Answer") or "").strip()
        approved = bool(row.get("Confirm accurate + approve exact-match reuse"))
        if not phrases:
            errors.append(f"Add at least one exact question phrasing to the row that starts ‘{entry['question']}’.")
            continue
        if approved and not answer:
            errors.append(f"Add an answer (or tick Leave blank) before approving reuse for ‘{phrases[0]}’.")
            continue
        source_answer = str(entry.get("translation_source_answer") or "").strip()
        translation_state = str(entry.get("translation_state") or "")
        if source_answer and answer and translation_state == "needs_translation":
            translation_state = "translated_needs_review"
        if approved:
            translation_state = "approved"
        updated = dict(entry)
        updated.update({
            "question": phrases[0],
            "aliases": phrases[1:],
            "answer": answer,
            "category": str(row.get("Category") or "Other").strip() or "Other",
            "language": str(row.get("Language") or "Not selected").strip() or "Not selected",
            "approved_for_reuse": approved,
            "review_state": "approved" if approved else ("needs_review" if answer else "needs_answer"),
            "translation_state": translation_state,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        })
        updates[entry["id"]] = updated
        if answer != str(entry.get("answer") or "").strip():
            changed_answer_ids.add(str(entry["id"]))
    if errors:
        st.error(" ".join(errors[:4]))
        return
    catalog["answers"] = [updates.get(item["id"], item) for item in catalog["answers"] if item["id"] not in remove_ids]
    synchronize_translation_companions(catalog, changed_answer_ids - remove_ids)
    try:
        save_answer_catalog(catalog, data_dir)
    except ValueError as exc:
        st.error(str(exc))
        return
    web_pages.table_select_all_reset(widget_key, [approve_column, remove_column])
    st.success(f"Your changes are saved locally. {len(remove_ids)} question group(s) removed. Only checked, answered rows are available for exact-match reuse.")
    st.rerun()


COMMUNITY_SHARE_GOAL = 20
COMMUNITY_SHARE_LIMIT = 50  # questions pre-selected and sent per share


def _community_bar(waiting: int) -> None:
    """Progress bar that counts up to 20 and changes from green to red in one solid colour as it fills."""
    shown = min(waiting, COMMUNITY_SHARE_GOAL)
    fill = shown / COMMUNITY_SHARE_GOAL
    # green up to 30 % full, then a gradual shift to red at 100 %
    shift = 0.0 if fill <= 0.3 else (fill - 0.3) / 0.7
    green, red = (22, 163, 74), (220, 38, 38)
    color = "rgb(" + ",".join(str(round(g + (r - g) * shift)) for g, r in zip(green, red)) + ")"
    label = f"{shown} of {COMMUNITY_SHARE_GOAL} questions ready to share" + (" · the bar is full, time to share!" if shown == COMMUNITY_SHARE_GOAL else "")
    st.markdown(
        f'<div style="margin:.4rem 0 .9rem"><div style="font-size:.95rem;font-weight:600;margin-bottom:.35rem">{label}</div>'
        f'<div style="background:#e5e7eb;border-radius:999px;height:16px;overflow:hidden">'
        f'<div style="width:{fill * 100:.0f}%;background:{color};height:100%;border-radius:999px;transition:width .4s"></div></div></div>',
        unsafe_allow_html=True,
    )


def _similar_question_groups(items: list[dict], threshold: float = 0.85) -> list[list[dict]]:
    """Groups of near-identical question wordings (same language), for merging before sharing."""
    import difflib

    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9äöüß ]+", "", re.sub(r"\s+", " ", text.casefold())).strip()

    texts = [norm(str(item.get("question") or "")) for item in items]
    parent = list(range(len(items)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if items[i].get("language") != items[j].get("language") or not texts[i] or not texts[j]:
                continue
            matcher = difflib.SequenceMatcher(None, texts[i], texts[j])
            if matcher.real_quick_ratio() >= threshold and matcher.quick_ratio() >= threshold and matcher.ratio() >= threshold:
                parent[root(j)] = root(i)
    groups: dict[int, list[dict]] = {}
    for index, item in enumerate(items):
        groups.setdefault(root(index), []).append(item)
    return [group for group in groups.values() if len(group) > 1]
COMMUNITY_QUOTE = ("“Alone we can do so little; together we can do so much.”", "Helen Keller")
_CONFETTI_HTML = """
<div style="position:relative;height:230px;font-family:system-ui,-apple-system,sans-serif;text-align:center;overflow:hidden">
<canvas id="c" style="position:absolute;inset:0;width:100%;height:100%"></canvas>
<div style="position:relative;padding-top:52px">
<div style="font-size:30px;font-weight:700;color:#0f5f5a">Thank you!</div>
<div style="font-size:16px;color:#334e68;margin-top:6px">__COUNT__ question(s) on their way to the community.</div>
<div style="font-size:18px;font-style:italic;color:#102a43;margin-top:18px">__QUOTE__</div>
<div style="font-size:13px;color:#627d98;margin-top:4px">__AUTHOR__</div>
</div></div>
<script>
const c=document.getElementById('c'),x=c.getContext('2d');c.width=c.offsetWidth;c.height=c.offsetHeight;
const colors=['#16877f','#f0b429','#e12d39','#2186eb','#8e44ad','#27ab83'];
const p=Array.from({length:160},()=>({x:Math.random()*c.width,y:-Math.random()*c.height,w:6+Math.random()*6,h:8+Math.random()*8,
 v:2+Math.random()*3,s:(Math.random()-.5)*2,r:Math.random()*6,dr:(Math.random()-.5)*.2,col:colors[Math.floor(Math.random()*colors.length)]}));
let t=0;(function f(){x.clearRect(0,0,c.width,c.height);for(const q of p){q.y+=q.v;q.x+=q.s;q.r+=q.dr;
 x.save();x.translate(q.x,q.y);x.rotate(q.r);x.fillStyle=q.col;x.fillRect(-q.w/2,-q.h/2,q.w,q.h);x.restore();}
 if(++t<260)requestAnimationFrame(f);else x.clearRect(0,0,c.width,c.height);})();
</script>
"""


def _community_celebration(count: int) -> None:
    import streamlit.components.v1 as components

    quote, author = COMMUNITY_QUOTE
    components.html(_CONFETTI_HTML.replace("__COUNT__", str(int(count))).replace("__QUOTE__", html_lib.escape(quote))
                    .replace("__AUTHOR__", "– " + html_lib.escape(author)), height=240)


COMMUNITY_GET_GOAL = 100


def _community_get_section(community, data_dir: Path) -> None:
    """Get the community's questions: a bar (up to 100) of approved questions not in your library yet, checked once a week."""
    st.markdown("#### ⬇️ Get the community's questions")
    check = community.weekly_check(data_dir, force=bool(st.session_state.pop("community_check_now", False)))
    waiting = int(check.get("new") or 0)
    shown = min(waiting, COMMUNITY_GET_GOAL)
    checked = ""
    if check.get("checked_at"):
        try:
            checked = datetime.fromisoformat(check["checked_at"]).astimezone().strftime("%d %b %Y, %H:%M")
        except ValueError:
            checked = ""
    label = (f"{shown} of {COMMUNITY_GET_GOAL} new community questions waiting for you" if waiting <= COMMUNITY_GET_GOAL
             else f"{COMMUNITY_GET_GOAL}+ new community questions waiting for you")
    st.markdown(
        f'<div style="margin:.4rem 0 .3rem"><div style="font-size:.95rem;font-weight:600;margin-bottom:.35rem">{label}</div>'
        f'<div style="background:#e5e7eb;border-radius:999px;height:16px;overflow:hidden">'
        f'<div style="width:{shown}%;background:#2563eb;height:100%;border-radius:999px;transition:width .4s"></div></div></div>',
        unsafe_allow_html=True,
    )
    st.caption((f"Checked {checked}. " if checked else "") + "Hirondesk looks for new community questions once a week when you open the Answer library; "
               "only a read request is sent, nothing about you.")
    if check.get("error"):
        st.info(check["error"])
    get_col, check_col = st.columns([3, 1])
    if get_col.button(f"⬇️ Get the community's questions{f' ({waiting})' if waiting else ''}", key="community_get", type="primary" if waiting else "secondary",
                      width="stretch", help="Adds questions other job seekers shared to your library, without answers. You answer them yourself."):
        try:
            added = community.add_to_library(community.fetch_questions(), data_dir)
        except community.CommunityError as exc:
            st.warning(str(exc))
        else:
            community.reset_check(data_dir)
            st.success(f"{added} new question(s) added to your library to answer." if added else "You already have every community question.")
            if added:
                st.rerun()
    if check_col.button("🔄 Check now", key="community_check", width="stretch"):
        st.session_state["community_check_now"] = True
        st.rerun()


@st.dialog("Share questions with the community")
def _community_share_dialog(selected: list[dict], shared_before: set[str], data_dir: Path) -> None:
    """Last check before sending: only the question wording leaves this computer."""
    from application_autopilot import community_questions as community
    from application_autopilot.community_contributions import CommunityContributionError
    from application_autopilot.private_store import save_json

    st.markdown(f"You are about to share **{len(selected)} question(s)**: only their wording, language and category. "
                "Your answers, employer names, links, dates and notes stay on this computer.")
    with st.expander("See the questions"):
        for item in selected:
            st.caption(f"• {item.get('question', '')}")
    reviewed = st.checkbox("I checked these questions: no employer names, personal details or confidential wording.", key="community_dialog_reviewed")
    if st.button("🌍 Yes, share them", type="primary", disabled=not reviewed, width="stretch", key="community_dialog_share"):
        try:
            result = community.share_questions(selected)
        except (CommunityContributionError, community.CommunityError) as exc:
            st.error(str(exc))
        else:
            save_json("community_shared.json", sorted(shared_before | {str(item.get("id")) for item in selected}), data_dir)
            st.session_state["community_celebrate"] = result["shared"] + result["already_known"]
            st.rerun()


def _community_questions_box(entries: list[dict], data_dir: Path) -> None:
    """Answer library, top of the page: the bar and one Share button; everything else opens on demand. Answers never leave."""
    from application_autopilot import community_questions as community
    from application_autopilot.community_contributions import CommunityContributionError, question_contribution_json
    from application_autopilot.private_store import load_json, save_json

    with st.container(border=True):
        st.markdown("### 🌍 Share questions with the Hirondesk community")
        celebrated = st.session_state.pop("community_celebrate", 0)
        if celebrated:
            _community_celebration(celebrated)
        shared_before = set(load_json("community_shared.json", [], data_dir) or [])
        # merged wordings: {dropped question id: id of the wording kept}; only the kept one is shared
        merged = dict(load_json("community_merged.json", {}, data_dir) or {})
        # questions you met or added yourself; Hirondesk's own starter questions and the community's are already shared
        to_share = [item for item in entries if str(item.get("question") or "").strip()
                    and item.get("source") not in {"community", "seeded_draft", "paired_translation"}
                    and str(item.get("id")) not in shared_before and str(item.get("id")) not in merged]
        _community_bar(len(to_share))
        button_slot = st.container()  # filled below, once the selection in the details is known
        configured = community.is_configured()
        with st.expander("Choose the questions, merge similar ones, get the community's questions"):
            st.success("🔒 **Your answers stay on this computer and are never shared.** Only the wording of the questions, their language "
                       "and category are sent, so other job seekers can prepare for them too. Employer names, links, dates, notes and your "
                       "profile are never included.")
            if not to_share:
                st.caption(f"All your questions are shared ({len(shared_before)} so far). New questions you meet on application forms will fill the bar again.")
            groups = _similar_question_groups(to_share)
            if groups:
                with st.container(border=True):
                    st.markdown(f"**🔗 {len(groups)} group(s) of similar questions · merge them so each is shared once**")
                    st.caption("Pick the wording to share for each group. The others are not shared; your answer library stays as it is.")
                    keep_choice: dict[int, str] = {}
                    for number, group in enumerate(groups):
                        options = [str(item.get("id")) for item in group]
                        wording = {str(item.get("id")): str(item.get("question") or "") for item in group}
                        keep_choice[number] = st.radio(f"Group {number + 1}", options, format_func=wording.get,
                                                       key=f"community_merge_{number}_{'-'.join(options)}")
                        if st.button("Merge this group", key=f"community_merge_btn_{'-'.join(options)}"):
                            merged.update({option: keep_choice[number] for option in options if option != keep_choice[number]})
                            save_json("community_merged.json", merged, data_dir)
                            st.rerun()
                    if len(groups) > 1 and st.button(f"Merge all {len(groups)} groups", key="community_merge_all", type="primary"):
                        for number, group in enumerate(groups):
                            merged.update({str(item.get("id")): keep_choice[number] for item in group if str(item.get("id")) != keep_choice[number]})
                        save_json("community_merged.json", merged, data_dir)
                        st.rerun()
            labels = {str(item.get("id")): f"{item.get('question', '')[:130]} · {item.get('language', 'English')}" for item in to_share}
            # up to 50 questions waiting to be shared start selected; untick the ones you want to keep to yourself
            selection_key = "community_question_selection_" + hashlib.sha1("|".join(sorted(labels)).encode()).hexdigest()[:10]
            selected_ids = st.multiselect(f"Questions to share (up to {COMMUNITY_SHARE_LIMIT} at a time are selected; remove any you want to keep private)",
                                          list(labels), default=list(labels)[:COMMUNITY_SHARE_LIMIT], format_func=labels.get,
                                          max_selections=COMMUNITY_SHARE_LIMIT, key=selection_key) if labels else []
            if len(labels) > COMMUNITY_SHARE_LIMIT:
                st.caption(f"{len(labels) - len(selected_ids)} more question(s) are waiting; they will be selected after this share.")
            selected = [item for item in to_share if str(item.get("id")) in set(selected_ids)]
            if not configured:
                st.warning("Sharing is not connected to the community server in this copy yet: the Supabase project URL and publishable key "
                           "are missing from `data/community.json` (setup steps in `community/README.md`). Until then you can download the questions as a file.")
                if selected:
                    reviewed = st.checkbox("I checked these questions: no employer names, personal details or confidential wording.",
                                           key="community_question_reviewed")
                    try:
                        st.download_button("Download the selected questions as a file", data=question_contribution_json(selected),
                                           file_name="hirondesk-community-questions.json", mime="application/json",
                                           disabled=not reviewed, key="community_question_download")
                    except CommunityContributionError as exc:
                        st.error(str(exc))
            else:
                _community_get_section(community, data_dir)
            st.caption("Shared questions are checked by the Hirondesk team before anyone else sees them.")
        with button_slot:
            st.markdown('<style>.st-key-community_share button{min-height:4rem;font-size:1.3rem;font-weight:700;border-radius:14px}'
                        '.st-key-community_share button p{font-size:1.3rem}</style>', unsafe_allow_html=True)
            if st.button(f"🌍 Share {len(selected)} question(s) with the community", type="primary", key="community_share", width="stretch",
                         disabled=not (selected and configured),
                         help=None if configured else "Not connected to the community server yet: open the details below."):
                st.session_state.pop("community_dialog_reviewed", None)
                _community_share_dialog(selected, shared_before, data_dir)


def _answer_library_tab(jobs: list[dict] | None = None) -> None:
    _page_hero(
        "Reusable answers · you stay in control",
        "Application question library",
        "Questions found during an application pause here for your answer and approval. All listed phrasings in one row share that answer; different answers stay in separate rows, even when they belong to the same category.",
    )
    data_dir = database_path().parent
    candidate_profile: dict = {}
    german_profile: dict = {}
    try:
        candidate_profile = json.loads((_candidate_profile_path()).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    try:
        german_profile = json.loads((data_dir / "candidate_profile_de.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    profile_edits = load_candidate_profile_edits(candidate_profile, german_profile, data_dir)
    candidate_profile, german_profile = apply_candidate_profile_edits(candidate_profile, german_profile, profile_edits)
    evidence = load_candidate_evidence(PROJECT_ROOT)
    seed_default_questions(
        data_dir,
        candidate_profile=candidate_profile,
        german_profile=german_profile,
        skill_terms=list(evidence.get("skills") or []),
    )
    try:  # questions that ship with this release (collected from the community)
        from application_autopilot.community_questions import add_bundled_questions

        add_bundled_questions(data_dir)
    except Exception:  # a damaged seed file must not break the library
        pass
    catalog = load_answer_catalog(data_dir)
    entries = catalog["answers"]
    _community_questions_box(entries, data_dir)
    reusable_count = sum(bool(item.get("approved_for_reuse")) and bool(item.get("answer")) for item in entries)
    drafts = sum(bool(item.get("answer")) and not item.get("approved_for_reuse") for item in entries)
    unanswered = sum(not bool(item.get("answer")) for item in entries)
    metrics = st.columns(3)
    metrics[0].metric("Approved for exact-match reuse", reusable_count)
    metrics[1].metric("Answers to review", drafts)
    metrics[2].metric("Questions awaiting your answer", unanswered)
    focus_options = ["all", "approved", "review", "unanswered"]
    focus_labels = {
        "all": f"All question groups · {len(entries)}",
        "approved": f"Approved for exact-match reuse · {reusable_count}",
        "review": f"Answers to review · {drafts}",
        "unanswered": f"Questions awaiting your answer · {unanswered}",
    }
    focus = st.radio(
        "Focus the library",
        focus_options,
        format_func=lambda value: focus_labels[value],
        horizontal=True,
        label_visibility="collapsed",
        key="answer_library_focus",
    )
    visible_entries = [
        item for item in entries
        if focus == "all"
        or (focus == "approved" and bool(item.get("approved_for_reuse")) and bool(item.get("answer")))
        or (focus == "review" and bool(item.get("answer")) and not item.get("approved_for_reuse"))
        or (focus == "unanswered" and not bool(item.get("answer")))
    ]
    st.caption(f"Showing {len(visible_entries)} question group(s). Choose one of the queue options above to work through that set at a time.")
    st.info("Questions are paired across English and German. Answer in either language and Hirondesk copies that source answer into the paired translation queue; the selected AI provider can draft the other language. Review both versions and approve each separately. If Python finds a new question, it saves both language rows and pauses the application until the exact-language answer is approved.")

    with st.container(border=True):
        st.markdown("### Add questions from an AI or research session")
        st.caption("Paste new questions here, including questions found by an AI assistant. Separate variants with commas or put one per line. Each new question is paired with an untranslated version in the other language.")
        with st.form("answer_library_capture_questions"):
            new_questions = st.text_area("Question wording", height=100, placeholder="What is your notice period?\nHow soon could you start?")
            capture = st.form_submit_button("Add to review queue")
        if capture:
            phrases = parse_question_phrasings(new_questions)
            if not phrases:
                st.error("Paste at least one question.")
            else:
                for question in phrases:
                    save_pending_question(question, source="ai_or_user_research", data_dir=data_dir)
                st.success(f"Added or matched {len(phrases)} question wording(s). They are not approved for reuse.")
                st.rerun()

    web_pages.choice_questions_section(entries)
    web_pages.answer_writer_section(SimpleNamespace(project_root=PROJECT_ROOT, navigate=_navigate), entries, jobs or [])
    web_pages.answer_drafting_section(SimpleNamespace(project_root=PROJECT_ROOT, navigate=_navigate), entries, jobs or [])
    web_pages.answer_ai_review_section(SimpleNamespace(project_root=PROJECT_ROOT, navigate=_navigate), entries, jobs or [])
    web_pages.answer_writing_check(entries)

    _answer_translation_queue(entries, catalog, data_dir)
    need_review = sum(not item.get("approved_for_reuse") for item in entries)
    review_open = st.expander(f"Review and answer questions · {need_review} need review", icon="📋", key="answer_review_section",
                              on_change="rerun")
    with review_open:
        custom_categories = sorted({str(item.get("category") or "Other") for item in entries if item.get("category") and item.get("category") not in APPLICATION_ANSWER_CATEGORIES}, key=str.casefold)
        category_names = list(APPLICATION_ANSWER_CATEGORIES) + custom_categories
        review_entries = [item for item in visible_entries if not item.get("approved_for_reuse")]
        tabs = st.tabs([f"Review queue · {len(review_entries)}", *category_names])
        with tabs[0]:
            st.caption("The last checkbox is the final approval. Leave it unticked while an answer or its evidence still needs review. Category and language are editable text fields.")
            _answer_review_table(review_entries, catalog, data_dir, "answer_review_queue_editor")
        for index, category in enumerate(category_names, start=1):
            with tabs[index]:
                st.caption("Add multiple answer groups in this category. Phrasings in the same row share an answer; separate rows keep their own answers.")
                category_entries = [item for item in visible_entries if str(item.get("category") or "Other") == category]
                _answer_review_table(category_entries, catalog, data_dir, f"answer_category_{index}_editor")
                with st.form(f"answer_library_add_{index}"):
                    phrasings = st.text_area(
                        "Question phrasings",
                        height=80,
                        placeholder='What is your notice period?, When could you start?\n"Could you tell us your salary expectations?"',
                    )
                    answer = st.text_area("Your definite answer", height=100, placeholder="Enter only an answer that is true for you.")
                    leave_blank = st.checkbox("Leave this field blank (e.g. no middle name)", key=f"answer_library_blank_{index}")
                    language = st.radio("Answer language", ["English", "German"], horizontal=True, key=f"answer_library_language_{index}")
                    add_answer = st.form_submit_button(f"Add answer group to {category}")
                if add_answer:
                    phrases = parse_question_phrasings(phrasings)
                    if not phrases or not (answer.strip() or leave_blank):
                        st.error("Enter at least one question phrasing and a definite answer (or tick Leave blank).")
                    else:
                        try:
                            save_answer(
                                phrases[0],
                                LEAVE_BLANK if leave_blank else answer,
                                category=category,
                                language=language,
                                aliases=phrases[1:],
                                approved_for_reuse=False,
                                data_dir=data_dir,
                            )
                            st.success("Saved as a draft. Review it in the table and tick the final approval only when accurate.")
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
    st.caption(f"Stored privately on this computer: {answer_catalog_path(data_dir)}. Answers never leave this computer.")


def _load_candidate_profile_documents() -> tuple[dict, dict]:
    data_root = database_path().parent.resolve()
    profile_path_local = data_root / "candidate_profile.json"
    try:
        candidate_profile = json.loads(profile_path_local.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        candidate_profile = {}
    try:
        relative = candidate_profile.get("sources", {}).get("master_resume", {}).get("path")
        resume_reference = Path(str(relative)).expanduser() if relative else None
        candidates = ([resume_reference] if resume_reference and resume_reference.is_absolute()
                      else [data_root / resume_reference, PROJECT_ROOT / resume_reference] if resume_reference else [])
        master_path = next(
            path.resolve() for path in candidates
            if path.is_file() and any(
                path.resolve() == base or base in path.resolve().parents
                for base in (data_root, PROJECT_ROOT.resolve())
            )
        ) if candidates else None
        if master_path:
            master_resume = json.loads(master_path.read_text(encoding="utf-8"))
        else:
            master_resume = {}
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        master_resume = {}
    return candidate_profile, master_resume


def _render_english_candidate_profile(candidate_profile: dict, master_resume: dict, edits: dict | None = None) -> None:
    st.markdown("### English candidate profile · selected master CV")
    summary = (edits or {}).get("profile_summary_en") or master_resume.get("summary")
    if isinstance(summary, str) and summary.strip():
        st.write(summary)
    elif isinstance(summary, dict):
        st.write(" ".join(str(value) for value in summary.values() if value))
    else:
        st.caption("The selected English master CV is the source of truth for this profile.")

    confirmed_experience = candidate_profile.get("experience") if isinstance(candidate_profile.get("experience"), list) else []
    if confirmed_experience:
        st.markdown("**Confirmed experience**")
        for role in confirmed_experience:
            title = str(role.get("source_title") or role.get("title") or "Role")
            employer = str(
                role.get("employer_display")
                or role.get("employer")
                or role.get("company")
                or "Employer not listed"
            )
            start = str(role.get("start_date") or "")[:7]
            end = str(role.get("end_date") or "")[:7]
            dates = f" · {start}–{end}" if start or end else ""
            st.markdown(f"- **{title}** · {employer}{dates}")

    sections = master_resume.get("sections") if isinstance(master_resume.get("sections"), dict) else {}
    experience_section = next((value for key, value in sections.items() if "experience" in key.casefold() and isinstance(value, dict)), {})
    experience_items = experience_section.get("items") if isinstance(experience_section.get("items"), list) else []
    if experience_items:
        st.markdown("**Additional experience in the master CV**")
        for role in experience_items:
            if not isinstance(role, dict):
                continue
            title = str(role.get("position") or role.get("title") or "Experience")
            company = str(role.get("company") or "Employer not listed")
            period = str(role.get("period") or role.get("dates") or "")
            location = str(role.get("location") or "")
            st.markdown(f"- **{title}** · {company}" + (f" · {period}" if period else "") + (f" · {location}" if location else ""))
            description = role.get("description")
            if description:
                st.caption(str(description))

    for section_key, label in (("education", "Education"), ("skills", "Skills and tools"), ("languages", "Languages"), ("certifications", "Certifications")):
        if section_key == "languages":
            continue
        section = next((value for key, value in sections.items() if section_key in key.casefold() and isinstance(value, dict)), {})
        items = section.get("items") if isinstance(section.get("items"), list) else []
        if not items:
            continue
        st.markdown(f"**{label}**")
        for item in items:
            if not isinstance(item, dict):
                continue
            if section_key == "skills":
                terms = item.get("keywords") if isinstance(item.get("keywords"), list) else []
                st.write(f"{item.get('name') or 'Skills'}: " + ", ".join(str(term) for term in terms))
            elif section_key == "education":
                st.write(" · ".join(str(value) for value in (item.get("degree"), item.get("area"), item.get("school")) if value))
            elif section_key == "languages":
                st.write(" · ".join(str(value) for value in (item.get("language"), item.get("level") or item.get("fluency")) if value))
            else:
                st.write(" · ".join(str(value) for value in (item.get("title"), item.get("issuer"), item.get("date")) if value))
    language_rows = (edits or {}).get("languages") if isinstance((edits or {}).get("languages"), list) else []
    if language_rows:
        st.markdown("**Languages · editable local profile**")
        for item in language_rows:
            if not isinstance(item, dict) or not item.get("language_en"):
                continue
            st.write(f"{item.get('language_en')} · {item.get('level_en') or 'Level not entered'}")


def _render_german_candidate_profile(german_profile: dict, german_path: Path, evidence: dict) -> None:
    st.markdown("### Deutsches Kandidatenprofil · deutsche Arbeitsfassung")
    st.caption("Private German-language profile stored with your local project data.")
    st.write(german_profile.get("profile_summary_de", ""))
    st.markdown("**Bestätigte Berufserfahrung**")
    for role in german_profile.get("experience", []):
        st.markdown(
            f"- **{role.get('title_de', '')}** · {role.get('company', '')} · "
            f"{str(role.get('start_date', ''))[:7]}–{str(role.get('end_date', ''))[:7]} · {role.get('location', '')}"
        )
    additional_roles = german_profile.get("additional_experience_de", [])
    if additional_roles:
        st.markdown("**Weitere Berufserfahrung**")
        for role in additional_roles:
            st.markdown(f"- **{role.get('title_de', '')}** · {role.get('company', '')} · {role.get('location', '')}")
            if role.get("description_de"):
                st.caption(role["description_de"])
    st.markdown("**Ausbildung und Sprachen**")
    st.write(" · ".join(item.get("qualification_de", "") for item in german_profile.get("education_de", [])))
    st.write(" · ".join(f"{item.get('language')}: {item.get('level')}" for item in german_profile.get("languages", [])))
    st.markdown("**Fähigkeiten und Werkzeuge**")
    for group in german_profile.get("skills", []):
        german_skills = [f"{item.get('de')} ({item.get('original')})" for item in group.get("items", [])]
        st.markdown(f"**{group.get('group_de', 'Fähigkeiten')}:** " + " · ".join(german_skills))
    if evidence.get("added_skills"):
        extra = [f"{item.get('german') or item.get('english')} ({item.get('english')})" for item in evidence["added_skills"]]
        st.markdown("**Zusätzlich von dir bestätigte Fähigkeiten:** " + " · ".join(extra))
    for course in german_profile.get("additional_training_de", []):
        st.caption(f"{course.get('title_de')} · {course.get('date')} · {course.get('status_de') or course.get('type', '')}")
    st.caption(german_profile.get("accuracy_note_de", ""))


def _candidate_profile_editor(candidate_profile: dict, german_profile: dict, edits: dict, data_dir: Path) -> None:
    with st.container(border=True):
        st.markdown("### Edit language levels and profile wording")
        st.caption("These private edits control matching and the AI application brief. The archived master CV and source documents stay unchanged. Tick each language you want Hirondesk to use as confirmed matching evidence.")
        with st.form("candidate_profile_edits_form"):
            st.markdown("**Language versions**")
            language_data = edits.get("languages") or []
            if not language_data:
                # The CV import doesn't fill languages, so this list starts empty for new users. An empty
                # list gives st.data_editor no columns at all ("empty", nothing to type into); an empty
                # typed table keeps the columns and the "+" button to add rows.
                import pandas as pd

                language_data = pd.DataFrame({
                    "language_en": pd.Series(dtype="string"), "level_en": pd.Series(dtype="string"),
                    "language_de": pd.Series(dtype="string"), "level_de": pd.Series(dtype="string"),
                    "confirmed": pd.Series(dtype="bool"),
                })
            language_rows = st.data_editor(
                language_data,
                key="candidate_profile_language_editor",
                hide_index=True,
                num_rows="dynamic",
                width="stretch",
                # Saved rows come back with keys sorted alphabetically; keep a fixed, readable order.
                column_order=("language_en", "level_en", "language_de", "level_de", "confirmed"),
                column_config={
                    "language_en": st.column_config.TextColumn("Language · English", required=True),
                    "level_en": st.column_config.TextColumn("Level / wording · English"),
                    "language_de": st.column_config.TextColumn("Sprache · Deutsch"),
                    "level_de": st.column_config.TextColumn("Niveau / Formulierung · Deutsch"),
                    "confirmed": st.column_config.CheckboxColumn("Confirmed for matching"),
                },
            )
            st.markdown("**Experience titles in both languages**")
            experience_rows = st.data_editor(
                edits.get("experience", []),
                key="candidate_profile_experience_editor",
                hide_index=True,
                num_rows="fixed",
                width="stretch",
                column_config={
                    "source_title": st.column_config.TextColumn("Source role", disabled=True),
                    "title_en": st.column_config.TextColumn("Role title · English", required=True),
                    "title_de": st.column_config.TextColumn("Berufsbezeichnung · Deutsch", required=True),
                    "confirmed": st.column_config.CheckboxColumn("I confirmed this source role"),
                },
            )
            col_en, col_de = st.columns(2)
            with col_en:
                summary_en = st.text_area(
                    "English profile wording (optional override)",
                    value=str(edits.get("profile_summary_en") or ""),
                    height=140,
                    placeholder="Leave blank to use the selected master CV summary.",
                )
            with col_de:
                summary_de = st.text_area(
                    "Deutsche Profilformulierung",
                    value=str(edits.get("profile_summary_de") or german_profile.get("profile_summary_de") or ""),
                    height=140,
                )
            confirm = st.checkbox("I have reviewed these roles, language levels, and profile phrases for accuracy.", key="candidate_profile_edits_confirm")
            saved = st.form_submit_button("Save candidate profile edits", type="primary", width="stretch")
        if saved:
            if not confirm:
                st.error("Review the entries and confirm their accuracy before saving.")
                return
            try:
                language_values = language_rows.to_dict("records") if hasattr(language_rows, "to_dict") else list(language_rows)
                experience_values = experience_rows.to_dict("records") if hasattr(experience_rows, "to_dict") else list(experience_rows)
                target = save_candidate_profile_edits({
                    "languages": language_values,
                    "experience": experience_values,
                    "profile_summary_en": summary_en,
                    "profile_summary_de": summary_de,
                }, data_dir)
            except (OSError, ValueError) as exc:
                st.error(f"Could not save the candidate profile: {exc}")
                return
            st.success(f"Saved privately on this computer: {target}")
            st.rerun()


def _master_resume_import_panel(widget_key: str) -> None:
    st.markdown("### Add your complete CV")
    st.caption("Choose a Reactive Resume JSON export containing your full work history, education, projects, languages, and skills. Hirondesk validates and saves it in your private local data folder; this import does not contact an AI service or upload the file.")
    uploaded = st.file_uploader("Full CV export · JSON", type=["json"], key=widget_key)
    if uploaded is not None and st.button("Save CV locally", type="primary", key=f"{widget_key}_save"):
        try:
            result = import_resume_json(uploaded.getvalue(), database_path().parent)
            st.success(f"Saved {result['document_name']} on this computer.")
            st.rerun()
        except (OSError, ValueError) as exc:
            st.error(str(exc))


def _candidate_tab(jobs: list[dict]) -> None:
    _page_hero(
        "Your private matching profile",
        "The experience behind each match",
        "Review the CV phrases and confirmed facts Hirondesk stores locally for job comparisons. A separate AI task may send selected content to your AI provider; review each prompt first.",
    )
    st.info("New to Hirondesk? Import your complete Reactive Resume JSON, compare its experience and skills with your own LinkedIn profile or downloaded data archive, remove outdated terms, and add the search phrases you want. Hirondesk does not sign in to or fetch LinkedIn.")
    st.caption("Setup instructions: docs/PROFILE_SETUP.md in the project folder.")
    evidence = load_candidate_evidence(PROJECT_ROOT)
    if not evidence.get("available"):
        st.warning(evidence.get("reason", "The selected CV evidence could not be loaded."))
        _master_resume_import_panel("first_run_master_resume_upload")
        return
    st.markdown(f"**Selected source:** {evidence.get('document_name', 'Selected master CV')}  ·  **Local copy:** this computer. AI processing is a separate, user-invoked action.")
    st.caption("Hirondesk surfaces phrases in common; it does not infer seniority, language proficiency, or your eligibility for a role.")
    cards = st.columns(4)
    cards[0].metric("Skills", len(evidence.get("skills", [])), help="Phrases extracted from the selected CV")
    cards[1].metric("Education", len(evidence.get("education", [])))
    cards[2].metric("Experience", len(evidence.get("confirmed_experience", [])), help="User-confirmed role titles")
    cards[3].metric("Languages", len(evidence.get("confirmed_languages", [])), help="User-confirmed language levels")

    profile_language = st.radio(
        "Candidate profile language",
        ["English", "German"],
        horizontal=True,
        key="candidate_profile_language_choice",
        help="English displays the selected master CV. German displays your translated working profile.",
    )
    candidate_profile, master_resume = _load_candidate_profile_documents()
    german_path = database_path().parent / "candidate_profile_de.json"
    try:
        german_profile = json.loads(german_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        german_profile = {}
    data_dir = database_path().parent
    profile_edits = load_candidate_profile_edits(candidate_profile, german_profile, data_dir)
    candidate_profile, german_profile = apply_candidate_profile_edits(candidate_profile, german_profile, profile_edits)
    with st.container(border=True):
        if profile_language == "English":
            _render_english_candidate_profile(candidate_profile, master_resume, profile_edits)
        elif german_profile:
            _render_german_candidate_profile(german_profile, german_path, evidence)
        else:
            st.warning("The German working profile is not available yet.")

    _candidate_profile_editor(candidate_profile, german_profile, profile_edits, data_dir)

    with st.expander("Replace the selected master CV"):
        _master_resume_import_panel("replace_master_resume_upload")
    with st.form("candidate_linkedin_reference_form"):
        profile_fields = load_application_profile(data_dir)
        linkedin_url = st.text_input(
            "Your LinkedIn profile URL (optional)",
            value=str(profile_fields.get("linkedin_url") or ""),
            placeholder="https://www.linkedin.com/in/example-profile",
        )
        st.caption("Stored locally. Hirondesk does not read the profile or request your login details.")
        save_linkedin_url = st.form_submit_button("Save LinkedIn profile URL")
    if save_linkedin_url:
        try:
            save_application_profile({**profile_fields, "linkedin_url": linkedin_url}, data_dir)
            st.success("Saved locally.")
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))

    left, right = st.columns(2)
    with left:
        with st.container(border=True):
            st.markdown("### Skills in the selected CV")
            skills = evidence.get("skills", [])
            if skills:
                visible_skills = skills[:20]
                st.markdown("".join(f'<span class="autopilot-chip">{html_lib.escape(str(item))}</span>' for item in visible_skills), unsafe_allow_html=True)
                if len(skills) > len(visible_skills):
                    with st.expander(f"Show all {len(skills)} CV phrases"):
                        st.markdown("".join(f'<span class="autopilot-chip">{html_lib.escape(str(item))}</span>' for item in skills), unsafe_allow_html=True)
            else:
                st.caption("No skill phrases were found.")
            st.caption(evidence.get("skill_note", "Proficiency is not inferred from a phrase in the CV."))
            overrides = load_skill_overrides()
            add_col, remove_col = st.columns(2, gap="medium")
            with add_col:
                with st.form("candidate_skill_add_form"):
                    new_skill = st.text_input("Add a skill", placeholder="e.g. Salesforce")
                    new_skill_de = st.text_input("German wording (optional)", placeholder="Optional translation")
                    confirm_skill = st.checkbox("I confirm this is my skill or experience", key="candidate_skill_confirm_add")
                    add_skill_clicked = st.form_submit_button("Add to my profile", type="primary", width="stretch")
                if add_skill_clicked:
                    normalized = new_skill.strip()
                    if not normalized:
                        st.error("Enter a skill phrase first.")
                    elif not confirm_skill:
                        st.error("Confirm the skill before adding it to your matching profile.")
                    elif any(item.casefold() == normalized.casefold() for item in evidence.get("skills", [])):
                        st.info("That phrase is already active in your profile.")
                    else:
                        overrides["removed"] = [item for item in overrides["removed"] if item.casefold() != normalized.casefold()]
                        overrides["added"] = [item for item in overrides["added"] if item.get("english", "").casefold() != normalized.casefold()]
                        overrides["added"].append({"english": normalized, "german": new_skill_de.strip()})
                        save_skill_overrides(overrides)
                        st.success(f"Added {normalized} to the local profile and matching evidence.")
                        st.rerun()
            with remove_col:
                active_cv_skills = [item for item in skills if item.casefold() not in {value.casefold() for value in overrides["removed"]}]
                removable = list(dict.fromkeys(active_cv_skills + [item.get("english", "") for item in overrides["added"] if item.get("english")]))
                with st.form("candidate_skill_remove_form"):
                    skill_to_remove = st.selectbox("Remove a skill phrase", removable or ["No skills available"], disabled=not removable)
                    remove_skill_clicked = st.form_submit_button("Remove from matching", disabled=not removable, width="stretch")
                if remove_skill_clicked and removable:
                    if skill_to_remove in [item.get("english") for item in overrides["added"]]:
                        overrides["added"] = [item for item in overrides["added"] if item.get("english") != skill_to_remove]
                    else:
                        overrides["removed"] = list(dict.fromkeys([*overrides["removed"], skill_to_remove]))
                    save_skill_overrides(overrides)
                    st.success(f"Removed {skill_to_remove} from Hirondesk matching. The master CV was left unchanged.")
                    st.rerun()
                if overrides["removed"]:
                    restore = st.selectbox("Restore a removed CV phrase", overrides["removed"], key="candidate_skill_restore")
                    if st.button("Restore phrase", key="candidate_skill_restore_button"):
                        overrides["removed"] = [item for item in overrides["removed"] if item != restore]
                        save_skill_overrides(overrides)
                        st.rerun()
            st.caption("Changes affect Hirondesk matching and stay in a private local file. The archived master CV is never edited by these controls.")
        with st.container(border=True):
            st.markdown("### Education evidence")
            for item in evidence.get("education", []):
                st.markdown(f"• {html_lib.escape(str(item))}")
            if not evidence.get("education"):
                st.caption("No education phrases were found.")
    with right:
        with st.container(border=True):
            st.markdown("### Confirmed experience")
            for item in evidence.get("confirmed_experience", []):
                st.markdown(f"• {html_lib.escape(str(item))}")
            if not evidence.get("confirmed_experience"):
                st.caption("No confirmed experience titles recorded.")
        with st.container(border=True):
            st.markdown("### Confirmed languages")
            languages = evidence.get("confirmed_languages", [])
            if languages:
                st.markdown("".join(f'<span class="autopilot-chip">{html_lib.escape(str(item))}</span>' for item in languages), unsafe_allow_html=True)
            else:
                st.caption("No confirmed languages recorded.")

    if jobs:
        from collections import Counter
        mentions = Counter()
        for job in jobs:
            result = match_job(job, evidence, _search_keywords())
            mentions.update(result.get("candidate_skills_mentioned", []))
        st.markdown("### Where your CV phrases appear")
        st.markdown('<div class="autopilot-section-note">These are literal phrase mentions in saved postings, not a ranking.</div>', unsafe_allow_html=True)
        if mentions:
            st.dataframe([{"CV phrase": name, "Jobs mentioning it": count} for name, count in mentions.most_common(20)], hide_index=True, width="stretch")
        else:
            st.caption("No exact skill phrases from the selected CV have appeared in saved job text yet.")


def add_skill_to_master_cv(skill: str, german: str = "") -> bool:
    """Add a skill you confirmed to your CV skills (the local profile Hirondesk uses for matching, CVs,
    cover letters and answers). The archived master CV file itself is not edited. Returns False if it was already there."""
    skill = " ".join(str(skill or "").split())[:120]
    if not skill:
        return False
    overrides = load_skill_overrides()
    if any(str(item.get("english") or "").casefold() == skill.casefold() for item in overrides["added"]):
        return False
    overrides["removed"] = [item for item in overrides["removed"] if item.casefold() != skill.casefold()]
    overrides["added"].append({"english": skill, "german": " ".join(str(german or "").split())[:120]})
    save_skill_overrides(overrides)
    return True


@st.dialog("Add this skill to your master CV")
def _skill_add_dialog(skill: str, postings: int) -> None:
    st.markdown(f"**{html_lib.escape(skill)}** is asked for in {postings} saved posting(s) but is not in your CV yet.")
    st.caption("Once added, Hirondesk uses it in matching, tailored CVs, cover letters and drafted answers for future applications. "
               "Your archived master CV file is not changed, and you can remove the skill again under Setup → Profile.")
    german = st.text_input("German wording (optional)", key="skill_add_german", placeholder="Leave empty to use the same word")
    sure = st.checkbox("I confirm this is my skill and I can show it in an interview", key="skill_add_sure")
    if st.button(f"➕ Add {skill} to my master CV", type="primary", disabled=not sure, width="stretch", key="skill_add_confirm"):
        add_skill_to_master_cv(skill, german)
        for key in ("skill_add_german", "skill_add_sure"):
            st.session_state.pop(key, None)
        st.session_state["skill_added_notice"] = skill
        st.rerun()


def _skill_add_section(gap_rows: list[dict], added: list[dict]) -> None:
    """Skills postings ask for that your CV does not show: a plus adds the ones you know to your master CV."""
    st.markdown("### ➕ Add skills you know to your master CV")
    st.markdown('<div class="autopilot-section-note">These skills appear in your saved postings but not in your CV. If you already know one, '
                'press its plus: it is added to your CV skills and used in future applications.</div>', unsafe_allow_html=True)
    notice = st.session_state.pop("skill_added_notice", "")
    if notice:
        st.success(f"{notice} is now in your master CV skills and will be used in future applications.")
    added_names = {str(item.get("english") or "").casefold() for item in added}
    gap_rows = [row for row in gap_rows if row["skill"].casefold() not in added_names]
    if not gap_rows:
        st.info("Every skill your saved postings ask for is already in your CV.")
    else:
        show_all = len(gap_rows) <= 24 or st.toggle(f"Show all {len(gap_rows)} skills", key="skill_add_show_all")
        visible = gap_rows if show_all else gap_rows[:24]
        for start in range(0, len(visible), 4):
            columns = st.columns(4)
            for column, row in zip(columns, visible[start:start + 4]):
                if column.button(f"➕ {row['skill']} · {row['postings']}", key=_stable_widget_key("skill_add", row["skill"]), width="stretch",
                                 help=f"Asked for in {row['postings']} posting(s). Add it to your master CV if you know it."):
                    _skill_add_dialog(row["skill"], row["postings"])
        st.caption("The number is how many saved postings ask for the skill.")
    if added:
        with st.expander(f"Skills you added to your master CV · {len(added)}"):
            st.markdown("".join(f'<span class="autopilot-chip">{html_lib.escape(str(item.get("english") or ""))}</span>' for item in added),
                        unsafe_allow_html=True)
            undo = st.selectbox("Remove one again", [str(item.get("english") or "") for item in added], key="skill_add_undo_pick")
            if st.button("Remove from my master CV", key="skill_add_undo"):
                overrides = load_skill_overrides()
                overrides["added"] = [item for item in overrides["added"] if item.get("english") != undo]
                save_skill_overrides(overrides)
                st.rerun()


def _skill_intelligence_tab(jobs: list[dict]) -> None:
    _page_hero(
        "Market signals · personal growth",
        "Skill intelligence & learning lab",
        "Turn every saved job description into a clear view of employer demand, CV evidence, recurring gaps, and your own learning progress.",
    )
    evidence = load_candidate_evidence(PROJECT_ROOT)
    candidate_skills = evidence.get("skills", []) if evidence.get("available") else []
    learning = _load_skill_learning()

    scope = st.radio(
        "Postings to compare",
        ["All saved roles", "Reviewed and later", "Shortlist and later"],
        horizontal=True,
        key="skill_demand_scope",
    )
    if scope == "Reviewed and later":
        selected_jobs = [job for job in jobs if job.get("status") in {"reviewing", "shortlisted", "preparing", "ready_for_review", "submitted_verified", "submission_unknown"}]
    elif scope == "Shortlist and later":
        selected_jobs = [job for job in jobs if job.get("status") in {"shortlisted", "preparing", "ready_for_review", "submitted_verified", "submission_unknown"}]
    else:
        selected_jobs = jobs

    analysis = _cached_skill_demand(selected_jobs, candidate_skills, learning["custom_skills"])
    skill_rows = analysis["skills"]
    session_minutes: dict[str, int] = {}
    session_counts: dict[str, int] = {}
    for session in learning["sessions"]:
        skill = str(session.get("skill") or "")
        session_minutes[skill] = session_minutes.get(skill, 0) + int(session.get("minutes") or 0)
        session_counts[skill] = session_counts.get(skill, 0) + 1
    total_learning_minutes = sum(session_minutes.values())
    gap_rows = [row for row in skill_rows if row["postings"] and not row["has_cv_evidence"]]
    gap_rows.sort(key=lambda row: (row["postings"], row["mentions"], row["required_mentions"], row["skill"].casefold()), reverse=True)

    overview_metrics = st.columns(4)
    overview_metrics[0].metric("Postings in view", analysis["job_count"])
    overview_metrics[1].metric("With descriptions", analysis["jobs_with_descriptions"])
    overview_metrics[2].metric("Demand gaps", len(gap_rows), help="Skills mentioned in saved postings but not found as phrases in the selected CV")
    study_time = f"{total_learning_minutes // 60}h {total_learning_minutes % 60:02d}m" if total_learning_minutes >= 60 else f"{total_learning_minutes} min"
    overview_metrics[3].metric("Study time", study_time, delta=f"{len(learning['sessions'])} session(s)")

    st.caption("A posting is counted once in ‘Postings’; ‘Mentions’ counts literal occurrences in the job title and description. Repeated copies are deduplicated in the saved inventory.")
    if not evidence.get("available"):
        st.warning("Candidate CV evidence is unavailable. Demand counts still work, but CV coverage will show as unavailable.")
    if analysis["jobs_title_only"]:
        st.info(f"{analysis['jobs_title_only']} posting(s) have no saved description text. Their counts use the title only, so demand and gap suggestions may be incomplete. Save the full posting description when researching a role to improve these signals.")

    st.markdown("### Market pulse")
    top_demand = [row for row in skill_rows if row["postings"]][:3]
    focus_columns = st.columns(max(1, len(top_demand)))
    if top_demand:
        for column, row in zip(focus_columns, top_demand):
            with column:
                with st.container(border=True):
                    st.markdown(f"#### {html_lib.escape(row['skill'])}")
                    st.markdown(f'<div class="autopilot-stage-value">{row["postings"]}</div><div class="autopilot-stage-note">saved posting(s) · {row["mentions"]} literal mention(s)</div>', unsafe_allow_html=True)
                    st.caption("CV phrase found" if row["has_cv_evidence"] else "No phrase in selected CV")
    else:
        st.info("No catalogued skill phrases were found in the current postings. More detailed job descriptions will make this view more useful.")

    st.markdown("### High-demand skills to explore")
    st.markdown('<div class="autopilot-section-note">These suggestions combine repeated demand with no matching skill phrase in your selected CV. That is an evidence gap, not a claim that you lack the skill.</div>', unsafe_allow_html=True)
    if gap_rows:
        rec_columns = st.columns(min(3, len(gap_rows)))
        for column, row in zip(rec_columns, gap_rows[:3]):
            record = learning["skills"].get(row["skill"], {})
            with column:
                with st.container(border=True):
                    st.markdown(f"#### {html_lib.escape(row['skill'])}")
                    st.caption(row["category"])
                    st.markdown(f"**{row['postings']}** postings  ·  **{row['mentions']}** mentions")
                    if row["required_mentions"]:
                        st.caption(f"{row['required_mentions']} mention(s) appear near explicit requirement wording.")
                    if row["skill"].casefold() in {str(item.get("english") or "").casefold() for item in load_skill_overrides()["added"]}:
                        st.success("In your master CV")
                    elif st.button("➕ I know this · add to my master CV", key=_stable_widget_key("skill_add_card", row["skill"]), width="stretch"):
                        _skill_add_dialog(row["skill"], row["postings"])
                    if record.get("focus"):
                        st.success("On your focus plan")
                    elif st.button("Add to learning focus", key=_stable_widget_key("focus_skill", row["skill"]), width="stretch"):
                        record.update({"status": "Learning", "focus": True, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
                        learning["skills"][row["skill"]] = record
                        _save_skill_learning(learning)
                        st.rerun()
    else:
        st.info("No repeated demand gaps surfaced in this posting set. If the descriptions are complete, you can still add a skill to track manually below.")

    _skill_add_section(gap_rows, load_skill_overrides()["added"])

    st.markdown("### Gap heatmap")
    st.markdown('<div class="autopilot-section-note">Every catalogued skill found in these postings, grouped by area. Colour shows CV evidence, intensity shows how many postings ask for it. Dashed cells are your highest-leverage learning targets.</div>', unsafe_allow_html=True)
    heat_groups: dict[str, list[dict]] = {}
    for row in skill_rows:
        if row["postings"]:
            heat_groups.setdefault(row["category"], []).append(row)
    for group_rows in heat_groups.values():
        group_rows.sort(key=lambda row: (-row["postings"], row["skill"].casefold()))
    with st.container(border=True):
        st.markdown(ui.heatmap_html(heat_groups, analysis["job_count"]), unsafe_allow_html=True)
    if gap_rows:
        plan_rows = []
        for row in gap_rows[:8]:
            share = row["postings"] / max(1, analysis["job_count"])
            priority = "High" if share >= 0.25 or row["required_mentions"] >= 3 else "Medium" if share >= 0.1 else "Low"
            plan_rows.append({
                "Skill": row["skill"],
                "Area": row["category"],
                "Postings": row["postings"],
                "Share of postings": round(share * 100),
                "Required mentions": row["required_mentions"],
                "Priority": priority,
                "Learning status": learning["skills"].get(row["skill"], {}).get("status", "Not started"),
            })
        st.markdown("**Prioritised learning plan**")
        st.dataframe(
            plan_rows,
            hide_index=True,
            width="stretch",
            column_config={"Share of postings": st.column_config.ProgressColumn("Share of postings", min_value=0, max_value=100, format="%d%%")},
        )
        st.caption("Priority: High when ≥25% of postings or ≥3 required mentions ask for it. Add a skill to your focus plan above, then log sessions below. Only add it to your CV once you can evidence it.")

    st.markdown("### Skill demand by saved posting")
    filter_cols = st.columns([1.3, 1, 1])
    categories = ["All groups"] + list(SKILL_GROUPS) + ["Selected CV phrase", "Custom watchlist"]
    selected_group = filter_cols[0].selectbox("Skill group", categories, key="skill_demand_group")
    include_zero = filter_cols[1].checkbox("Include zero-mention skills", value=False, key="skill_include_zero")
    gaps_only = filter_cols[2].checkbox("Only show no-CV-evidence", value=False, key="skill_gaps_only")
    visible_rows = [
        row for row in skill_rows
        if (selected_group == "All groups" or row["category"] == selected_group)
        and (include_zero or row["postings"] > 0)
        and (not gaps_only or not row["has_cv_evidence"])
    ]
    if visible_rows:
        st.dataframe([{
            "Skill": row["skill"],
            "Group": row["category"],
            "Postings": row["postings"],
            "Mentions": row["mentions"],
            "Required wording": row["required_mentions"],
            "CV phrase": "Found" if row["has_cv_evidence"] else ("Not found" if evidence.get("available") else "Unavailable"),
            "Learning stage": learning["skills"].get(row["skill"], {}).get("status", "Not tracked"),
            "Study minutes": session_minutes.get(row["skill"], 0),
        } for row in visible_rows], hide_index=True, width="stretch")
        st.caption("‘Required wording’ is a nearby text signal such as ‘required’, ‘essential’, or ‘must-have’; review the posting excerpt before treating it as a requirement.")
    else:
        st.info("No skills match those filters yet. Include zero-mention skills or broaden the posting scope.")

    if visible_rows:
        selected_skill = st.selectbox("Inspect this skill across individual roles", [row["skill"] for row in visible_rows], key="skill_job_evidence")
        selected_record = next((row for row in visible_rows if row["skill"] == selected_skill), None)
        if selected_record:
            st.markdown(f"#### {html_lib.escape(selected_skill)} · job-by-job evidence")
            st.caption(f"{selected_record['postings']} unique posting(s) · {selected_record['mentions']} title and description mention(s)")
            if selected_record["posting_details"]:
                for detail in selected_record["posting_details"]:
                    with st.container(border=True):
                        role_col, title_col, description_col, priority_col = st.columns([3, 1, 1, 1.25])
                        role_col.markdown(f'<div class="autopilot-card-title">{html_lib.escape(str(detail["title"]))}</div>', unsafe_allow_html=True)
                        role_col.markdown(f'<div class="autopilot-card-meta">{html_lib.escape(str(detail["company"]))} · {html_lib.escape(str(detail["location"]))}</div>', unsafe_allow_html=True)
                        role_col.caption(STATUS_LABELS.get(str(detail["status"]), str(detail["status"])))
                        title_col.metric("Title", detail["title_mentions"])
                        description_col.metric("Description", detail["description_mentions"])
                        priority_col.metric("Required wording", detail["required_mentions"])
                        if detail["snippets"]:
                            st.text("Posting excerpts: " + " · ".join(detail["snippets"]))
                        if str(detail["url"]).startswith(("https://", "http://")):
                            st.link_button("Open original posting ↗", detail["url"])
            else:
                st.caption("No saved posting contains this skill yet.")

    st.markdown("### Your learning plan")
    st.caption("Set these stages yourself. CV evidence, personal knowledge, and learning progress are tracked separately.")
    skill_options = [row["skill"] for row in skill_rows]
    if not skill_options:
        skill_options = list(SKILL_ALIASES)

    learning_col, session_col = st.columns(2, gap="large")
    with learning_col:
        with st.container(border=True):
            st.markdown("#### Set a skill goal")
            with st.form("save_skill_learning_goal"):
                goal_skill = st.selectbox("Skill", skill_options, key="learning_goal_skill")
                existing_goal = learning["skills"].get(goal_skill, {})
                saved_stage = existing_goal.get("status", "Not started")
                stage_index = LEARNING_STAGES.index(saved_stage) if saved_stage in LEARNING_STAGES else 0
                stage_value = st.selectbox("My learning stage", LEARNING_STAGES, index=stage_index, key="learning_goal_stage")
                goal_text = st.text_input("Next practice goal", value=str(existing_goal.get("goal") or ""), placeholder="e.g. Build a small spatial ETL workflow", key="learning_goal_text")
                resource_url = st.text_input("Course or learning resource URL", value=str(existing_goal.get("resource_url") or ""), placeholder="https://…", key="learning_goal_resource")
                proof_url = st.text_input("Portfolio or practice evidence URL", value=str(existing_goal.get("proof_url") or ""), placeholder="https://…", key="learning_goal_proof")
                on_focus = st.checkbox("Keep this in my focus list", value=bool(existing_goal.get("focus")), key="learning_goal_focus")
                save_goal = st.form_submit_button("Save skill plan", type="primary", width="stretch")
            if save_goal:
                invalid_url = next((value for value in (resource_url.strip(), proof_url.strip()) if value and (urlsplit(value).scheme not in {"https", "http"} or not urlsplit(value).hostname)), "")
                if invalid_url:
                    st.error("Learning and evidence links need a valid HTTP or HTTPS address.")
                else:
                    learning["skills"][goal_skill] = {
                        **learning["skills"].get(goal_skill, {}),
                        "status": stage_value,
                        "goal": goal_text.strip(),
                        "resource_url": resource_url.strip(),
                        "proof_url": proof_url.strip(),
                        "focus": on_focus,
                        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    }
                    _save_skill_learning(learning)
                    st.success(f"Saved your {goal_skill} learning plan on this computer.")
                    st.rerun()
    with session_col:
        with st.container(border=True):
            st.markdown("#### Log a study session")
            with st.form("log_skill_learning_session"):
                session_skill = st.selectbox("Skill practiced", skill_options, key="learning_session_skill")
                session_date = st.date_input("Date", value=date.today(), key="learning_session_date")
                minutes = st.number_input("Minutes", min_value=5, max_value=720, value=30, step=15, key="learning_session_minutes")
                topic = st.text_input("What did you study or build?", placeholder="A small project, lesson, or exercise", key="learning_session_topic")
                session_url = st.text_input("Optional resource or artifact link", placeholder="https://…", key="learning_session_url")
                log_session = st.form_submit_button("Log learning", type="primary", width="stretch")
            if log_session:
                parsed = urlsplit(session_url.strip()) if session_url.strip() else None
                if not topic.strip():
                    st.error("Add a short note about what you practiced or built.")
                elif parsed and (parsed.scheme not in {"https", "http"} or not parsed.hostname):
                    st.error("The session link needs a valid HTTP or HTTPS address.")
                else:
                    learning["sessions"].append({
                        "skill": session_skill,
                        "date": session_date.isoformat(),
                        "minutes": int(minutes),
                        "topic": topic.strip(),
                        "url": session_url.strip(),
                        "logged_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    })
                    existing_goal = learning["skills"].get(session_skill, {})
                    if not existing_goal.get("status") or existing_goal.get("status") == "Not started":
                        existing_goal["status"] = "Learning"
                    existing_goal["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    learning["skills"][session_skill] = existing_goal
                    _save_skill_learning(learning)
                    st.success(f"Logged {int(minutes)} minutes for {session_skill}.")
                    st.rerun()

    tracked = [
        {"Skill": skill, "Stage": record.get("status", "Not started"), "Focus": "Yes" if record.get("focus") else "", "Study minutes": session_minutes.get(skill, 0), "Sessions": session_counts.get(skill, 0), "Next goal": record.get("goal", ""), "Portfolio proof": record.get("proof_url", "")}
        for skill, record in learning["skills"].items()
    ]
    if tracked:
        st.markdown("#### Tracked skills")
        st.dataframe(sorted(tracked, key=lambda row: (row["Focus"] != "Yes", row["Study minutes"]), reverse=True), hide_index=True, width="stretch")

    recent_sessions = sorted(learning["sessions"], key=lambda item: (str(item.get("date") or ""), str(item.get("logged_at") or "")), reverse=True)[:10]
    if recent_sessions:
        st.markdown("#### Recent learning activity")
        st.dataframe([{
            "Date": item.get("date", ""),
            "Skill": item.get("skill", ""),
            "Minutes": item.get("minutes", 0),
            "Practice note": item.get("topic", ""),
            "Resource / artifact": item.get("url", ""),
        } for item in recent_sessions], hide_index=True, width="stretch")

    with st.expander("Add a skill to watch"):
        st.caption("Add any skill or tool missing from the vocabulary, in any profession. Alias phrases are counted as one skill.")
        with st.form("add_custom_skill_watch"):
            custom_name = st.text_input("Skill name", placeholder="e.g. Salesforce")
            custom_aliases = st.text_input("Other names or aliases", placeholder="Optional alternate names, separated by commas")
            custom_group = st.selectbox("Group", list(SKILL_GROUPS) + ["Custom watchlist"], key="custom_skill_group")
            add_custom = st.form_submit_button("Add to skill vocabulary")
        if add_custom:
            name = custom_name.strip()
            existing_names = {row["skill"].casefold() for row in skill_rows}
            if not name:
                st.error("Enter a skill name.")
            elif name.casefold() in existing_names:
                st.warning("That skill is already in the vocabulary.")
            else:
                aliases = [name] + [value.strip() for value in custom_aliases.split(",") if value.strip()]
                learning["custom_skills"].append({"name": name, "aliases": list(dict.fromkeys(aliases)), "category": custom_group})
                _save_skill_learning(learning)
                st.success(f"Added {name} to the local skill vocabulary.")
                st.rerun()

    st.caption("All learning notes and links stay in the local Hirondesk data folder. No CV text or learning log is sent to Reactive Resume or anywhere else.")


def _sources_settings_tab() -> None:
    _page_hero(
        "Configure your search",
        "Your sources, keywords, and feeds",
        "Tune what Python looks for, add public company boards, and keep your favorite job portals close at hand.",
    )
    settings = _load_local_settings()
    totals = st.columns(3)
    totals[0].metric("Search phrases", len(_search_keywords()))
    totals[1].metric("Saved company boards", len(settings.get("company_boards", [])))
    totals[2].metric("Public feeds", len(settings.get("feed_sources", [])))
    st.caption("Search preferences are stored in the private Hirondesk data folder on this computer.")
    with st.form("preferred_search_location_form"):
        preferred_location = st.text_input(
            "Preferred city, region, or country (optional)",
            value=str(settings.get("preferred_location") or ""),
            placeholder="e.g. Toronto, Canada",
        )
        save_location = st.form_submit_button("Save location on this computer")
    if save_location:
        settings["preferred_location"] = preferred_location.strip()[:200]
        _save_local_settings(settings)
        st.success("Saved locally. A public job search sends this location only when you start that search.")
        st.rerun()
    with st.expander("Job types to exclude", expanded=False):
        ranking_preferences = load_ranking_preferences()
        exclusion_options = list(dict.fromkeys([*default_excluded_job_types(), *ranking_preferences.get("excluded_job_types", [])]))
        with st.form("job_type_exclusion_form"):
            excluded_job_types = st.multiselect(
                "Hide these job types by title",
                options=exclusion_options,
                default=ranking_preferences.get("excluded_job_types", []),
                accept_new_options=True,
                help="These terms are checked in the job title only. Discover jobs hides matches (you can reveal them); Rank & shortlist marks them vetoed.",
            )
            save_exclusions = st.form_submit_button("Save job-type exclusions")
        if save_exclusions:
            ranking_preferences["excluded_job_types"] = [str(item).strip() for item in excluded_job_types if str(item).strip()]
            save_ranking_preferences(ranking_preferences)
            st.success("Job-type exclusions saved locally.")
            st.rerun()
    with st.container(border=True):
        st.markdown("### Add a search keyword")
        with st.form("add_custom_keyword_form", clear_on_submit=True):
            new_keyword = st.text_input("Keyword or role phrase", placeholder="e.g. Project Manager")
            add_keyword = st.form_submit_button("Add keyword")
        if add_keyword:
            phrase = new_keyword.strip()
            if not phrase:
                st.error("Enter a keyword first.")
            elif phrase.casefold() in {item.casefold() for item in _search_keywords()}:
                st.warning("That keyword is already in your search list.")
            else:
                settings["custom_keywords"].append(phrase)
                _save_local_settings(settings)
                st.success(f"Added “{phrase}” to keyword search.")
                st.rerun()

        custom_keywords = settings.get("custom_keywords", [])
        if custom_keywords:
            st.markdown("**Your custom phrases**")
            for index, phrase in enumerate(custom_keywords):
                phrase_col, remove_col = st.columns([5, 1])
                phrase_col.markdown(f'<div class="autopilot-setting-row">{html_lib.escape(phrase)}</div>', unsafe_allow_html=True)
                if remove_col.button("Remove", key=_stable_widget_key("remove_custom_keyword", f"{index}-{phrase}")):
                    settings["custom_keywords"] = [item for item in custom_keywords if item != phrase]
                    _save_local_settings(settings)
                    st.rerun()
        st.caption(f"{len(_search_keywords())} search phrases are available on the Discover jobs page.")

    with st.expander("Manage built-in role, domain, and software phrases"):
        st.caption("Remove any built-in phrase from your searches. Removed phrases can be restored here; your edits stay on this computer.")
        disabled_terms = {item.casefold() for item in settings.get("disabled_keywords", [])}
        term_groups = [
            ("Role and domain searches", SEARCH_CONFIG.get("keywords", [])),
            ("Skills and software searches", SEARCH_CONFIG.get("skill_keywords", [])),
        ]
        for group_index, (group_label, group_terms) in enumerate(term_groups):
            st.markdown(f"**{group_label}**")
            active_terms = [str(term).strip() for term in group_terms if str(term).strip() and str(term).strip().casefold() not in disabled_terms]
            for term_index, phrase in enumerate(active_terms):
                phrase_col, remove_col = st.columns([5, 1])
                phrase_col.markdown(f'<div class="autopilot-setting-row">{html_lib.escape(phrase)}</div>', unsafe_allow_html=True)
                if remove_col.button("Remove", key=f"remove_builtin_search_{group_index}_{term_index}_{_stable_widget_key('term', phrase)}"):
                    settings["disabled_keywords"] = list(dict.fromkeys([*settings.get("disabled_keywords", []), phrase]))
                    _save_local_settings(settings)
                    st.rerun()
        removed_builtins = [term for term in _built_in_search_keywords() if term.casefold() in disabled_terms]
        if removed_builtins:
            st.markdown("**Removed built-in phrases**")
            for term_index, phrase in enumerate(removed_builtins):
                phrase_col, restore_col = st.columns([5, 1])
                phrase_col.markdown(f'<div class="autopilot-setting-row">{html_lib.escape(phrase)}</div>', unsafe_allow_html=True)
                if restore_col.button("Restore", key=f"restore_builtin_search_{term_index}_{_stable_widget_key('term', phrase)}"):
                    settings["disabled_keywords"] = [item for item in settings.get("disabled_keywords", []) if item.casefold() != phrase.casefold()]
                    _save_local_settings(settings)
                    st.rerun()

    with st.container(border=True):
        st.markdown("### Save a company board for repeat searches")
        st.caption("Enter the short company identifier from its public careers address. These are public board names, not access keys.")
        with st.form("add_company_board_form"):
            provider = st.selectbox("Board platform", list(BOARD_PROVIDERS), key="settings_board_provider",
                                    help="TalentGlade: the company part of <company>.talentglade.com")
            board_slug = st.text_input("Board token / site slug", placeholder="e.g. acme", key="settings_board_slug")
            company_name = st.text_input("Company display name", key="settings_board_company")
            add_board = st.form_submit_button("Save company board")
        if add_board:
            slug = board_slug.strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
                st.error("Use the short board identifier with letters, numbers, hyphens, or underscores.")
            elif any(item.get("provider") == provider and item.get("slug", "").casefold() == slug.casefold() for item in settings["company_boards"]):
                st.warning("That company board is already saved.")
            else:
                settings["company_boards"].append({
                    "provider": provider,
                    "slug": slug,
                    "company": company_name.strip() or slug,
                })
                _save_local_settings(settings)
                st.success(f"Saved the {provider} board for {company_name.strip() or slug}.")
                st.rerun()

        boards = settings.get("company_boards", [])
        if boards:
            st.markdown("**Saved boards**")
            for index, item in enumerate(boards):
                board_col, remove_col = st.columns([5, 1])
                board_col.markdown(
                    f'<div class="autopilot-setting-row"><strong>{html_lib.escape(str(item.get("company") or item.get("slug") or "Company"))}</strong>'
                    f'<br><span class="autopilot-card-meta">{html_lib.escape(str(item.get("provider") or "Board"))} · {html_lib.escape(str(item.get("slug") or ""))}</span></div>',
                    unsafe_allow_html=True,
                )
                if remove_col.button("Remove", key=_stable_widget_key("remove_board", f"{index}-{item.get('provider')}-{item.get('slug')}")):
                    settings["company_boards"] = [saved for saved in boards if saved != item]
                    _save_local_settings(settings)
                    st.rerun()
        else:
            st.info("No company boards saved yet. Add one here, then search it from Discover jobs.")

    with st.container(border=True):
        st.markdown("### Connect a public RSS, Atom, or JSON job feed")
        st.caption("Add a public feed URL you are allowed to use. Python reads the feed only and keeps each employer posting link as the source; it does not crawl linked pages automatically.")
        with st.form("add_public_feed_form"):
            feed_name = st.text_input("Feed or company name", placeholder="e.g. Example jobs feed")
            feed_url = st.text_input("Public feed URL", placeholder="https://example.com/careers/feed.xml")
            add_feed = st.form_submit_button("Save public feed")
        if add_feed:
            parsed_feed = urlsplit(feed_url.strip())
            if parsed_feed.scheme not in {"https", "http"} or not parsed_feed.netloc or parsed_feed.username or parsed_feed.password:
                st.error("Enter a valid public HTTP or HTTPS feed URL without embedded credentials.")
            elif any(str(item.get("url", "")).casefold() == feed_url.strip().casefold() for item in settings["feed_sources"]):
                st.warning("That feed URL is already configured.")
            else:
                settings["feed_sources"].append({
                    "name": feed_name.strip() or parsed_feed.hostname or "Public job feed",
                    "url": feed_url.strip(),
                })
                _save_local_settings(settings)
                st.success("Saved. The feed will be checked only when you run a Python scan.")
                st.rerun()
        feeds = settings.get("feed_sources", [])
        if feeds:
            for index, feed in enumerate(feeds):
                feed_col, remove_col = st.columns([5, 1])
                feed_col.write(f"**{feed.get('name', 'Public feed')}**  \n{feed.get('url', '')}")
                if remove_col.button("Remove", key=f"remove_public_feed_{index}"):
                    settings["feed_sources"] = [item for item in feeds if item != feed]
                    _save_local_settings(settings)
                    st.rerun()
        else:
            st.info("No public job feeds configured yet.")

    st.markdown("### Job platforms")
    st.markdown('<div class="autopilot-section-note">Your portals in priority order. Discover jobs lists them the same way. Add any portal you use, '
                'give it a tier and move it up or down.</div>', unsafe_allow_html=True)
    _portal_manager()

    routing = SEARCH_CONFIG.get("routing", [])
    if routing:
        with st.expander("Which platforms fit each search"):
            for item in routing:
                st.markdown(f"**{html_lib.escape(str(item.get('category') or 'Role type'))}**  ·  {html_lib.escape(', '.join(item.get('platforms', [])))}")


def _saved_for_later_tab(all_jobs: list[dict], entries: dict[str, dict]) -> None:
    """Discover jobs → Saved for later: postings you parked, to decide on later."""
    st.caption("Postings you found but are not ready to decide on. They stay in your local database, so duplicate checks still know them, "
               "but they are taken out of every other list (New, Shortlist, Application desk, Apply now…) until you bring them back.")
    by_id = {int(job["id"]): job for job in all_jobs}
    rows = [(by_id[int(key)], entry) for key, entry in entries.items() if int(key) in by_id]
    missing = [key for key in entries if int(key) not in by_id]
    if missing:
        saved_for_later.unpark([int(key) for key in missing])
    if not rows:
        st.info("Nothing saved for later. In the search results below or on any selection of roles, use 🅿️ Save for later.")
        return
    rank_ctx = SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords)
    due_ids = saved_for_later.due(entries)
    scores = {int(job["id"]): web_pages.score_of(rank_ctx, job) for job, _ in rows}
    stats = st.columns(4)
    stats[0].metric("Saved for later", len(rows))
    stats[1].metric("Reminder due", len([job for job, _ in rows if int(job["id"]) in due_ids]))
    stats[2].metric("Score ≥ 70", sum(score >= 70 for score in scores.values()))
    old = sum(1 for job, entry in rows if (saved_for_later.ages(entry, job)["posted_days"] or 0) > 45)
    stats[3].metric("Posted 45+ days ago", old, help="Older postings are often filled. Check before you invest time.")
    controls = st.columns([1.6, 1.2])
    sort_labels = {"due": "⏰ Reminders first", "newest": "🕒 Saved most recently", "oldest": "⏳ Saved longest ago", "score": "🎯 Score · high to low", "company": "🏢 Company A–Z"}
    order = controls[0].radio("Sort", list(sort_labels), format_func=sort_labels.get, horizontal=True, key="later_sort", label_visibility="collapsed")
    query = controls[1].text_input("Search", placeholder="Role, company, location", key="later_query", label_visibility="collapsed").casefold().strip()
    if query:
        rows = [(job, entry) for job, entry in rows if query in " ".join(str(job.get(field) or "") for field in ("title", "company", "location")).casefold()]
    keys = {
        "due": lambda item: (int(item[0]["id"]) not in due_ids, item[1].get("revisit_on") or "9999", -scores[int(item[0]["id"])]),
        "newest": lambda item: str(item[1].get("saved_at") or ""),
        "oldest": lambda item: str(item[1].get("saved_at") or ""),
        "score": lambda item: -scores[int(item[0]["id"])],
        "company": lambda item: (str(item[0].get("company") or "").casefold(), str(item[0].get("title") or "").casefold()),
    }
    rows.sort(key=keys[order], reverse=order == "newest")
    selection_keys = {int(job["id"]): f"later_pick_{int(job['id'])}" for job, _ in rows}
    web_pages.select_all_box(list(selection_keys.values()), "later_select_all", f"Select all {len(rows)} saved postings")
    for job, entry in rows:
        job_id = int(job["id"])
        age = saved_for_later.ages(entry, job)
        with st.container(border=True):
            pick_col, body_col, score_col, more_col = st.columns([0.05, 0.55, 0.22, 0.18], vertical_alignment="center")
            pick_col.checkbox("Select", key=selection_keys[job_id], label_visibility="collapsed")
            chips = [f"saved {age['saved_days']} day(s) ago" if age["saved_days"] is not None else "", str(job.get("location") or ""),
                     f"posted {age['posted_days']} days ago" if age["posted_days"] is not None else "", str(entry.get("reason") or "")]
            body_col.markdown(f"**{html_lib.escape(str(job.get('title') or 'Untitled role'))}** · {html_lib.escape(str(job.get('company') or ''))}"
                              + (" &nbsp;<span class='autopilot-chip'>⏰ reminder due</span>" if job_id in due_ids else "")
                              + (" &nbsp;<span class='autopilot-chip'>may be filled</span>" if (age["posted_days"] or 0) > 45 else "")
                              + "<br><span class='autopilot-card-meta'>" + html_lib.escape(" · ".join(chip for chip in chips if chip)) + "</span>"
                              + (f"<br><span class='autopilot-card-meta'>📝 {html_lib.escape(entry['note'])}</span>" if entry.get("note") else ""),
                              unsafe_allow_html=True)
            score_col.progress(min(1.0, scores[job_id] / 100), text=f"🎯 {scores[job_id]}")
            with more_col.popover("⋯", width="stretch"):
                if job.get("url"):
                    st.link_button("Open posting ↗", str(job["url"]), width="stretch")
                when = st.date_input("Remind me on", value=date.fromisoformat(entry["revisit_on"]) if entry.get("revisit_on") else None, key=f"later_when_{job_id}", format="YYYY-MM-DD")
                note = st.text_area("Note", value=str(entry.get("note") or ""), key=f"later_note_{job_id}", height=70, placeholder="Why you saved it, what to check")
                if st.button("Save note & reminder", key=f"later_save_{job_id}"):
                    saved_for_later.update(job_id, note=note, revisit_on=when.isoformat() if when else "")
                    st.session_state["open_saved_for_later"] = True
                    st.rerun()
                if st.toggle("Show posting text", key=f"later_text_{job_id}"):
                    st.write(str(job.get("description_text") or "No description saved.")[:3000])
    chosen = [job for job, _ in rows if st.session_state.get(selection_keys[int(job["id"])])]
    st.markdown(f"#### {len(chosen)} selected")
    actions = st.columns(5)

    def finish(target: str | None, label: str) -> None:
        ids = [int(job["id"]) for job in chosen]
        if target:
            _move_jobs_to(chosen, target)
        saved_for_later.unpark(ids)
        for job_id in ids:
            st.session_state.pop(selection_keys[job_id], None)
        st.session_state["open_saved_for_later"] = True
        st.success(f"{label} {len(ids)} posting(s).")
        st.rerun()

    if actions[0].button("↩️ Back to New", key="later_back_new", disabled=not chosen, width="stretch", type="primary"):
        finish("discovered", "Moved back to New:")
    if actions[1].button("⭐ Shortlist", key="later_shortlist", disabled=not chosen, width="stretch"):
        finish("shortlisted", "Shortlisted:")
    if actions[2].button("👀 To review", key="later_review", disabled=not chosen, width="stretch"):
        finish("reviewing", "Sent to review:")
    if actions[3].button("🙅 Not interested", key="later_drop", disabled=not chosen, width="stretch"):
        finish("not_interested", "Marked not interested:")
    with actions[4].popover("🗑️ Delete", width="stretch", disabled=not chosen):
        st.caption("Deletes the selected postings and their local history from this computer. Reactive Resume is not touched.")
        if st.button(f"Delete {len(chosen)} posting(s)", key="later_delete", type="primary"):
            connection = connect()
            try:
                with connection:
                    removed = delete_jobs(connection, [int(job["id"]) for job in chosen])
            finally:
                connection.close()
            finish(None, f"Deleted ({removed}):")


def _portal_manager() -> None:
    """Settings → Job platforms: priority tiers, order, your own portals."""
    portals = job_portals.all_portals(SEARCH_CONFIG.get("platforms", []))
    for tier, tier_label in job_portals.TIERS.items():
        group = [portal for portal in portals if portal["tier"] == tier]
        if not group:
            continue
        with st.expander(f"{tier_label} · {len(group)}", expanded=tier == "top"):
            for index, portal in enumerate(group):
                pid = str(portal["id"])
                name_col, tier_col, up_col, down_col, more_col = st.columns([3.2, 1.4, 0.45, 0.45, 0.9], vertical_alignment="center")
                name_col.markdown(f"**{html_lib.escape(portal['name'])}**" + (" <span class='autopilot-chip'>yours</span>" if portal.get("custom") else "")
                                  + f"<br><span class='autopilot-card-meta'>{html_lib.escape(str(portal.get('notes') or portal.get('url') or ''))[:160]}</span>",
                                  unsafe_allow_html=True)
                new_tier = tier_col.selectbox("Tier", list(job_portals.TIERS), index=list(job_portals.TIERS).index(tier), format_func=job_portals.TIERS.get,
                                              key=f"portal_tier_{pid}", label_visibility="collapsed")
                if new_tier != tier:
                    job_portals.update_portal(pid, tier=new_tier)
                    st.rerun()
                if up_col.button("↑", key=f"portal_up_{pid}", disabled=index == 0, help="Move up"):
                    job_portals.move(pid, -1, SEARCH_CONFIG.get("platforms", []))
                    st.rerun()
                if down_col.button("↓", key=f"portal_down_{pid}", disabled=index == len(group) - 1, help="Move down"):
                    job_portals.move(pid, 1, SEARCH_CONFIG.get("platforms", []))
                    st.rerun()
                with more_col.popover("⋯", width="stretch"):
                    if portal.get("url"):
                        st.link_button("Open ↗", str(portal["url"]), width="stretch")
                    template = st.text_input("Search URL ({keyword}, {keyword_slug}, {location})", value=str(portal.get("search_template") or ""), key=f"portal_tpl_{pid}")
                    pattern = st.text_input("Job-link pattern (optional regex)", value=str(portal.get("link_pattern") or ""), key=f"portal_pat_{pid}")
                    notes = st.text_area("Notes", value=str(portal.get("notes") or ""), key=f"portal_notes_{pid}", height=70)
                    if st.button("Save", key=f"portal_save_{pid}"):
                        try:
                            job_portals.update_portal(pid, search_template=template, link_pattern=pattern, notes=notes)
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
                    if st.button("Delete portal" if portal.get("custom") else "Hide portal", key=f"portal_remove_{pid}"):
                        job_portals.remove_portal(pid)
                        st.rerun()
    with st.form("add_job_portal", clear_on_submit=True):
        st.markdown("**Add a job portal**")
        cols = st.columns([1.2, 1.8, 1])
        name = cols[0].text_input("Name", placeholder="e.g. Example Job Board")
        url = cols[1].text_input("Web address", placeholder="https://…")
        tier = cols[2].selectbox("Priority", [tier for tier in job_portals.TIERS if tier != "hidden"], format_func=job_portals.TIERS.get, index=1)
        template = st.text_input("Search URL template (optional)", placeholder="https://example.com/jobs?q={keyword}&where={location}",
                                 help="Run one search on the portal, copy the address and replace your search word with {keyword} (or {keyword_slug} for words-with-dashes) and the city with {location}.")
        pattern = st.text_input("Job-link pattern (optional)", placeholder=r"/job/\d+",
                                help="Only needed if “Import from a results page” does not find the postings automatically: a regular expression that matches links to single postings.")
        notes = st.text_input("Notes (optional)")
        if st.form_submit_button("Add portal", type="primary"):
            try:
                job_portals.add_portal(name, url, search_template=template, notes=notes, tier=tier, link_pattern=pattern)
                st.success(f"Added {name}.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))


def _portal_results_import(search_terms: list[str], region: str, portals: list[dict], keyword: str, location_filter: str = "") -> None:
    """Discover jobs: read a portal's search-results page (stellenanzeigen.de or any portal) and pick postings to save."""
    with st.expander("📥 Import from a portal's results page · stellenanzeigen.de and any other portal"):
        st.caption("Run a search on the portal, paste the address of the results page, and Hirondesk reads the postings on it from their structured job data "
                   "(the data Google for Jobs uses). It only reads public pages, respects each site's robots.txt and never signs in. "
                   "If a portal blocks this, open a posting and import its single URL instead.")
        choices = {portal["id"]: portal for portal in portals if portal.get("id") not in {"arbeitnow", "talentglade"}}
        default = "stellenanzeigen" if "stellenanzeigen" in choices else next(iter(choices), None)
        cols = st.columns([1.2, 2.6, 0.8])
        portal_id = cols[0].selectbox("Portal", list(choices), format_func=lambda value: choices[value]["name"], index=list(choices).index(default) if default else 0, key="portal_import_pick")
        portal = choices[portal_id]
        suggested = job_portals.search_url(portal, keyword, region, _platform_search_url, location=location_filter)
        results_url = cols[1].text_input("Results page address", value="" if suggested == portal.get("url") else suggested, key=f"portal_import_url_{portal_id}",
                                         placeholder="Paste the address of the portal's results page")
        limit = cols[2].number_input("Max", 1, 40, 10, key="portal_import_limit")
        if st.button("Read results page", key="portal_import_go", disabled=not results_url.strip()):
            with st.spinner(f"Reading {portal['name']}…"):
                try:
                    records, notes = portal_results_jobs(results_url, limit=int(limit), link_pattern=str(portal.get("link_pattern") or ""), portal=portal["name"])
                    for record in records:
                        record["matched_search_terms"] = [term for term in search_terms if _record_matches_search(record, term, region, location_filter)]
                    st.session_state["portal_import_results"] = records
                    st.session_state["portal_import_notes"] = notes
                    _log_event("Job search", source=portal["name"], query=results_url[:200], region=region, outcome="completed", result_count=len(records))
                except (SourceError, ValueError) as exc:
                    _log_event("Job search", source=portal["name"], query=results_url[:200], region=region, outcome="failed", detail=str(exc))
                    st.error(str(exc))
        records = st.session_state.get("portal_import_results", [])
        for note in st.session_state.get("portal_import_notes", [])[:5]:
            st.caption("• " + note)
        if records:
            evidence = load_candidate_evidence(PROJECT_ROOT)
            _render_match_overview(records, evidence)
            labels = {f"{item.get('title')} — {item.get('company')} ({item.get('location') or 'location not listed'})"
                      + (f" · matches {', '.join(item['matched_search_terms'][:3])}" if item.get("matched_search_terms") else "") + f" · {item.get('source_key', '')[-40:]}": item
                      for item in records}
            st.session_state["portal_import_selected"] = [label for label in st.session_state.get("portal_import_selected", []) if label in labels]
            web_pages.select_all_list_box(list(labels), "portal_import_selected", "portal_import_select_all", f"Select all {len(labels)} postings")
            chosen = st.multiselect("Postings to save", list(labels), key="portal_import_selected")
            if st.button("Save selected postings to shortlist", key="portal_import_save", disabled=not chosen, type="primary"):
                ids = _save_board_selection([labels[label] for label in chosen], "; ".join(search_terms), region)
                st.success(f"Saved {len(ids)} posting(s) to your shortlist.")
                st.session_state.pop("portal_import_results", None)
                st.rerun()


def _pipeline_tab(jobs: list[dict]) -> None:
    st.subheader("Application pipeline")
    st.caption("Filter your roles, select several, and move the batch to the next stage. Mark an application as submitted only from its record, with evidence.")
    query_col, status_col = st.columns([2, 1])
    query = query_col.text_input("Find a company or role", key="pipeline_query").casefold().strip()
    status_options = ["All"] + list(STATUSES)
    status_filter = status_col.selectbox("Stage", status_options, format_func=lambda value: "All stages" if value == "All" else STATUS_LABELS[value], key="pipeline_status")
    filtered = [job for job in jobs if (status_filter == "All" or job.get("status") == status_filter) and (not query or query in " ".join(str(job.get(field) or "") for field in ("company", "title", "location")).casefold())]
    st.write(f"Showing **{len(filtered)}** of {len(jobs)} saved roles")
    if not filtered:
        st.info("No saved jobs match these filters. Adjust the stage or search term.")
        return
    st.dataframe([{
        "#": job.get("id"),
        "Score": web_pages.score_of(SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords), job),
        "Stage": STATUS_LABELS.get(job.get("status"), job.get("status")),
        "Role": job.get("title", ""),
        "Company": job.get("company", ""),
        "Location": job.get("location", ""),
        "Work model": job.get("workplace_type", ""),
        "Last seen": job.get("last_seen_at", ""),
    } for job in filtered], hide_index=True, width="stretch")
    labels = {
        f"#{job['id']} · {job.get('title') or 'Untitled'} — {job.get('company') or 'Company not listed'} · {STATUS_LABELS.get(job.get('status'), job.get('status'))}": job
        for job in filtered
    }
    st.session_state["pipeline_selected_jobs"] = [label for label in st.session_state.get("pipeline_selected_jobs", []) if label in labels]
    web_pages.select_all_list_box(list(labels), "pipeline_selected_jobs", "select_all_pipeline_jobs_box", f"Select all {len(labels)} visible jobs")
    selected = st.multiselect("Select jobs for a batch status change", options=list(labels), key="pipeline_selected_jobs")
    selected_jobs = [labels[label] for label in selected]
    target_statuses = ["discovered", "reviewing", "shortlisted", "preparing", "ready_for_review", "closed", "rejected", "not_interested"]
    action_col, button_col = st.columns([2, 1])
    target = action_col.selectbox("Move selected jobs to", target_statuses, format_func=lambda value: STATUS_LABELS[value], key="pipeline_target_status")
    if button_col.button("Update selected jobs", type="primary", disabled=not selected_jobs, width="stretch"):
        connection = connect()
        try:
            with connection:
                for job in selected_jobs:
                    update_status(connection, int(job["id"]), target)
                log_activity(connection, "Batch status update", source="dashboard", outcome="completed", result_count=len(selected_jobs), detail=f"New stage: {STATUS_LABELS[target]}")
        finally:
            connection.close()
        st.success(f"Moved {len(selected_jobs)} role(s) to {STATUS_LABELS[target]}.")
        st.rerun()

    st.divider()
    st.markdown("### Review one application record")
    single_labels = {f"#{job['id']} · {job.get('title')} — {job.get('company')}": int(job["id"]) for job in filtered}
    if st.session_state.get("pipeline_open_job") not in single_labels:
        st.session_state.pop("pipeline_open_job", None)
    selected_label = st.selectbox("Open a saved role", list(single_labels), key="pipeline_open_job")
    job, sources = get_job_for_ui(single_labels[selected_label])
    if job is None:
        st.error("That job is no longer in the local inventory. Refresh the page.")
        return
    with st.container(border=True):
        st.markdown(f"### {job['title']} — {job['company']}")
        st.write(f"**Location:** {job['location'] or 'Not listed'} · **Work model:** {job['workplace_type'] or 'Not listed'}")
        if str(job.get("url") or "").strip():
            st.link_button("Open employer posting", job["url"])
        else:
            st.warning("Original posting URL unavailable. Attach a real employer link from Applications & insights before opening or syncing this record.")
        st.caption("Sources: " + (", ".join(item["source"] for item in sources) or "Manual"))
        if job["description_text"]:
            with st.expander("Full job description"):
                st.text(job["description_text"])
        with st.form(f"status_form_{job['id']}"):
            new_status = st.selectbox("Application stage", list(STATUSES), index=list(STATUSES).index(job["status"].strip()), format_func=lambda value: STATUS_LABELS[value])
            evidence_ref = st.text_input("Submission confirmation reference", value=job["submission_evidence"], help="Required to mark the application as submitted and verified.")
            saved = st.form_submit_button("Save application record")
        if saved:
            try:
                connection = connect()
                try:
                    with connection:
                        update_status(connection, int(job["id"]), new_status, evidence_ref)
                        log_activity(connection, "Application stage update", source="dashboard", outcome="completed", result_count=1, detail=f"Job #{job['id']} → {STATUS_LABELS[new_status]}")
                finally:
                    connection.close()
                st.success("Application record updated.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))


def _connections_tab() -> None:
    _page_hero(
        "Choose what connects · AI and optional services",
        "Connections",
        "Everything works on this computer without an account. Choose an AI provider only when you want an AI-assisted action.",
    )
    flash_message = st.session_state.pop("connections_flash_message", "")
    if flash_message:
        st.success(str(flash_message))
    st.info("Local job tracking, saved answers, and manual document preparation do not require accounts. The built-in CV importer accepts a Reactive Resume JSON export only, so an account may be needed to create that file. Apply now requires a Reactive Resume account, a read-only API key, and a Full access tracking key; Full access permits deletion in Reactive Resume, though Hirondesk does not use it to delete. Without those keys, the built-in Apply now runner is unavailable.")
    settings = _load_local_settings()

    ai_settings = load_ai_settings()
    provider_choices = {
        "AI off · manual workflows only": "manual",
        "OpenAI-compatible API or local model": "openai_compatible",
        "Claude Code account": "claude_code",
    }
    reverse_provider_choices = {value: key for key, value in provider_choices.items()}
    current_ai_provider = ai_settings["provider"]
    current_choice = reverse_provider_choices.get(current_ai_provider, next(iter(provider_choices)))
    with st.container(border=True):
        st.markdown("### AI provider")
        st.caption("If Claude Code is installed on this computer, Hirondesk uses it until you choose something else; otherwise AI starts off. Each AI task starts only when you choose it. Claude Code sends prompts to an AI service for processing; a remote OpenAI-compatible endpoint receives the selected prompt and text. Requests may include candidate facts, answers, or job text, and are not sent to Hirondesk servers.")
        with st.form("ai_provider_settings_form"):
            provider_choice = st.selectbox("Use AI", list(provider_choices), index=list(provider_choices).index(current_choice))
            selected_provider = provider_choices[provider_choice]
            provider_name = st.text_input(
                "Provider label",
                value=ai_settings.get("provider_name", "OpenAI-compatible service"),
                disabled=selected_provider != "openai_compatible",
            )
            base_url = st.text_input(
                "API base URL",
                value=ai_settings.get("base_url", "https://api.openai.com/v1"),
                disabled=selected_provider != "openai_compatible",
                help="Remote services require HTTPS. HTTP is accepted only for localhost/127.0.0.1/::1, such as a local Ollama or LM Studio server.",
            )
            model_name = st.text_input(
                "Model name",
                value=ai_settings.get("model", ""),
                disabled=selected_provider != "openai_compatible",
                help="Use a model name accepted by the selected endpoint.",
            )
            api_key = st.text_input(
                "API key (leave blank to keep the saved key)",
                type="password",
                value="",
                disabled=selected_provider != "openai_compatible",
            )
            vault_available, vault_reason = secure_store_status()
            storage_choices = {"OS credential vault": "keychain", "Local restricted-permission file (not encrypted)": "local_file"}
            default_storage = "keychain" if vault_available else "local_file"
            storage_choice = st.selectbox(
                "Where to store this API key",
                list(storage_choices),
                index=list(storage_choices.values()).index(default_storage),
                disabled=selected_provider != "openai_compatible",
            )
            save_ai = st.form_submit_button("Save AI settings", type="primary")
        if selected_provider == "openai_compatible":
            if provider_api_key("openai_compatible"):
                st.caption("An API key is saved locally in " + provider_key_source("openai_compatible") + ". The key is never displayed.")
            if not vault_available:
                st.caption(f"OS credential-vault status: {vault_reason}. You can still use the local restricted-permission file; it is not encrypted.")
            if is_local_ai_endpoint(base_url):
                st.caption("This is a local endpoint. Hirondesk will not add an API key unless you enter one.")
        if save_ai:
            try:
                save_ai_settings(selected_provider, provider_name=provider_name, base_url=base_url, model=model_name)
                if selected_provider == "openai_compatible" and api_key.strip():
                    save_provider_api_key("openai_compatible", api_key, storage=storage_choices[storage_choice])
                st.session_state["connections_flash_message"] = "AI settings saved on this computer. Hirondesk did not test the provider or send a prompt."
                st.rerun()
            except (ValueError, CredentialStoreError) as exc:
                st.error(str(exc))
        ready, status_message = provider_status(selected_provider)
        if selected_provider == "manual":
            st.info(status_message)
        elif ready:
            st.success(status_message)
        else:
            st.warning(status_message)
        if selected_provider == "openai_compatible":
            st.caption("Supported format: OpenAI-compatible Chat Completions. This includes OpenAI API and compatible gateways or local servers such as Ollama/LM Studio. A remote endpoint receives each prompt and may charge its own usage fees. A localhost endpoint needs no account or key; confirm its service is not forwarding requests elsewhere.")
            if st.button("Forget saved API key", key="forget_custom_ai_key", disabled=not provider_api_key("openai_compatible")):
                try:
                    forget_provider_api_key("openai_compatible")
                    st.success("Saved AI key removed from available local stores.")
                    st.rerun()
                except CredentialStoreError as exc:
                    st.error(str(exc))

    st.markdown("### Accounts you may choose to use")
    st.markdown(
        "- **Claude Code account:** only if Claude Code is your selected provider or you use its interactive drafting tools.\n"
        "- **AI API account and key:** only for a remote OpenAI-compatible provider. A local Ollama/LM Studio endpoint needs no account.\n"
        "- **Reactive Resume:** the CV importer accepts a Reactive Resume JSON export only, so an account may be needed to create that file. Built-in Apply now needs a read-only key and a Full access tracking key; the latter also permits deletion in Reactive Resume. Without those keys, local search and document preparation remain available, but Hirondesk's Apply now runner cannot start.\n"
        "- **LinkedIn:** only if you choose to download your own Experience/Skills archive; Hirondesk never signs in or fetches your profile.\n"
        "- **GitHub:** only if you choose to share a reviewed, question-only contribution with the community. Employer-site sign-ins are handled by you in the visible browser."
    )

    with st.container(border=True):
        st.markdown("### Claude Code account")
        st.write("When Claude Code is selected, structured AI tasks use a one-shot CLI request with tools disabled and session saving off. For tailored documents, Hirondesk can open the selected job’s private workspace in an interactive Terminal window, where Claude Code keeps its normal permission prompts. This optional setup is not required for other AI providers.")
        claude_account = settings.get("claude_code_account") if isinstance(settings.get("claude_code_account"), dict) else {}
        with st.form("claude_code_account_metadata"):
            claude_label = st.text_input(
                "Claude account label (optional)",
                value=str(claude_account.get("display_name") or ""),
                placeholder="e.g. Personal Claude subscription",
                key="claude_code_account_label",
            )
            claude_email = st.text_input(
                "Claude account email (optional)",
                value=str(claude_account.get("account_email") or ""),
                placeholder="name@example.com",
                key="claude_code_account_email",
            )
            save_claude_metadata = st.form_submit_button("Save Claude account label")
        if save_claude_metadata:
            settings["claude_code_account"] = {
                "display_name": claude_label.strip()[:120],
                "account_email": claude_email.strip()[:254],
            }
            _save_local_settings(settings)
            st.session_state["connections_flash_message"] = "Claude account label saved privately. This information does not sign in to Claude Code."
            st.rerun()
        executable = claude_code_path()
        if executable:
            # One status slot above the button: Refresh updates it instead of adding a second message.
            status_slot = st.container()
            refresh_status = st.button("Refresh Claude Code sign-in status", key="connections_refresh_claude_status")
            if selected_provider == "claude_code" or refresh_status:
                ready, status_message = claude_subscription_status(force=refresh_status)
                if ready:
                    status_slot.success(status_message)
                else:
                    status_slot.warning(status_message)
            else:
                status_slot.caption("Claude Code sign-in was not checked because another provider is selected. Claude Code is only needed for its optional interactive workspace and background draft-generation queue.")
            if st.button("Open Claude Code sign-in in Terminal", key="connections_open_claude_login", width="stretch"):
                try:
                    open_claude_login_terminal(database_path().parent)
                    st.success("Terminal opened. Complete sign-in in Claude Code; Hirondesk will not see or store the sign-in details.")
                except RuntimeError as exc:
                    st.error(str(exc))
        else:
            if selected_provider == "claude_code":
                st.warning("Claude Code CLI is not installed or is not on the dashboard’s PATH.")
            else:
                st.caption("Claude Code is not installed; it is optional unless you want its interactive workspace or background draft-generation queue.")
            st.link_button("Open Claude Code installation guide", "https://code.claude.com/docs/en/quickstart", width="stretch")
            st.caption("After installation, restart the dashboard and use the sign-in button. Claude Code account sign-in is separate from any API key.")
        st.caption("For tailored documents, choose a job in Application desk, create and review its brief, then explicitly allow Claude Code to open that one workspace.")

    with st.container(border=True):
        st.markdown("### What your selected AI provider does")
        st.markdown(
        "1. **Structured AI tasks:** job extraction, answer translation, drafting, and review use the provider selected above. Claude Code runs through its local CLI; an OpenAI-compatible service receives a direct request from Hirondesk; a localhost model endpoint can process the request on this computer.\n"
        "2. **Manual AI work:** create a job brief locally, then download it and upload it to any AI service or local model you choose. This upload happens outside Hirondesk; the brief can contain candidate facts, the posting, and approved answers.\n"
        "3. **AI off:** local profile, search, answer-library, and document review tools remain available, and you can prepare files manually. The interactive isolated job workspace and background multi-role draft generation queue currently require Claude Code."
        )


def _infrastructure_tab(jobs: list[dict]) -> None:
    _page_hero(
        "System health · everything runs on this computer",
        "Your workspace and connected services",
        "Check the local setup and the optional Reactive Resume tracker. Job records stay on this computer; only roles you select are sent to Reactive Resume.",
    )
    active_jobs = [job for job in jobs if not job.get("duplicate_of_job_id")]
    hidden_duplicates = [job for job in jobs if job.get("duplicate_of_job_id")]
    path = database_path()
    connection = connect()
    try:
        source_count = int(connection.execute("SELECT COUNT(*) FROM job_sources").fetchone()[0])
        event_count = int(connection.execute("SELECT COUNT(*) FROM activity_events").fetchone()[0])
    finally:
        connection.close()
    db_size = path.stat().st_size if path.exists() else 0
    profile_path = _candidate_profile_path()
    evidence = load_candidate_evidence(PROJECT_ROOT)
    rx_key_set = bool(os.environ.get("RXRESUME_API_KEY"))
    rx_write_key_set = bool(os.environ.get("RXRESUME_WRITE_API_KEY"))
    ai_ready, ai_message = provider_status()

    stages = st.columns(3)
    with stages[0]:
        with st.container(border=True):
            st.markdown("#### 1 · Local workspace")
            st.metric("Active postings", len(active_jobs))
            st.caption(f"Python {platform.python_version()} · {source_count} configured sources · {db_size / 1024:.0f} KB local store")
            st.success("Ready" if path.exists() and evidence.get("available") else "Review local setup")
    with stages[1]:
        with st.container(border=True):
            st.markdown("#### 2 · AI on this computer")
            st.markdown(f'<div class="autopilot-card-title">{html_lib.escape(provider_label())}</div>', unsafe_allow_html=True)
            st.caption(ai_message)
            if ai_ready:
                st.success("Ready")
            else:
                st.info("Optional · see Command center to set it up")
    with stages[2]:
        with st.container(border=True):
            st.markdown("#### 3 · Application tracker")
            rx_configured = rx_key_set and rx_write_key_set
            st.markdown(f'<div class="autopilot-card-title">{"Ready for Apply now" if rx_configured else "Optional · not configured"}</div>', unsafe_allow_html=True)
            st.caption("RxResume write access")
            st.caption("Read-only key: ready" if rx_key_set else "Read-only key: not configured")
            if rx_configured:
                st.success("Ready for Apply now and tracker updates")
            else:
                st.info("Reactive Resume keys are needed only for the built-in Apply now and tracker workflow.")

    with st.expander("Technical details and local data", expanded=False):
        st.dataframe([
        {"Component": "SQLite job store", "State": "Ready" if path.exists() else "Not created", "Details": f".application-autopilot/jobs.sqlite3 · {db_size / 1024:.1f} KB · {len(active_jobs)} active jobs · {len(hidden_duplicates)} hidden duplicates · {source_count} sources"},
        {"Component": "Candidate profile", "State": "Found" if profile_path.exists() else "Missing", "Details": "Matching phrases stay on this computer"},
        {"Component": "Python runtime", "State": platform.python_version(), "Details": "Local dashboard and source collectors"},
        {"Component": "Reactive Resume read key", "State": "Set" if rx_key_set else "Not set", "Details": "Needed for built-in Apply now; read-only resume inventory access"},
        {"Component": "Reactive Resume application key", "State": "Set" if rx_write_key_set else "Not set", "Details": "Full access; needed to create or update Apply now tracker entries"},
        {"Component": "Local activity history", "State": "Ready", "Details": f"{event_count} events stored in SQLite on this computer"},
        ], hide_index=True, width="stretch")
        st.caption("CV evidence and activity history stay on this computer. Only job records you explicitly select are sent to Reactive Resume.")

    if not (rx_key_set and rx_write_key_set):
        with st.expander("Set up Reactive Resume for Apply now (optional)"):
            st.markdown(
                "**1. Create both keys**  In Reactive Resume, open **Settings → Developer → API keys**. Create a **read-only** key and a **Full access** key named `Hirondesk job tracking`.\n\n"
                "**2. Store them locally**  Put the read-only key in the ignored `.env` file as `RXRESUME_API_KEY=…` and the Full access key as `RXRESUME_WRITE_API_KEY=…`. The `.env` file is plain text: keep it private, never commit it, and do not paste either key into chat or a public issue.\n\n"
                "**3. Restart Hirondesk**  The built-in Apply now and tracker workflow can then use Reactive Resume. Local search, answers, and document preparation work without these keys."
            )
            st.warning("The Full access key also permits deletion in Reactive Resume. Hirondesk uses it for tracker operations and does not use it to delete, but the key still has that permission.")

    st.markdown("### Sync progress")
    st.markdown('<div class="autopilot-section-note">Every role is saved on this computer. Select the roles you want to track in Reactive Resume; CV material and local activity stay here.</div>', unsafe_allow_html=True)
    rx_count = sum((job.get("integrations") or {}).get("rxresume", {}).get("state") in {"synced", "already_exists"} for job in active_jobs)
    queue_metrics = st.columns(2)
    for column, label, number, note in (
        (queue_metrics[0], "Local inventory", len(active_jobs), "Saved on this computer"),
        (queue_metrics[1], "In RxResume", rx_count, f"{max(0, len(active_jobs) - rx_count)} not tracked there yet"),
    ):
        with column:
            with st.container(border=True):
                st.metric(label, number)
                st.caption(note)
    if len(active_jobs):
        st.progress(min(1.0, rx_count / len(active_jobs)), text=f"{rx_count} of {len(active_jobs)} active roles in RxResume")
    if st.button("Select jobs missing from RxResume", key="infra_select_rx_missing"):
        _set_selection(
            [job for job in active_jobs if (job.get("integrations") or {}).get("rxresume", {}).get("state") not in {"synced", "already_exists"}],
            True,
        )
    web_pages.select_all_box([_selection_key(job) for job in active_jobs], "infra_select_all_box", f"Select all {len(active_jobs)} active roles")
    job_columns = st.columns(2, gap="large")
    for index, job in enumerate(active_jobs):
        with job_columns[index % 2]:
            _render_job_card(job, compact=True)
    _render_integration_actions(_selected_jobs(active_jobs), "infrastructure")
    _render_hidden_duplicate_list(hidden_duplicates, "infrastructure")
    st.markdown("### Recent operational events")
    activity = _load_activity(limit=8)
    if activity:
        for event in activity:
            with st.container(border=True):
                event_col, source_col, count_col = st.columns([3, 2, .8])
                event_col.markdown(f'**{html_lib.escape(str(event.get("action") or "Activity"))}**')
                event_col.caption(str(event.get("created_at") or ""))
                source_col.markdown(f'<span class="autopilot-chip">{html_lib.escape(str(event.get("outcome") or "recorded"))}</span>', unsafe_allow_html=True)
                source_col.caption(str(event.get("source") or "Local"))
                count_col.metric("Roles", int(event.get("result_count") or 0))
                if event.get("detail"):
                    st.caption(str(event["detail"]))
    else:
        st.caption("No searches, syncs, or service checks have been recorded yet.")


def _search_tab() -> None:
    st.subheader("Search your selected job platforms")
    st.caption("Choose a search term and location. Portal links open in a new tab; apply any additional filters on the site.")
    st.info("Python searches are available for Arbeitnow, public Greenhouse and Lever company boards, and HiringCafe. Other platforms remain one-click manual searches. Indeed scraping is disabled under its published terms.")

    left, right = st.columns([2, 1])
    options = _search_keywords()
    if "search_keywords" in st.session_state:
        valid_selected = [item for item in st.session_state["search_keywords"] if item in options]
        st.session_state["search_keywords"] = valid_selected or options[:1]
    if left.button("Select all configured keywords", key="select_all_search_keywords"):
        st.session_state["search_keywords"] = options
    selected_keywords = left.multiselect("Keywords to search", options=options, default=options[:1], key="search_keywords")
    custom_keyword = left.text_input("Add a custom keyword", placeholder="e.g. Project Manager")
    region_labels = {item["id"]: item["label"] for item in SEARCH_CONFIG.get("scopes", [])}
    region_ids = list(region_labels)
    chosen_region = right.selectbox(
        "Location and work arrangement",
        options=region_ids,
        format_func=lambda value: region_labels[value],
    )
    search_location = right.text_input(
        "City, region, or country",
        value=str(_load_local_settings().get("preferred_location") or ""),
        placeholder="e.g. Toronto, Canada",
        help="Used in search links and public-source requests when supported.",
    )
    location_required = chosen_region in {"local", "country"}
    if location_required and not search_location.strip():
        st.warning("Enter a city or country for this location scope before starting a search.")
    search_terms = list(selected_keywords)
    if custom_keyword.strip():
        search_terms.append(custom_keyword.strip())
    search_terms = list(dict.fromkeys(term for term in search_terms if term))
    if not search_terms:
        st.warning("Choose at least one configured keyword or enter a custom keyword to search.")
        return
    keyword = custom_keyword.strip() or search_terms[0]
    st.caption(f"{len(search_terms)} keyword(s) selected. Platform links use **{keyword}**; the API searches below use all selected keywords.")

    chosen_category = st.selectbox(
        "Optional platform group",
        options=["All platforms"] + [item["category"] for item in SEARCH_CONFIG.get("routing", [])],
    )
    scope = next(item for item in SEARCH_CONFIG["scopes"] if item["id"] == chosen_region)
    st.info(scope["instructions"])
    if chosen_region == "region_remote":
        st.info("Remote search results may still have country restrictions. Verify that each employer accepts applicants in your selected region.")

    ordered_portals = job_portals.all_portals(SEARCH_CONFIG["platforms"], include_hidden=False)
    if chosen_category == "All platforms":
        platforms = ordered_portals
    else:
        route = next(item for item in SEARCH_CONFIG["routing"] if item["category"] == chosen_category)
        platforms = [portal for portal in ordered_portals if portal["id"] in route["platforms"]]
    st.caption("In your priority order (⭐ Top first). Change the order and add portals in Settings → Job platforms.")
    for start in range(0, len(platforms), 2):
        row = st.columns(2)
        for slot, platform in enumerate(platforms[start:start + 2]):
            with row[slot]:
                with st.container(border=True):
                    st.markdown(f"**{html_lib.escape(platform['name'])}** <span class='autopilot-chip'>{job_portals.TIERS[platform['tier']]}</span>"
                                + (" <span class='autopilot-chip'>yours</span>" if platform.get("custom") else ""), unsafe_allow_html=True)
                    st.caption(platform.get("notes") or "Search portal")
                    url = job_portals.search_url(platform, keyword, chosen_region, _platform_search_url, location=search_location)
                    st.link_button(f"Open {platform['name']}", url, width="stretch")
    _portal_results_import(search_terms, chosen_region, ordered_portals, keyword, search_location)

    st.divider()
    st.markdown("### Search Arbeitnow with Python")
    st.caption("Search the public API feed on request. Python checks each selected keyword against the cached feed, removes duplicate listings, and saves only jobs you select.")
    arbeit_limit = st.slider("Maximum Arbeitnow results", min_value=1, max_value=50, value=20, key="arbeitnow_limit")
    if st.button("Search Arbeitnow", type="primary", key="search_arbeitnow", disabled=location_required and not search_location.strip()):
        st.session_state.pop("arbeitnow_results", None)
        st.session_state.pop("selected_arbeitnow_jobs", None)
        st.session_state.pop("arbeitnow_detail_job", None)
        try:
            merged: dict[str, dict] = {}
            for term in search_terms:
                for item in arbeitnow_search_jobs(term, region=chosen_region, limit=arbeit_limit, location=search_location):
                    slug = str(item.get("slug") or "")
                    if not slug:
                        continue
                    saved = merged.setdefault(slug, {**item, "matched_search_terms": []})
                    if term not in saved["matched_search_terms"]:
                        saved["matched_search_terms"].append(term)
                    if len(merged) >= arbeit_limit:
                        break
                if len(merged) >= arbeit_limit:
                    break
            found = list(merged.values())
            st.session_state["arbeitnow_results"] = found
            st.session_state["arbeitnow_query"] = "; ".join(search_terms)
            st.session_state["arbeitnow_region"] = chosen_region
            _log_event("Job search", source="Arbeitnow", query="; ".join(search_terms), region=chosen_region, outcome="completed", result_count=len(found))
        except (SourceError, ValueError) as exc:
            _log_event("Job search", source="Arbeitnow", query="; ".join(search_terms), region=chosen_region, outcome="failed", detail=str(exc))
            st.error(str(exc))

    arbeitnow_results = st.session_state.get("arbeitnow_results", [])
    evidence = load_candidate_evidence(PROJECT_ROOT)
    if arbeitnow_results:
        st.write(f"{len(arbeitnow_results)} result(s) for **{st.session_state.get('arbeitnow_query', keyword)}**")
        st.caption("Arbeitnow provides one public API page per search. Location and remote eligibility are best-effort filters; verify each posting before shortlisting.")
        arbeit_previews = [{
            "title": item.get("title", ""),
            "company": item.get("company_name", ""),
            "description_text": item.get("description", ""),
            "location": item.get("location", ""),
            "workplace_type": "remote" if item.get("remote") else "",
            "matched_search_terms": item.get("matched_search_terms", []),
        } for item in arbeitnow_results]
        _render_match_overview(arbeit_previews, evidence)
        arbeit_labels = {
            f"{item.get('title', 'Untitled')} — {item.get('company_name', 'Company not listed')} ({item.get('location') or 'location not listed'}) · {item.get('slug')}": item
            for item in arbeitnow_results
        }
        st.session_state["selected_arbeitnow_jobs"] = [label for label in st.session_state.get("selected_arbeitnow_jobs", []) if label in arbeit_labels]
        web_pages.select_all_list_box(list(arbeit_labels), "selected_arbeitnow_jobs", "select_all_arbeitnow_box", f"Select all {len(arbeit_labels)} Arbeitnow results")
        selected_arbeit_labels = st.multiselect(
            "Select any number of Arbeitnow jobs",
            options=list(arbeit_labels),
            key="selected_arbeitnow_jobs",
        )
        if selected_arbeit_labels:
            if st.session_state.get("arbeitnow_detail_job") not in selected_arbeit_labels:
                st.session_state.pop("arbeitnow_detail_job", None)
            detail_label = st.selectbox("Inspect one selected match", selected_arbeit_labels, key="arbeitnow_detail_job")
            item = arbeit_labels[detail_label]
            job_preview = {
                "title": item.get("title", ""),
                "description_text": item.get("description", ""),
                "location": item.get("location", ""),
                "workplace_type": "remote" if item.get("remote") else "",
                "matched_search_terms": item.get("matched_search_terms", []),
            }
            with st.container(border=True):
                st.markdown(f"### {item.get('title', 'Untitled')} — {item.get('company_name', '')}")
                if item.get("url"):
                    st.link_button("Review original posting", item["url"])
                _render_match_details(job_preview, evidence)
        st.markdown("Source: [Arbeitnow job board](https://www.arbeitnow.com/) · Results link to each original listing.")
        if st.button("Save selected jobs to shortlist", key="save_arbeitnow_selection", disabled=not selected_arbeit_labels):
            try:
                selected_items = [arbeit_labels[label] for label in selected_arbeit_labels]
                ids = _save_arbeitnow_selection(
                    selected_items,
                    st.session_state.get("arbeitnow_query", keyword),
                    st.session_state.get("arbeitnow_region", chosen_region),
                )
                st.success(f"Saved {len(ids)} job(s) to your shortlist.")
                st.rerun()
            except (SourceError, ValueError) as exc:
                st.error(str(exc))

    with st.expander("Search a Greenhouse, Lever or TalentGlade company board"):
        st.caption("Use the short name in the company's public careers URL: Greenhouse board token (boards.greenhouse.io/…), Lever site slug (jobs.lever.co/…) "
                   "or TalentGlade company (…​.talentglade.com). This search requests public job-board data and does not sign in.")
        saved_boards = _load_local_settings().get("company_boards", [])
        board_choices = ["Enter a board manually"] + [f"{item.get('company')} · {item.get('provider')} ({item.get('slug')})" for item in saved_boards]
        if st.session_state.get("search_saved_company_board") not in board_choices:
            st.session_state.pop("search_saved_company_board", None)
        chosen_board = st.selectbox("Saved company board", board_choices, key="search_saved_company_board")
        if chosen_board == "Enter a board manually":
            provider = st.selectbox("Board platform", list(BOARD_PROVIDERS), key="board_provider")
            col_a, col_b = st.columns(2)
            board_token = col_a.text_input("Board token / site slug", placeholder="e.g. acme", key="board_token")
            company_name = col_b.text_input("Company name (optional)", key="board_company")
        else:
            selected_board = saved_boards[board_choices.index(chosen_board) - 1]
            provider = selected_board["provider"]
            board_token = selected_board["slug"]
            company_name = selected_board.get("company", "")
            st.caption(f"Searching the saved {provider} board for {company_name}.")
        if st.button("Search company board", key="search_company_board", disabled=location_required and not search_location.strip()):
            st.session_state.pop("company_board_results", None)
            st.session_state.pop("selected_company_board_jobs", None)
            st.session_state.pop("company_board_detail_job", None)
            if not board_token.strip():
                st.error("Enter the board token, site slug or TalentGlade company first.")
            else:
                try:
                    fetch = BOARD_PROVIDERS.get(provider, greenhouse_jobs)
                    raw_records = fetch(board_token.strip(), company=company_name.strip() or None)
                    filtered_records = []
                    for row in raw_records:
                        matches = [term for term in search_terms if _record_matches_search(row, term, chosen_region, search_location)]
                        if matches:
                            filtered_records.append({**row, "matched_search_terms": matches})
                    st.session_state["company_board_results"] = filtered_records
                    st.session_state["company_board_query"] = "; ".join(search_terms)
                    st.session_state["company_board_region"] = chosen_region
                    st.session_state["company_board_provider"] = provider
                    _log_event("Job search", source=provider, query="; ".join(search_terms), region=chosen_region, outcome="completed", result_count=len(filtered_records))
                    st.success(f"Found {len(filtered_records)} matching listing(s) from {len(raw_records)} public board listing(s).")
                except (SourceError, ValueError) as exc:
                    _log_event("Job search", source=provider, query="; ".join(search_terms), region=chosen_region, outcome="failed", detail=str(exc))
                    st.error(str(exc))

        board_results = st.session_state.get("company_board_results", [])
        if board_results:
            _render_match_overview(board_results, evidence)
            board_labels = {
                f"{item.get('title', 'Untitled')} — {item.get('company', 'Company not listed')} ({item.get('location') or 'location not listed'}) · {item.get('source_key', '')}": item
                for item in board_results
            }
            st.session_state["selected_company_board_jobs"] = [label for label in st.session_state.get("selected_company_board_jobs", []) if label in board_labels]
            web_pages.select_all_list_box(list(board_labels), "selected_company_board_jobs", "select_all_company_board_box", f"Select all {len(board_labels)} company-board results")
            selected_board_labels = st.multiselect(
                "Select any number of company-board jobs",
                options=list(board_labels),
                key="selected_company_board_jobs",
            )
            if selected_board_labels:
                if st.session_state.get("company_board_detail_job") not in selected_board_labels:
                    st.session_state.pop("company_board_detail_job", None)
                detail_label = st.selectbox("Inspect one selected match", selected_board_labels, key="company_board_detail_job")
                detail_job = board_labels[detail_label]
                with st.container(border=True):
                    st.markdown(f"### {detail_job.get('title', 'Untitled')} — {detail_job.get('company', '')}")
                    if detail_job.get("url"):
                        st.link_button("Review original posting", detail_job["url"])
                    _render_match_details(detail_job, evidence)
            if st.button("Save selected board jobs to shortlist", key="save_company_board_selection", disabled=not selected_board_labels):
                ids = _save_board_selection(
                    [board_labels[label] for label in selected_board_labels],
                    st.session_state.get("company_board_query", "; ".join(search_terms)),
                    st.session_state.get("company_board_region", chosen_region),
                )
                _log_event("Job shortlist", source=str(st.session_state.get("company_board_provider", "Company board")), query=st.session_state.get("company_board_query", ""), region=chosen_region, outcome="completed", result_count=len(ids))
                st.success(f"Saved {len(ids)} job(s) to your shortlist.")
                st.rerun()

    st.divider()
    st.markdown("### Search HiringCafe now")
    st.caption("HiringCafe is searched one keyword per request. Results remain here until you choose a role to import.")
    hiringcafe_keyword = st.selectbox("HiringCafe keyword", search_terms, key="hiringcafe_query_picker")
    limit = st.slider("Maximum results", min_value=1, max_value=25, value=10)
    if st.button("Search HiringCafe", type="primary", disabled=location_required and not search_location.strip()):
        st.session_state.pop("hiringcafe_results", None)
        st.session_state.pop("selected_hiringcafe_job", None)
        try:
            results = hiringcafe_search_jobs(hiringcafe_keyword, limit=limit, region=chosen_region, location=search_location)
            st.session_state["hiringcafe_results"] = results
            st.session_state["hiringcafe_query"] = hiringcafe_keyword
            st.session_state["hiringcafe_region"] = chosen_region
            _log_event("Job search", source="HiringCafe", query=hiringcafe_keyword, region=chosen_region, outcome="completed", result_count=len(results))
        except (SourceError, ValueError) as exc:
            _log_event("Job search", source="HiringCafe", query=hiringcafe_keyword, region=chosen_region, outcome="failed", detail=str(exc))
            st.error(str(exc))

    results = st.session_state.get("hiringcafe_results", [])
    if results:
        st.write(f"{len(results)} result(s) for **{st.session_state.get('hiringcafe_query', hiringcafe_keyword)}**")
        hiringcafe_previews = [{
            "title": item.get("title", ""),
            "company": item.get("company", ""),
            "description_text": item.get("description_text", item.get("description", "")),
            "location": item.get("location", ""),
            "workplace_type": item.get("workplace_type", ""),
            "employment_type": item.get("employment_type", ""),
        } for item in results]
        _render_match_overview(hiringcafe_previews, evidence)
        choices = {
            f"{item.get('title', 'Untitled')} — {item.get('company', 'Company not listed')} ({item.get('location') or 'location not listed'}) · {item.get('id')}": item
            for item in results
        }
        selected_label = st.selectbox("Choose a listing for full details", options=list(choices), key="selected_hiringcafe_job")
        selected_item = choices[selected_label]
        if selected_item.get("url"):
            st.link_button("Review original posting", selected_item["url"])
        if st.button("Import this HiringCafe listing", key="import_hiringcafe_listing"):
            try:
                saved_id = _save_hiringcafe_job(
                    str(selected_item["id"]),
                    st.session_state.get("hiringcafe_query", keyword),
                    st.session_state.get("hiringcafe_region", chosen_region),
                )
                connection = connect()
                try:
                    with connection:
                        update_status(connection, saved_id, "shortlisted")
                finally:
                    connection.close()
                st.toast("Saved this job to your shortlist.")
                st.rerun()
            except (SourceError, ValueError) as exc:
                st.error(str(exc))

    with st.expander("Add a listing I found on another platform"):
        with st.form("manual_job_form"):
            company = st.text_input("Company")
            title = st.text_input("Job title")
            url = st.text_input("Job posting URL")
            location = st.text_input("Location", placeholder="City, country, or remote")
            submitted = st.form_submit_button("Save to local inventory")
        if submitted:
            try:
                saved_id = _save_manual_job(company, title, url, location)
                st.toast(f"Saved job #{saved_id} locally.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))


def _match_tab(jobs: list[dict]) -> None:
    st.subheader("Match and shortlist jobs")
    st.caption("Compare any saved jobs against phrases in your selected master CV, then move several into the shortlist together.")
    if not jobs:
        st.info("Save a few jobs from Search first. They will appear here for side-by-side review.")
        return
    evidence = load_candidate_evidence(PROJECT_ROOT)
    if evidence.get("available"):
        st.caption(f"Using local evidence from: {evidence.get('document_name', 'selected master CV')}")
        st.info("Matches combine exact phrases and curated aliases. Nearby words in the listing suggest required or preferred terms; inspect the posting before deciding. No fit percentage is calculated.")
    else:
        st.warning(evidence.get("reason", "Candidate evidence is unavailable; you can still manage your shortlist."))
    group = st.selectbox("Compare which jobs?", ["All saved", "Active pipeline", "Shortlisted and preparing", "Applied", "Closed"], key="match_job_group")
    group_statuses = {
        "All saved": set(STATUSES),
        "Active pipeline": {"discovered", "reviewing", "shortlisted", "preparing", "ready_for_review"},
        "Shortlisted and preparing": {"shortlisted", "preparing", "ready_for_review"},
        "Applied": {"submitted_verified", "submission_unknown", "screening", "interview", "offer"},
        "Closed": {"closed", "rejected", "not_interested"},
    }[group]
    visible_jobs = [job for job in jobs if job.get("status") in group_statuses]
    job_labels = {
        f"#{job['id']} · {job.get('title') or 'Untitled'} — {job.get('company') or 'Company not listed'} · {STATUS_LABELS.get(job.get('status'), job.get('status'))}": job
        for job in visible_jobs
    }
    st.session_state["match_saved_jobs"] = [label for label in st.session_state.get("match_saved_jobs", []) if label in job_labels]
    web_pages.select_all_list_box(list(job_labels), "match_saved_jobs", "select_all_match_jobs_box", f"Select all {len(job_labels)} saved jobs")
    selected_labels = st.multiselect("Select one or more saved jobs to compare", options=list(job_labels), key="match_saved_jobs")
    selected_jobs = [job_labels[label] for label in selected_labels]
    _render_match_overview(selected_jobs, evidence)
    if selected_jobs:
        selected_detail_labels = [
            f"#{job['id']} · {job.get('title') or 'Untitled'} — {job.get('company') or 'Company not listed'}"
            for job in selected_jobs
        ]
        if st.session_state.get("saved_job_detail") not in selected_detail_labels:
            st.session_state.pop("saved_job_detail", None)
        detail_label = st.selectbox("Inspect one selected job in detail", selected_detail_labels, key="saved_job_detail")
        selected_detail_job = next(job for job in selected_jobs if f"#{job['id']} · {job.get('title') or 'Untitled'} — {job.get('company') or 'Company not listed'}" == detail_label)
        with st.container(border=True):
            st.markdown(f"### {selected_detail_job.get('title')} — {selected_detail_job.get('company')}")
            st.write(f"**Location:** {selected_detail_job.get('location') or 'Not listed'} · **Status:** {STATUS_LABELS.get(selected_detail_job.get('status'), selected_detail_job.get('status'))}")
            if selected_detail_job.get("url"):
                st.link_button("Open original posting", selected_detail_job["url"])
            _render_match_details(selected_detail_job, evidence)
    already_shortlisted = all(job.get("status") == "shortlisted" for job in selected_jobs) if selected_jobs else True
    if st.button("Move selected jobs to shortlist", type="primary", disabled=not selected_jobs or already_shortlisted):
        connection = connect()
        try:
            with connection:
                for job in selected_jobs:
                    update_status(connection, job["id"], "shortlisted")
                log_activity(connection, "Jobs shortlisted from match review", source="dashboard", outcome="completed", result_count=len(selected_jobs))
        finally:
            connection.close()
        st.success(f"Moved {len(selected_jobs)} job(s) to your shortlist.")
        st.rerun()


def get_job_for_ui(job_id: int):
    connection = connect()
    try:
        return get_job(connection, job_id)
    finally:
        connection.close()


PIPELINE_LANES = (
    ("New & review", ("discovered", "reviewing")),
    ("Shortlisted", ("shortlisted",)),
    ("Preparing", ("preparing", "ready_for_review")),
    ("Applied", ("submitted_verified", "submission_unknown")),
    ("Hiring process", ("screening", "interview", "offer")),
    ("Saved in RxResume", ("rxresume_saved",)),
    ("Outcomes", ("rejected", "not_interested", "closed")),
)
NEXT_STATUS = {
    "discovered": "reviewing",
    "reviewing": "shortlisted",
    "shortlisted": "preparing",
    "preparing": "ready_for_review",
}
DIRECT_STAGE_ACTIONS = (
    ("Send to review", "reviewing"),
    ("Shortlist", "shortlisted"),
    ("Start preparing", "preparing"),
    ("Ready for review", "ready_for_review"),
    ("Close locally", "closed"),
    ("Mark rejected", "rejected"),
    ("Not interested", "not_interested"),
)


def _rejection_source_record(candidate: dict) -> dict:
    source = str(candidate.get("source") or "manual")
    if source == "arbeitnow":
        return arbeitnow_job_record(candidate)
    if source == "hiringcafe":
        return hiringcafe_job_record(candidate)
    record = dict(_preview_job(candidate))
    record["source"] = source
    record["source_key"] = str(candidate.get("source_key") or candidate.get("url") or "").strip()
    record["company"] = str(record.get("company") or record.get("company_name") or "").strip()
    record["title"] = str(record.get("title") or "").strip()
    record["url"] = str(record.get("url") or "").strip()
    if not record["source_key"] and record["url"]:
        record["source_key"] = canonicalize_url(record["url"])
    if not record["source"] or not record["source_key"] or not record["company"] or not record["title"] or not record["url"]:
        raise ValueError("This posting needs a company, role, and original posting URL before it can be stored as rejected.")
    record["source_payload"] = dict(record.get("source_payload") or {})
    return record


def _mark_jobs_rejected(jobs: list[dict]) -> dict[str, object]:
    """Keep rejection local and sync the matching tracker entry when configured."""
    saved: list[tuple[int, dict]] = []
    connection = connect()
    try:
        with connection:
            for candidate in jobs:
                job_id = int(candidate.get("id") or 0)
                if not job_id:
                    record = _rejection_source_record(candidate)
                    job_id, _ = upsert_job(connection, record)
                    extra_sources = candidate.get("autopilot_sources")
                    for extra in extra_sources[1:] if isinstance(extra_sources, list) else []:
                        if not isinstance(extra, dict) or not extra.get("source") or not extra.get("source_key"):
                            continue
                        upsert_job(connection, {
                            **record,
                            "source": str(extra["source"]),
                            "source_key": str(extra["source_key"]),
                            "source_payload": extra.get("source_payload") if isinstance(extra.get("source_payload"), dict) else {},
                        })
                updated = update_status(connection, job_id, "rejected")
                if updated:
                    log_activity(
                        connection,
                        "Position marked rejected",
                        source="dashboard",
                        outcome="completed",
                        result_count=1,
                        detail=f"Job #{job_id} · excluded from future discovery and application preparation",
                    )
                    saved.append((job_id, candidate))
    finally:
        connection.close()

    stored_jobs = {int(job["id"]): job for job in _load_jobs()}
    results: list[dict] = []
    for job_id, original_candidate in saved:
        candidate = stored_jobs.get(job_id, original_candidate)
        remote_id = str(((candidate.get("integrations") or {}).get("rxresume") or {}).get("external_id") or "").strip()
        try:
            client = RxResumeApplicationsClient.from_environment()
            remote_id, remote_state = client.reject_job(candidate, application_id=remote_id)
            detail = "Rejected in Reactive Resume as Closed · Not selected" if remote_state != "already_rejected" else "Already rejected in Reactive Resume · Closed · Not selected"
            state = "synced"
            error = ""
        except (RxResumeApplicationError, SourceError, ValueError) as exc:
            state = "failed"
            detail = str(exc)
            error = detail
        connection = connect()
        try:
            with connection:
                set_integration_sync(
                    connection,
                    "rxresume",
                    job_id,
                    state,
                    external_id=remote_id,
                    detail=detail,
                )
                if error:
                    log_activity(
                        connection,
                        "Reactive Resume rejection sync",
                        source="Reactive Resume API",
                        outcome="failed",
                        result_count=0,
                        detail=f"Job #{job_id} · {error}",
                    )
                else:
                    log_activity(
                        connection,
                        "Position rejected in Reactive Resume",
                        source="Reactive Resume API",
                        outcome="completed",
                        result_count=1,
                        detail=f"Job #{job_id} · {detail}",
                    )
        finally:
            connection.close()
        results.append({"job_id": job_id, "state": state, "detail": detail})
    return {
        "local_rejected": len(saved),
        "rxresume_synced": sum(item["state"] == "synced" for item in results),
        "rxresume_failed": sum(item["state"] == "failed" for item in results),
        "results": results,
    }


def _selection_key(job: dict, namespace: str = "saved") -> str:
    if namespace == "saved" and job.get("id"):
        return f"selected_job_{int(job['id'])}"
    identity = f"{job.get('source') or ''}|{job.get('source_key') or job.get('url') or job.get('id') or ''}"
    token = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:18]
    return f"{namespace}_selected_{token}"


def _stable_widget_key(prefix: str, identity: str) -> str:
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:14]
    return f"{prefix}_{digest}"


def _preview_job(job: dict) -> dict:
    source = str(job.get("source") or "")
    if source == "arbeitnow":
        return {
            "title": job.get("title", ""),
            "company": job.get("company_name", ""),
            "location": job.get("location", ""),
            "workplace_type": "Remote" if job.get("remote") else "",
            "employment_type": job.get("job_types", ""),
            "url": job.get("url", ""),
            "description_text": job.get("description", ""),
            "matched_search_terms": job.get("matched_search_terms", []),
        }
    if source == "hiringcafe":
        return {
            "title": job.get("title", ""),
            "company": job.get("company", ""),
            "location": job.get("location", ""),
            "workplace_type": job.get("workplaceType", ""),
            "employment_type": ", ".join(job.get("employmentTypes", [])) if isinstance(job.get("employmentTypes"), list) else "",
            "url": job.get("applyUrl") or job.get("url") or "",
            "description_text": job.get("description_text") or job.get("description") or "",
            "matched_search_terms": job.get("matched_search_terms", []),
        }
    return job


def _early_reapply_prompt(job: dict, namespace: str) -> None:
    """Applied less than six months ago: say so, and let you apply again anyway after you confirm."""
    latest_applied = str(job.get("latest_applied_on") or "")
    if not latest_applied:
        return
    if job.get("early_reapply_confirmed"):
        st.info(f"You confirmed applying again although you applied on {latest_applied}. Go ahead; record the new application when you have sent it.")
        return
    if job.get("reapplication_open"):
        return
    st.warning(f"You applied to this role on {latest_applied}. The usual waiting time for the same employer, title and location ends on "
               f"{job.get('reapply_after')}. Do you really want to apply again?")
    confirm_early = st.checkbox(f"Yes, I really want to apply again now, although I applied on {latest_applied}",
                                key=_stable_widget_key(f"{namespace}_early_reapply_ok", str(job["id"])))
    if st.button("Allow applying again", key=_stable_widget_key(f"{namespace}_early_reapply", str(job["id"])),
                 disabled=not confirm_early, type="primary",
                 help="Unlocks this role for one more application: Mark as applied, the Application desk and the Terminal run accept it."):
        connection = connect()
        try:
            with connection:
                allow_early_reapply(connection, int(job["id"]))
        finally:
            connection.close()
        st.toast("You can apply to this role again.")
        st.rerun()


def _job_visual_status(job: dict) -> dict | None:
    """Choose one accessible card tint. A star comes first (light orange), then recent application age, then duplication."""
    base = _job_visual_status_base(job)
    try:
        starred = bool(job.get("id")) and int(job["id"]) in web_pages._role_marks.starred_ids()
    except Exception:  # a damaged private file must never break the cards
        starred = False
    if starred:
        return {"tone": "orange", "symbol": "⭐", "label": "Starred" + (f" · {base['label']}" if base else "")}
    return base


def _job_visual_status_base(job: dict) -> dict | None:
    application_match = job.get("application_match") if isinstance(job.get("application_match"), dict) else {}
    history = job.get("application_history") if isinstance(job.get("application_history"), list) else []
    applied_dates = [
        parsed
        for item in history if isinstance(item, dict)
        if (parsed := _timestamp_date(item.get("applied_on") or item.get("appliedAt"))) is not None
    ]
    for field in ("latest_applied_on",):
        parsed = _timestamp_date(job.get(field))
        if parsed:
            applied_dates.append(parsed)
    if application_match.get("kind") == "applied":
        parsed = _timestamp_date(application_match.get("application_date") or application_match.get("appliedAt"))
        if parsed:
            applied_dates.append(parsed)

    today = date.today()
    latest_applied = max(applied_dates, default=None)
    if latest_applied and latest_applied <= today:
        if today < add_months(latest_applied, 2):
            return {"tone": "green", "symbol": "🟩", "label": f"Applied within 2 months · {latest_applied.isoformat()}"}
        if today < add_months(latest_applied, 6):
            return {"tone": "red", "symbol": "🟥", "label": f"Applied 2 to <6 months ago · {latest_applied.isoformat()}"}

    duplicate = bool(job.get("duplicate_of_job_id") or job.get("potential_duplicate_of")) or application_match.get("kind") == "possible_duplicate"
    if duplicate:
        return {"tone": "yellow", "symbol": "🟨", "label": "Possible duplicate · review before selecting"}

    current_status = str(job.get("status") or "").casefold()
    tracker_status = str(application_match.get("status") or "").casefold()
    terminal_or_applied_stages = {"applied", "interview", "offer", "rejected", "not_interested", "closed", "withdrawn", "hired"}
    if current_status in terminal_or_applied_stages or tracker_status in terminal_or_applied_stages:
        return None

    active_pipeline_stages = {"discovered", "reviewing", "shortlisted", "preparing", "ready_for_review", "rxresume_saved", "saved"}
    tracked_without_application = application_match.get("kind") == "tracked"
    if tracked_without_application or current_status in active_pipeline_stages:
        return {"tone": "blue", "symbol": "🟦", "label": "In pipeline · not applied"}
    return None


def _render_job_card(job: dict, evidence: dict | None = None, *, namespace: str = "saved", compact: bool = False, nested: bool = False) -> None:
    """One role card. ``nested=True`` when the card sits inside an expander (Pipeline sections): its own sections become popovers."""
    title = str(job.get("title") or "Untitled role")
    company = str(job.get("company") or job.get("company_name") or "Company not listed")
    location = str(job.get("location") or "Location not listed")
    key = _selection_key(job, namespace)
    preview = _preview_job(job)
    with st.container(border=True):
        check_col, body_col = st.columns([0.16, 4], vertical_alignment="top")
        application_match = job.get("application_match") or {}
        selection_locked = namespace in {"discovery", "public_url", "google_batch"} and bool(application_match.get("blocked"))
        check_col.checkbox("Select job", key=key, label_visibility="collapsed", disabled=selection_locked)
        with body_col:
            visual_status = _job_visual_status(job)
            if visual_status:
                st.markdown(
                    f'<span class="autopilot-card-tone-marker autopilot-card-tone-{visual_status["tone"]}" aria-hidden="true"></span>'
                    f'<span class="autopilot-card-tone-label autopilot-card-tone-{visual_status["tone"]}" role="img" aria-label="{html_lib.escape(visual_status["label"])}">{visual_status["symbol"]} {html_lib.escape(visual_status["label"])}</span>',
                    unsafe_allow_html=True,
                )
            st.markdown(f'<div class="autopilot-card-title">{html_lib.escape(title)}</div>', unsafe_allow_html=True)
            st.markdown(f'<div class="autopilot-card-meta">{html_lib.escape(company)} · {html_lib.escape(location)}</div>', unsafe_allow_html=True)
            badges = []
            if not str(job.get("url") or "").strip():
                badges.append("Original posting link unavailable")
            status = job.get("status")
            if status:
                badges.append(STATUS_LABELS.get(status, str(status)))
            if job.get("latest_applied_on"):
                if job.get("reapplication_open"):
                    badges.append(f"Reapply window open · applied {job['latest_applied_on']}")
                else:
                    badges.append(f"Applied · {job['latest_applied_on']}")
                    badges.append(f"Reapply after {job.get('reapply_after', '')}")
            if application_match:
                if application_match.get("kind") == "applied":
                    if application_match.get("active"):
                        badges.append(f"Active · {application_match.get('status', 'application')}")
                    elif application_match.get("date_unknown"):
                        badges.append("Previously applied · date unknown")
                    elif application_match.get("blocked"):
                        badges.append(f"Applied · reapply after {application_match.get('reapply_after', 'six months')}")
                    else:
                        badges.append(f"Reapply available · applied {application_match.get('application_date', '')}")
                elif application_match.get("kind") == "tracked":
                    badges.append(f"Already tracked · {application_match.get('source', 'RxResume')}")
                else:
                    badges.append("Possible repeat role")
            if job.get("duplicate_of_job_id"):
                badges.append("Hidden duplicate")
            elif job.get("potential_duplicate_of"):
                badges.append("Possible duplicate")
            source_names = job.get("source_names") or [job.get("source") or "Manual"]
            badges.extend(str(value) for value in source_names if value)
            rx_state = (job.get("integrations") or {}).get("rxresume", {}).get("state")
            if rx_state in {"synced", "already_exists"}:
                badges.append("RxResume saved")
            elif rx_state == "failed":
                badges.append("RxResume sync needs attention")
            st.markdown("".join(f'<span class="autopilot-chip">{html_lib.escape(item)}</span>' for item in dict.fromkeys(badges)), unsafe_allow_html=True)
            if not compact and str(job.get("status") or "discovered") not in {"rejected", "not_interested", "closed"}:
                try:
                    rank_ctx = SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords)
                    rank = web_pages.rank_for(rank_ctx, job)
                    integrity = web_pages.integrity_for(job)
                    signal_chips = [ui.pill(f"{rank['score']} · {rank['band']}", rank["tone"], "🎯"), web_pages.angle_pill(web_pages.angle_for(job))]
                    if job.get("id") and str(job.get("status") or "") in web_pages.READINESS_STATUSES:
                        readiness = web_pages.readiness_for(job)
                        if readiness["state"] != "none":
                            signal_chips.append(web_pages.readiness_pill(readiness))
                    if integrity["verdict"] in {"caution", "suspicious"}:
                        signal_chips.append(ui.pill(f"Integrity: {integrity['verdict']}", "red" if integrity["verdict"] == "suspicious" else "yellow", "🛡️"))
                    if rank["deadline_days"] is not None and rank["deadline_days"] >= 0:
                        signal_chips.append(ui.deadline_pill(rank["deadline_days"]))
                    signal_chips.extend(ui.pill(item, "red", "⛔") for item in rank["vetoes"][:2])
                    st.markdown("".join(signal_chips), unsafe_allow_html=True)
                except Exception:  # signals are advisory; never block the card
                    pass
            if job.get("id"):
                try:  # interview pills on every card, also compact and rejected ones
                    interview_pills = web_pages.mark_pills(job)
                    if interview_pills:
                        st.markdown(interview_pills, unsafe_allow_html=True)
                except Exception:  # a damaged private file must never break the card
                    pass
            if job.get("id") and namespace not in {"discovery", "public_url", "google_batch"}:
                web_pages.role_marks_bar(SimpleNamespace(move_jobs_to=_move_jobs_to), job, f"card_{namespace}")
            if application_match:
                if application_match.get("blocked"):
                    if application_match.get("kind") == "rejected":
                        st.warning("This position was marked rejected. Hirondesk keeps it in the outcomes history and blocks it from future discovery, matching, and application preparation.")
                    elif application_match.get("active"):
                        st.warning("Reactive Resume shows this role in an active hiring stage. It cannot be selected again until you close or resolve that application.")
                    elif application_match.get("date_unknown"):
                        st.warning("This role appears in your applications, but RxResume has no application date. It is held out of the pipeline until you review it.")
                    elif application_match.get("kind") == "applied" and application_match.get("within_window"):
                        st.warning(f"You applied to this role on {application_match.get('application_date')}. The usual waiting time ends on "
                                   f"{application_match.get('reapply_after')}. Do you really want to apply again?")
                        st.button("Yes, I want to apply again", key=f"reapply_ok_{key}", type="primary",
                                  on_click=_confirm_discovery_reapply, args=(job,),
                                  help="Unlocks this card: select it and add it to the pipeline, shortlist or Application desk as usual.")
                    else:
                        st.warning("This role is already in your tracker. It is shown for reference and cannot be selected from Discovery.")
                elif application_match.get("reapply_confirmed"):
                    st.info(f"You chose to apply again although you applied on {application_match.get('application_date')}. Select the card and add it as usual.")
                elif application_match.get("kind") == "applied":
                    st.success(f"The six-month reapplication window is open. Previous application: {application_match.get('application_date')}.")
                else:
                    st.info("This looks like a similar role already in your tracker. Review the existing card before adding another copy.")
            sync = (job.get("integrations") or {}).get("rxresume", {})
            if sync.get("state") == "failed" and sync.get("detail"):
                st.caption(f"RxResume sync: {sync['detail']}")

            if not str(job.get("url") or "").strip():
                st.warning("Historical tracker record only. The original employer posting URL was not included in Reactive Resume; attach a real link from Applications & insights before opening or syncing this role.")

            rx_sync = ((job.get("integrations") or {}).get("rxresume") or {})
            if status != "rejected":
                if st.button(
                    "Mark rejected",
                    key=_stable_widget_key(f"{namespace}_reject", str(job.get("id") or job.get("url") or title)),
                    help="Keep this outcome in Hirondesk and mark the matching Reactive Resume entry Not selected.",
                ):
                    try:
                        result = _mark_jobs_rejected([job])
                    except (SourceError, ValueError) as exc:
                        st.error(f"The role could not be stored as rejected: {exc}")
                    else:
                        if result["rxresume_failed"]:
                            st.warning(f"Marked rejected locally. Reactive Resume needs attention: {result['results'][0]['detail']}")
                        else:
                            st.success("Marked rejected in Hirondesk and Reactive Resume.")
                        st.rerun()
            elif rx_sync.get("state") == "failed":
                st.caption("Rejected locally · Reactive Resume update needs attention")
                if st.button(
                    "Retry Reactive Resume update",
                    key=_stable_widget_key(f"{namespace}_retry_rejection", str(job.get("id") or title)),
                ):
                    result = _mark_jobs_rejected([job])
                    if result["rxresume_failed"]:
                        st.error(result["results"][0]["detail"])
                    else:
                        st.success("Reactive Resume now records this as Closed · Not selected.")
                    st.rerun()

            if job.get("duplicate_of_job_id"):
                st.warning(f"This saved listing is hidden from active search as a duplicate of {job.get('duplicate_target_title') or 'another saved posting'} (job #{job['duplicate_of_job_id']}).")
                if st.button("Restore this posting", key=_stable_widget_key(f"{namespace}_restore_duplicate", str(job["id"])), width="stretch"):
                    connection = connect()
                    try:
                        with connection:
                            restore_job_duplicate(connection, int(job["id"]))
                    finally:
                        connection.close()
                    st.rerun()
            elif job.get("potential_duplicate_of"):
                candidate = job["potential_duplicate_of"]
                st.info(f"Possible repeat listing: {candidate['title']} at {candidate['company']}. Check the posting dates and team before hiding it.")
                if st.button("Hide this duplicate listing", key=_stable_widget_key(f"{namespace}_hide_duplicate", str(job["id"])), width="stretch"):
                    connection = connect()
                    try:
                        with connection:
                            mark_job_duplicate(connection, int(job["id"]), int(candidate["job_id"]))
                    finally:
                        connection.close()
                    st.session_state["_autopilot_deselect_duplicate_job"] = int(job["id"])
                    st.rerun()

            if namespace == "saved" and job.get("id") and not job.get("duplicate_of_job_id") and str(job.get("url") or "").strip():
                with (st.popover("Application history & six-month reapply window", width="stretch") if nested
                      else st.expander("Application history & six-month reapply window")):
                    latest_applied = str(job.get("latest_applied_on") or "")
                    if latest_applied and not job.get("reapplication_open") or job.get("early_reapply_confirmed"):
                        _early_reapply_prompt(job, namespace)
                    elif latest_applied:
                        st.success(f"The six-month reapplication window is open. Last application: {latest_applied}.")
                    if job.get("application_history"):
                        st.markdown("**Application record**")
                        for attempt in job["application_history"][:5]:
                            evidence_label = f" · Ref: {attempt['evidence_reference']}" if attempt.get("evidence_reference") else " · No confirmation reference"
                            st.caption(f"{attempt['applied_on']}{evidence_label}")
                            if attempt.get("notes"):
                                st.caption(str(attempt["notes"]))

                    application_button_label = "Record another application" if latest_applied else "Mark as applied"
                    can_record = not latest_applied or bool(job.get("reapplication_open"))
                    record_key = _stable_widget_key(f"{namespace}_application_form_open", str(job["id"]))
                    if not st.session_state.get(record_key):
                        if st.button(application_button_label, disabled=not can_record, key=_stable_widget_key(f"{namespace}_record_application", str(job["id"])), width="stretch"):
                            st.session_state[record_key] = True
                            st.rerun()
                    else:
                        with st.form(_stable_widget_key(f"{namespace}_record_application_form", str(job["id"]))):
                            applied_on = st.date_input("Application date", value=date.today(), max_value=date.today(), key=_stable_widget_key(f"{namespace}_applied_on", str(job["id"])))
                            evidence_ref = st.text_input("Confirmation reference (optional)", key=_stable_widget_key(f"{namespace}_application_reference", str(job["id"])), placeholder="Employer confirmation ID or email subject")
                            application_note = st.text_input("Private note (optional)", key=_stable_widget_key(f"{namespace}_application_note", str(job["id"])))
                            user_confirmed = st.checkbox("I submitted this application on the employer’s website", key=_stable_widget_key(f"{namespace}_application_confirmed", str(job["id"])))
                            save_application = st.form_submit_button("Confirm and save application")
                        if save_application:
                            reapply_after = str(job.get("reapply_after") or "")
                            if not user_confirmed:
                                st.error("Confirm that you submitted it on the employer’s website before saving.")
                            elif reapply_after and applied_on.isoformat() < reapply_after and not job.get("early_reapply_confirmed"):
                                st.error(f"This posting is within the six-month reapply window. The next eligible date is {reapply_after}.")
                            else:
                                connection = connect()
                                application_error = ""
                                try:
                                    with connection:
                                        saved = record_application(
                                            connection,
                                            int(job["id"]),
                                            applied_on.isoformat(),
                                            evidence_reference=evidence_ref,
                                            notes=application_note,
                                            confirmed=user_confirmed,
                                        )
                                except ValueError as exc:
                                    application_error = str(exc)
                                finally:
                                    connection.close()
                                if application_error:
                                    st.error(application_error)
                                else:
                                    st.session_state[record_key] = False
                                    st.session_state["_autopilot_reset_application_form"] = int(job["id"])
                                    if saved:
                                        st.success(f"Application history saved for {applied_on.isoformat()}.")
                                    else:
                                        st.info("An application with this date and reference is already recorded.")
                                    st.rerun()
                        if st.button("Cancel", key=_stable_widget_key(f"{namespace}_cancel_application", str(job["id"]))):
                            st.session_state[record_key] = False
                            st.rerun()
            if not compact:
                result = _match_summary(preview, evidence) if evidence else {}
                overlap = result.get("matched_search_terms", [])
                mentioned_skills = result.get("candidate_skills_mentioned", [])
                if overlap or mentioned_skills:
                    st.caption("CV evidence found: " + ", ".join(dict.fromkeys(overlap + mentioned_skills)))
                description = re.sub(r"\s+", " ", str(preview.get("description_text") or "")).strip()
                if description:
                    st.write(description[:420] + ("…" if len(description) > 420 else ""))
                if result.get("skill_requirements"):
                    with st.expander("Compare requirements"):
                        _render_match_details(preview, evidence or {})
            if str(preview.get("url") or "").startswith(("https://", "http://")):
                st.link_button("View original posting ↗", preview["url"], width="stretch")


def _render_hidden_duplicate_list(jobs: list[dict], namespace: str) -> None:
    if not jobs:
        return
    with st.expander(f"{len(jobs)} hidden duplicate posting(s) · restore if needed"):
        st.caption("Hidden postings remain in local history and can be restored. They are excluded from active counts, matching, and batch sync selection.")
        for job in jobs:
            with st.container(border=True):
                role_col, restore_col, delete_col = st.columns([4, 1.1, 1.3], vertical_alignment="center")
                role_col.markdown(f'<div class="autopilot-card-title">{html_lib.escape(str(job.get("title") or "Untitled role"))}</div>', unsafe_allow_html=True)
                role_col.markdown(f'<div class="autopilot-card-meta">{html_lib.escape(str(job.get("company") or "Company not listed"))} · {html_lib.escape(str(job.get("location") or "Location not listed"))}</div>', unsafe_allow_html=True)
                role_col.caption(f"Hidden as a duplicate of job #{job.get('duplicate_of_job_id')} · application history is retained")
                if restore_col.button("Restore", key=_stable_widget_key(f"{namespace}_restore_hidden_duplicate", str(job["id"])), width="stretch"):
                    connection = connect()
                    try:
                        with connection:
                            restore_job_duplicate(connection, int(job["id"]))
                    finally:
                        connection.close()
                    st.rerun()
                delete_confirm_key = _stable_widget_key(f"{namespace}_confirm_delete_hidden_duplicate", str(job["id"]))
                delete_confirm = delete_col.checkbox("Confirm", key=delete_confirm_key, help="Delete this local job and its local application history; remote RxResume records remain untouched.")
                if delete_col.button(
                    "Delete local",
                    key=_stable_widget_key(f"{namespace}_delete_hidden_duplicate", str(job["id"])),
                    disabled=not delete_confirm,
                    width="stretch",
                ):
                    connection = connect()
                    try:
                        with connection:
                            delete_jobs(connection, [int(job["id"])])
                    finally:
                        connection.close()
                    st.rerun()


def _selected_jobs(jobs: list[dict], *, namespace: str = "saved") -> list[dict]:
    return [job for job in jobs if st.session_state.get(_selection_key(job, namespace), False)]


def _set_selection(jobs: list[dict], selected: bool, namespace: str = "saved") -> None:
    for job in jobs:
        st.session_state[_selection_key(job, namespace)] = selected


APPLIED_STAGES = {"submitted_verified", "submission_unknown", "screening", "interview", "offer"}
PRE_APPLICATION_STAGES = {"discovered", "reviewing", "shortlisted", "preparing", "ready_for_review", "rxresume_saved"}


def _move_jobs_to(jobs: list[dict], target: str) -> int:
    """Batch stage change. Roles you already applied to are never pushed back to a pre-application stage
    (that would put them back into Apply now); move them on the role card if that is really wanted."""
    updated = 0
    kept_applied: list[str] = []
    connection = connect()
    try:
        with connection:
            for job in jobs:
                if target == "submitted_verified":
                    continue
                if job.get("status") == "rejected" and target != "rejected":
                    continue
                if job.get("status") in APPLIED_STAGES and target in PRE_APPLICATION_STAGES:
                    kept_applied.append(f"{job.get('title')} · {job.get('company')}")
                    continue
                updated += bool(update_status(connection, int(job["id"]), target))
            log_activity(
                connection,
                "Batch pipeline move",
                source="dashboard",
                outcome="completed",
                result_count=updated,
                detail=f"Stage: {STATUS_LABELS.get(target, target)}",
            )
    finally:
        connection.close()
    if kept_applied:
        st.session_state["stage_move_notice"] = (f"Kept {len(kept_applied)} role(s) you already applied to in their stage instead of moving them back to "
                                                 f"{STATUS_LABELS.get(target, target)}: " + "; ".join(kept_applied[:5]))
    return updated


def _advance_jobs(jobs: list[dict]) -> tuple[int, int]:
    advanced = 0
    held = 0
    connection = connect()
    try:
        with connection:
            for job in jobs:
                target = NEXT_STATUS.get(str(job.get("status") or ""))
                if not target:
                    held += 1
                    continue
                advanced += bool(update_status(connection, int(job["id"]), target))
            log_activity(
                connection,
                "Advance selected pipeline jobs",
                source="dashboard",
                outcome="completed",
                result_count=advanced,
                detail=f"{held} selected role(s) already at a human-review or terminal stage",
            )
    finally:
        connection.close()
    return advanced, held


def _render_integration_actions(selected_jobs: list[dict], namespace: str) -> None:
    if not selected_jobs:
        return
    selected_ids = [int(job["id"]) for job in selected_jobs]
    st.markdown(f"### {len(selected_jobs)} selected")
    clear_col, next_col, review_col = st.columns(3)
    if clear_col.button(
        "Clear selection",
        key=f"{namespace}_clear_selection",
        width="stretch",
        on_click=_set_selection,
        args=(selected_jobs, False),
    ):
        st.rerun()
    if next_col.button("Advance one step", key=f"{namespace}_advance_selection", width="stretch"):
        advanced, held = _advance_jobs(selected_jobs)
        st.success(f"Advanced {advanced} job(s)." + (f" {held} stayed where they were." if held else ""))
        st.rerun()
    if review_col.button("Send to Review", key=f"{namespace}_move_reviewing", width="stretch"):
        _move_jobs_to(selected_jobs, "reviewing")
        st.success(f"Moved {len(selected_jobs)} job(s) to {STATUS_LABELS['reviewing']}.")
        st.rerun()
    short_col, prep_col, ready_col = st.columns(3)
    for column, label, target in (
        (short_col, "Shortlist", "shortlisted"),
        (prep_col, "Start preparation", "preparing"),
        (ready_col, "Ready for review", "ready_for_review"),
    ):
        if column.button(label, key=f"{namespace}_move_{target}", width="stretch"):
            _move_jobs_to(selected_jobs, target)
            st.success(f"Moved {len(selected_jobs)} job(s) to {STATUS_LABELS[target]}.")
            st.rerun()

    if st.button(f"🅿️ Save {len(selected_jobs)} for later", key=f"{namespace}_save_for_later", width="stretch",
                 help="Takes them out of every working list without deciding; they wait under Discover jobs → Saved for later."):
        applied = [job for job in selected_jobs if job.get("status") in APPLIED_STAGES]
        keep = [int(job["id"]) for job in selected_jobs if job not in applied]
        added = saved_for_later.park(keep, reason=f"Batch · {namespace}")
        st.success(f"Saved {added} role(s) for later." + (f" {len(applied)} role(s) you already applied to stayed where they are." if applied else ""))
        st.rerun()
    rejected_col, uninterested_col = st.columns(2)
    if rejected_col.button("Mark selected as rejected", key=f"{namespace}_mark_rejected", width="stretch"):
        try:
            result = _mark_jobs_rejected(selected_jobs)
        except (SourceError, ValueError) as exc:
            st.error(f"Could not mark the selected roles as rejected: {exc}")
        else:
            st.success(
                f"Rejected locally: {result['local_rejected']} · Reactive Resume updated: {result['rxresume_synced']}"
                + (f" · Needs attention: {result['rxresume_failed']}" if result["rxresume_failed"] else "")
            )
            if result["rxresume_failed"]:
                with st.expander("Reactive Resume updates that need attention"):
                    for item in result["results"]:
                        if item["state"] == "failed":
                            st.warning(f"Job #{item['job_id']}: {item['detail']}")
        st.rerun()
    if uninterested_col.button("Mark selected as not interested", key=f"{namespace}_mark_not_interested", width="stretch"):
        _move_jobs_to(selected_jobs, "not_interested")
        st.success(f"Marked {len(selected_jobs)} role(s) as not interested in the local pipeline.")
        st.rerun()

    rx_col = st.container()
    missing_url_count = sum(not str(job.get("url") or "").strip() for job in selected_jobs)
    already_imported_in_rxresume = any(
        str(((job.get("integrations") or {}).get("rxresume") or {}).get("detail") or "").startswith("Imported from Reactive Resume")
        for job in selected_jobs
    )
    has_rx_write_key = bool(os.environ.get("RXRESUME_WRITE_API_KEY", "").strip())
    rx_confirm = rx_col.checkbox(
        f"Create or link {len(selected_jobs)} Saved entries in Reactive Resume",
        key=f"{namespace}_confirm_rxresume",
        disabled=not has_rx_write_key or bool(missing_url_count) or already_imported_in_rxresume,
    )
    if not has_rx_write_key:
        rx_col.info("Add a separate Full access key to local .env, then restart this dashboard. The integration only reads and creates Saved entries.")
    elif missing_url_count:
        rx_col.info("Attach a real employer posting link before syncing these records.")
    elif already_imported_in_rxresume:
        rx_col.info("These records already come from Reactive Resume. They are kept as imported history and will not be created again as new Saved entries.")
    if rx_col.button(
        "Sync selected jobs to RxResume",
        disabled=not has_rx_write_key or not rx_confirm or bool(missing_url_count) or already_imported_in_rxresume,
        key=f"{namespace}_sync_rxresume",
        width="stretch",
    ):
        try:
            result = sync_saved_jobs_to_rxresume(selected_jobs)
        except RxResumeApplicationError as exc:
            _log_event("Selected jobs synced to Reactive Resume", source="Reactive Resume API", outcome="failed", detail=str(exc))
            rx_col.error(str(exc))
            return
        connection = connect()
        try:
            with connection:
                for item in result["results"]:
                    local_state = "synced" if item["status"] == "created" else item["status"]
                    set_integration_sync(
                        connection,
                        "rxresume",
                        int(item["job_id"]),
                        local_state,
                        external_id=str(item.get("application_id") or ""),
                        detail=str(item.get("error") or ""),
                    )
                log_activity(
                    connection,
                    "Selected jobs synced to Reactive Resume",
                    source="Reactive Resume API",
                    outcome="failed" if result["failed"] else "completed",
                    result_count=result["created"] + result["already_exists"],
                    detail=f"{result['created']} created · {result['already_exists']} already present · {result['failed']} failed",
                )
        finally:
            connection.close()
        st.success(f"Reactive Resume: {result['created']} created, {result['already_exists']} already present, {result['failed']} failed.")
        if result["failed"]:
            with st.expander("Review unsuccessful entries"):
                for item in result["results"]:
                    if item["status"] == "failed":
                        st.warning(f"Job #{item['job_id']}: {item.get('error', 'Could not sync')}")
        st.rerun()

    if namespace in {"pipeline", "pipeline_history"}:
        with st.expander("Permanently delete selected local job records"):
            st.warning("This removes the selected postings and their local source and application history. It does not delete anything from Reactive Resume.")
            delete_confirm = st.checkbox(
                f"I understand this will delete {len(selected_jobs)} selected local record(s)",
                key=f"{namespace}_confirm_delete",
            )
            if st.button("Delete selected local records", disabled=not delete_confirm, key=f"{namespace}_delete_selected"):
                connection = connect()
                try:
                    with connection:
                        deleted = delete_jobs(connection, selected_ids)
                finally:
                    connection.close()
                for selected_job in selected_jobs:
                    st.session_state.pop(_selection_key(selected_job), None)
                st.success(f"Deleted {deleted} local job record(s).")
                st.rerun()


def _merge_scan_record(results: dict[str, dict], candidate: dict, terms: list[str]) -> None:
    preview = _preview_job(candidate)
    url = str(preview.get("url") or "")
    if not url:
        return
    if str(candidate.get("source") or "") == "englishjobs_de" and candidate.get("source_key"):
        key = f"englishjobs_de:{candidate['source_key']}"
    else:
        try:
            key = canonicalize_url(url)
        except ValueError:
            key = f"{candidate.get('source')}:{candidate.get('source_key') or candidate.get('id')}"
    if key not in results:
        item = dict(candidate)
        item["matched_search_terms"] = list(candidate.get("matched_search_terms") or terms)
        item["source_names"] = [str(candidate.get("source") or "")]
        item["autopilot_sources"] = [{
            "source": str(candidate.get("source") or ""),
            "source_key": str(candidate.get("source_key") or candidate.get("id") or url),
            "source_payload": candidate.get("source_payload") if isinstance(candidate.get("source_payload"), dict) else {},
        }]
        results[key] = item
        return
    existing = results[key]
    existing["matched_search_terms"] = list(dict.fromkeys(existing.get("matched_search_terms", []) + terms))
    source = str(candidate.get("source") or "")
    if source and source not in existing.get("source_names", []):
        existing["source_names"].append(source)
    new_source = {
        "source": source,
        "source_key": str(candidate.get("source_key") or candidate.get("id") or url),
        "source_payload": candidate.get("source_payload") if isinstance(candidate.get("source_payload"), dict) else {},
    }
    if new_source not in existing["autopilot_sources"]:
        existing["autopilot_sources"].append(new_source)


def _location_query_variants(places: list[dict], fallback: str = "") -> list[str]:
    if not places:
        return [fallback] if fallback else [""]
    variants: list[str] = []
    seen: set[str] = set()
    for place in places:
        for alias in place_aliases(place)[:4]:
            key = alias.casefold()
            if len(alias.strip()) >= 3 and key not in seen:
                seen.add(key)
                variants.append(alias)
    return variants or [fallback]


def _run_python_scan(
    search_terms: list[str],
    region: str,
    selected_sources: set[str],
    selected_boards: list[dict],
    selected_feeds: list[dict],
    location_filter: str = "",
    *,
    selected_places: list[dict] | None = None,
    radius_by_id: dict[str, int] | None = None,
    remote_places: list[dict] | None = None,
) -> list[dict]:
    merged: dict[str, dict] = {}
    failures: list[str] = []
    selected_places = selected_places or []
    radius_by_id = radius_by_id or {}
    remote_places = remote_places or []
    location_variants = _location_query_variants(selected_places, location_filter)
    # Remote jobs in the chosen countries: let the source pre-filter keep postings naming the country
    # in any of its languages ("Deutschland", "Germany"…); _record_matches_search decides precisely.
    for country in remote_places:
        location_variants += [alias for alias in place_aliases(country) if alias.casefold() not in {item.casefold() for item in location_variants}]
    location_query = "; ".join(item for item in location_variants if item)
    source_region = "region_remote" if selected_places and region == "worldwide_remote" else region
    if "Arbeitnow public API" in selected_sources:
        for term in search_terms:
            try:
                for item in arbeitnow_search_jobs(term, region=source_region, limit=25, location=location_query):
                    preview = _preview_job({**item, "source": "arbeitnow"})
                    if not _record_matches_search(
                        preview, term, region, location_filter,
                        selected_places=selected_places, radius_by_id=radius_by_id, remote_places=remote_places,
                    ):
                        continue
                    item["source"] = "arbeitnow"
                    item["source_key"] = str(item.get("slug") or "")
                    item["matched_search_terms"] = [term]
                    _merge_scan_record(merged, item, [term])
            except (SourceError, ValueError) as exc:
                failures.append(f"Arbeitnow · {term}: {exc}")
    for board in selected_boards if "Saved company boards" in selected_sources else []:
        provider = str(board.get("provider") or "")
        slug = str(board.get("slug") or "")
        try:
            fetch = BOARD_PROVIDERS.get(provider, greenhouse_jobs)
            records = fetch(slug, company=str(board.get("company") or slug))
            for record in records:
                matched = [term for term in search_terms if _record_matches_search(
                    record, term, region, location_filter,
                    selected_places=selected_places, radius_by_id=radius_by_id, remote_places=remote_places,
                )]
                if matched:
                    record["matched_search_terms"] = matched
                    _merge_scan_record(merged, record, matched)
        except (SourceError, ValueError) as exc:
            failures.append(f"{board.get('company') or slug}: {exc}")
    for feed in selected_feeds if "Configured public feeds" in selected_sources else []:
        try:
            feed_records = public_job_feed(str(feed.get("url") or ""), str(feed.get("name") or "Public job feed"))
            for record in feed_records:
                matches = [term for term in search_terms if _record_matches_search(
                    record, term, region, location_filter,
                    selected_places=selected_places, radius_by_id=radius_by_id, remote_places=remote_places,
                )]
                if matches:
                    record["matched_search_terms"] = matches
                    _merge_scan_record(merged, record, matches)
        except (SourceError, ValueError) as exc:
            failures.append(f"{feed.get('name') or 'Public feed'}: {exc}")
    if "HiringCafe read-only search" in selected_sources:
        for term in search_terms[:5]:
            try:
                hiringcafe_location = "; ".join(display_place(place) for place in [*selected_places, *remote_places]) or location_filter
                for item in hiringcafe_search_jobs(term, limit=15, region=source_region, location=hiringcafe_location):
                    preview = _preview_job({**item, "source": "hiringcafe"})
                    if _record_matches_search(
                        preview, term, region, location_filter,
                        selected_places=selected_places, radius_by_id=radius_by_id, remote_places=remote_places,
                    ):
                        item["source"] = "hiringcafe"
                        item["source_key"] = str(item.get("id") or "")
                        item["matched_search_terms"] = [term]
                        _merge_scan_record(merged, item, [term])
            except (SourceError, ValueError) as exc:
                failures.append(f"HiringCafe · {term}: {exc}")
    if "EnglishJobs.de public search" in selected_sources:
        selected_englishjobs_terms = search_terms[:12]
        for term in selected_englishjobs_terms:
            try:
                for item in englishjobs_search_jobs(term, region=region, limit=30):
                    preview = _preview_job(item)
                    if _record_matches_search(
                        preview, term, region, location_filter,
                        selected_places=selected_places, radius_by_id=radius_by_id, remote_places=remote_places,
                    ):
                        item["matched_search_terms"] = [term]
                        _merge_scan_record(merged, item, [term])
            except (SourceError, ValueError) as exc:
                failures.append(f"EnglishJobs.de · {term}: {exc}")
        if len(search_terms) > len(selected_englishjobs_terms):
            failures.append("EnglishJobs.de runs at most 12 selected phrases per scan. Run another scan with different phrases selected to cover the rest.")
    st.session_state["python_scan_failures"] = failures
    return list(merged.values())


def _rxresume_news_sync() -> dict:
    """Bring Reactive Resume into Hirondesk: import roles added there (e.g. on your phone) and apply stage changes."""
    from application_autopilot import tracker_pull

    news: dict = {"new": [], "rejected": [], "other": [], "unlinked": 0, "error": ""}
    snapshot = get_rxresume_application_snapshot(force_refresh=True)
    if snapshot.get("error"):
        error = str(snapshot["error"])
        if "HTTP 401" in error or "HTTP 403" in error:
            error = ("Reactive Resume did not accept your API key (it may have expired, been deleted, or lack access to Applications). "
                     "In Reactive Resume open Settings → Developer → API keys, create a new key, replace RXRESUME_API_KEY in the .env file "
                     "in the Hirondesk folder and restart Hirondesk. If reading still fails, also add a Full access key named "
                     "`Autopilot job tracking` as RXRESUME_WRITE_API_KEY: Hirondesk then uses it to read your Applications.")
        news["error"] = error
        return news
    data_dir = database_path().parent
    known_ids = imported_application_ids(data_dir)
    connection = connect()
    try:
        local_urls = {str(row[0]) for row in connection.execute("SELECT canonical_url FROM jobs")}
    finally:
        connection.close()
    to_import, brand_new = [], []
    for item in snapshot.get("applications", []):
        if str(item.get("id") or "") in known_ids:
            continue
        try:
            canonical = canonicalize_url(str(item.get("sourceUrl") or "").strip())
        except ValueError:
            news["unlinked"] += 1
            continue
        to_import.append(item)
        if canonical not in local_urls:
            brand_new.append(item)
    if to_import:
        import_linked_applications(to_import, data_dir)
    news["new"] = [{"title": str(item.get("role") or "Role not listed"), "company": str(item.get("company") or ""),
                    "stage": str(item.get("status") or "")} for item in brand_new]
    outcome = tracker_pull.pull()
    if not outcome.get("ok"):
        news["error"] = str(outcome.get("error") or "")
    for change in outcome.get("changes", []):
        target = news["rejected"] if str(change.get("change", "")).startswith("Rejected") else news["other"]
        target.append(change)
    _log_event("Synced with Reactive Resume", source="Reactive Resume", outcome="failed" if news["error"] else "completed",
               result_count=len(news["new"]) + len(news["rejected"]) + len(news["other"]))
    return news


def _rxresume_phone_sync_panel() -> None:
    """Discover jobs: one button that brings in what you changed in Reactive Resume (e.g. on your phone)."""
    with st.container(border=True):
        if not (os.environ.get("RXRESUME_API_KEY") or os.environ.get("RXRESUME_WRITE_API_KEY")):
            st.markdown("#### 📱 Sync with Reactive Resume")
            st.caption("Updated your applications on your phone? With a free Reactive Resume account you can mark new applications and "
                       "rejections on the go and bring them in here with one click. Set it up from the Command center.")
            st.link_button("Create a free Reactive Resume account", "https://rxresu.me")
            return
        title_col, button_col = st.columns([3, 1], vertical_alignment="center")
        title_col.markdown("#### 📱 Sync with Reactive Resume")
        title_col.caption("Brings in roles you added in Reactive Resume (for example on your phone) and the stages you changed there: "
                          "rejections, interviews, offers. Reads only; nothing in Reactive Resume is changed.")
        if button_col.button("🔄 Sync now", type="primary", key="discover_rx_sync", width="stretch"):
            with st.spinner("Reading Reactive Resume…"):
                st.session_state["discover_rx_news"] = _rxresume_news_sync()
            st.rerun()
        news = st.session_state.get("discover_rx_news")
        if not news:
            return
        if news["error"]:
            st.error("Sync did not finish: " + news["error"])
        if not (news["new"] or news["rejected"] or news["other"]) and not news["error"]:
            st.success("You are up to date. Nothing new in Reactive Resume since the last sync.")
        if news["new"]:
            st.markdown(f"**🆕 {len(news['new'])} new role(s) from Reactive Resume**")
            for item in news["new"]:
                st.markdown(f"- 🆕 **{html_lib.escape(item['title'])}** · {html_lib.escape(item['company'])}"
                            + (f" · {html_lib.escape(item['stage'])}" if item["stage"] else ""))
        if news["rejected"]:
            st.markdown(f"**🟥 {len(news['rejected'])} rejection(s)**")
            for item in news["rejected"]:
                st.markdown(f"- 🟥 **{html_lib.escape(str(item.get('title') or ''))}** · {html_lib.escape(str(item.get('company') or ''))}")
        if news["other"]:
            st.markdown(f"**🔄 {len(news['other'])} other update(s)**")
            for item in news["other"]:
                st.markdown(f"- {html_lib.escape(str(item.get('title') or ''))} · {html_lib.escape(str(item.get('company') or ''))}: "
                            f"{html_lib.escape(str(item.get('change') or ''))}")
        if news["unlinked"]:
            st.caption(f"{news['unlinked']} Reactive Resume entr(ies) have no posting link, so they were not imported automatically. "
                       "Add them from Applications & insights.")


def _save_places(place_values: list[str]) -> None:
    """Saved as IDs (or the name of a custom place); the first one also fills the older preferred_location."""
    places = resolve_selected_places(place_values)
    _save_setting_changes(
        selected_search_places=[
            str(place.get("id")) if str(place.get("kind")) != "custom" else str(place.get("name")) for place in places
        ],
        preferred_location=str(places[0].get("name") or "") if places else "",
    )


def _save_place_radius(place_id: str, radius_key: str) -> None:
    radii = _load_local_settings().get("place_radii_km", {})
    _save_setting_changes(place_radii_km={**radii, place_id: int(st.session_state.get(radius_key) or 0)})


def _apply_family_selection(previous_families: list[str], selected_families: list[str], old_terms: set[str]) -> None:
    """Add the titles of newly chosen families to the search phrases and drop those of families taken away.

    Saves on top of the latest settings file, and only when the user acted (on_change or a button), so an old
    tab reconnecting with old values can't undo choices made elsewhere.
    """
    settings = _load_local_settings()
    new_terms = set(family_terms(selected_families))
    saved_terms = settings.get("selected_search_phrases")
    if not isinstance(saved_terms, list):
        saved_terms = _search_keywords()
    selected_terms_casefold = {str(item).casefold() for item in saved_terms}
    selected_terms_casefold.update(item.casefold() for item in new_terms - old_terms)
    base_terms = {item.casefold() for item in [*_built_in_search_keywords(), *settings.get("custom_keywords", [])]}
    retained_family_terms = {item.casefold() for item in new_terms}
    for removed in old_terms - new_terms:
        if removed.casefold() not in base_terms and removed.casefold() not in retained_family_terms:
            selected_terms_casefold.discard(removed.casefold())
    settings["selected_role_families"] = list(selected_families)
    _save_local_settings(settings)  # _search_keywords() reads the families from the file
    phrases = [
        item for item in dict.fromkeys([*_search_keywords(), *family_terms(selected_families)])
        if item.casefold() in selected_terms_casefold
    ]
    _save_setting_changes(selected_search_phrases=phrases)
    for term in new_terms - old_terms:  # phrases a family just added show as ticked
        st.session_state[_stable_widget_key("scan_term", term.casefold())] = True


def _on_role_families_change() -> None:
    previous_families = list(_load_local_settings().get("selected_role_families", []))
    selected_families = list(st.session_state.get("discovery_role_families") or [])
    _apply_family_selection(previous_families, selected_families, set(family_terms(previous_families)))


def _role_families_editor(settings: dict) -> None:
    """Discover jobs: choose job families, write your own, and remove the ones you do not need."""
    from application_autopilot.search_preferences import add_custom_family, hidden_builtin_families, remove_family, restore_builtin_families

    families = load_role_families()
    family_by_id = {str(item["id"]): item for item in families}
    previous_families = [item for item in settings.get("selected_role_families", []) if item in family_by_id]
    label = f"👥 Job families · {len(previous_families)} in your search" if previous_families else "👥 Job families · pick the kinds of roles you want"
    with st.expander(label, expanded=False):
        st.caption("A **job family** is a group of job titles that describe the same kind of work, in several languages. "
                   "Pick one and all its titles are added to your search, so you don't have to type every variant yourself. "
                   "For example *Data Analytics* covers Data Analyst, Reporting Analyst, Datenanalyst and Analyste de données.")
        st.multiselect(  # saved by _on_role_families_change
            "Job families in my search",
            options=list(family_by_id),
            default=previous_families,
            format_func=lambda family_id: str(family_by_id[family_id].get("name") or family_id),
            key="discovery_role_families",
            on_change=_on_role_families_change,
            placeholder="Choose one or more job families",
        )
        st.markdown("**Your job families** · press ✕ to remove one")
        for family in families:
            family_id = str(family["id"])
            name_col, remove_col = st.columns([0.93, 0.07], vertical_alignment="center")
            name_col.markdown(
                f"**{html_lib.escape(str(family.get('name') or family_id))}**" + (" · *yours*" if family.get("custom") else "")
                + (f" — {html_lib.escape(str(family.get('description')))}" if family.get("description") else "")
                + f"<br><span class='autopilot-card-meta'>{html_lib.escape(', '.join(family.get('terms', [])[:14]))}"
                + (" …" if len(family.get("terms", [])) > 14 else "") + "</span>",
                unsafe_allow_html=True,
            )
            if remove_col.button("✕", key=f"family_remove_{family_id}", help=f"Remove {family.get('name')}"):
                old_terms = set(family_terms(previous_families))
                remove_family(family_id)
                st.session_state.pop("discovery_role_families", None)
                _apply_family_selection(previous_families, [item for item in previous_families if item != family_id], old_terms)
                st.rerun()
        hidden = hidden_builtin_families()
        if hidden and st.button(f"↩️ Bring back {len(hidden)} removed built-in famil{'y' if len(hidden) == 1 else 'ies'}", key="family_restore"):
            restore_builtin_families()
            st.rerun()
        st.markdown("**Create your own job family**")
        with st.form("family_create_form", clear_on_submit=True):
            name = st.text_input("Family name", placeholder="e.g. Product Management")
            titles = st.text_area("Job titles, one per line or separated by commas", height=90,
                                  placeholder="Product Manager, Product Owner\nProduktmanager")
            add = st.form_submit_button("Save family and add it to my search", type="primary")
        if add:
            try:
                family_id = add_custom_family(name, parse_question_phrasings(titles) or [item for item in titles.split(",")])
            except ValueError as exc:
                st.error(str(exc))
            else:
                old_terms = set(family_terms(previous_families))
                st.session_state.pop("discovery_role_families", None)
                _apply_family_selection(previous_families, [*previous_families, family_id], old_terms)
                st.rerun()


def _discovery_workspace_tab(rx_snapshot: dict, local_jobs: list[dict], later_entries: dict[str, dict] | None = None) -> None:
    st.markdown(
        '<div class="autopilot-hero"><div class="autopilot-kicker">Python job collection</div>'
        '<h1>Discover the roles worth your time</h1>'
        '<p>Search public job feeds, compare evidence, select job cards, then send them to your pipeline in one step.</p></div>',
        unsafe_allow_html=True,
    )
    st.caption("A public search sends the selected phrases and location to the source you choose. Searches run only when you start them.")
    _rxresume_phone_sync_panel()
    later_entries = saved_for_later.load() if later_entries is None else later_entries
    later_due = len(saved_for_later.due(later_entries))
    with st.expander(f"🅿️ Saved for later · {len(later_entries)} role(s)" + (f" · ⏰ {later_due} reminder(s) due" if later_due else ""),
                     expanded=bool(st.session_state.pop("open_saved_for_later", False))):
        _saved_for_later_tab(local_jobs, later_entries)
    settings = _load_local_settings()
    _role_families_editor(settings)
    settings = _load_local_settings()  # the job family callback may have just saved new families and phrases
    terms = _search_keywords()
    evidence = load_candidate_evidence(PROJECT_ROOT)
    skill_learning = _load_skill_learning()
    candidate_skill_terms = list(evidence.get("skills") or []) if evidence.get("available") else []
    candidate_skill_terms.extend(
        str(item.get("name") or "").strip()
        for item in skill_learning.get("custom_skills", [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    )
    candidate_skill_terms = list(dict.fromkeys(
        str(term).strip() for term in candidate_skill_terms if str(term).strip()
    ))
    boards = settings.get("company_boards", [])
    previous_scope = str(settings.get("preferred_scope") or "local")
    country_by_code = {str(place["country_code"]).upper(): place for place in country_places()}

    # Saved places (IDs, or free text for custom places). Kept in session state while the page is open.
    default_places = settings.get("selected_search_places")
    if not isinstance(default_places, list):
        legacy_location = str(settings.get("preferred_location") or "").strip()
        default_places = [legacy_location.split(",", 1)[0].strip()] if legacy_location else []
    if "discovery_place_values" not in st.session_state:
        st.session_state["discovery_place_values"] = [str(item) for item in default_places if str(item).strip()]
    selected_places = resolve_selected_places(st.session_state["discovery_place_values"])

    # 1. Countries: they only narrow the place suggestions; searching a whole country means adding it as a place.
    saved_countries = settings.get("search_countries")
    if not isinstance(saved_countries, list):
        saved_countries = sorted({str(place.get("country_code") or "").upper() for place in selected_places if place.get("country_code")})
    search_countries = st.multiselect(
        "I am looking for a job in the following countries only",
        options=list(country_by_code),
        default=[code for code in saved_countries if code in country_by_code],
        format_func=lambda code: place_label(country_by_code[code]),
        key="discovery_search_countries",
        on_change=lambda: _save_setting_changes(search_countries=list(st.session_state.get("discovery_search_countries") or [])),
        filter_mode="contains",
        select_all=False,  # Streamlit's "Select all / Select X matches" row: pressing Enter added every country
        placeholder="Choose one or more countries, e.g. Germany, Austria, France",
        help="Limits the place suggestions below to these countries. To search a whole country, also add it as a place.",
    )

    # 2. Places: type-ahead limited to the chosen countries, with translated names in the labels.
    radius_by_id = dict(settings.get("place_radii_km", {})) if isinstance(settings.get("place_radii_km"), dict) else {}
    place_values = list(st.session_state["discovery_place_values"])
    if search_countries:
        add_round = int(st.session_state.get("discovery_add_place_round", 0))
        already = {str(place.get("id") or "") for place in selected_places}
        new_place = st.selectbox(
            "Add a place",
            options=[value for value in place_options_for_countries(tuple(sorted(search_countries))) if value not in already],
            index=None,
            format_func=lambda value: place_label(get_place(value)),
            # "contains" keeps our order (countries, regions, then bigger cities); the default fuzzy
            # filter re-sorts by its own score and pushed Bavaria or Munich below small towns.
            filter_mode="contains",
            placeholder="Type a city, region or country, e.g. München, Bayern, Wien",
            key=f"discovery_add_place_{add_round}",
            disabled=len(selected_places) >= 10,
            help="Names in other languages are listed in brackets. Cities above 15,000 inhabitants, regions and countries; for a smaller town, choose a nearby city and set a radius. Up to 10 places.",
        )
        if new_place:
            st.session_state["discovery_place_values"] = place_values + [str(new_place)]
            st.session_state["discovery_add_place_round"] = add_round + 1
            _save_places(st.session_state["discovery_place_values"])
            st.rerun()
    else:
        st.info("Choose at least one country to add places.")

    # Selected places as chips: click one to change its radius or remove it.
    current_radius_by_id: dict[str, int] = {}
    if selected_places:
        chips = st.container(horizontal=True)
        for place in selected_places:
            place_id = str(place.get("id") or "")
            radius_key = _stable_widget_key("discovery_radius", place_id)
            if place.get("kind") == "city":
                try:
                    saved_radius = max(0, min(200, int(radius_by_id.get(place_id, 0) or 0)))
                except (TypeError, ValueError):
                    saved_radius = 0
                current_radius_by_id[place_id] = int(st.session_state.get(radius_key, saved_radius))
            with chips.popover(chip_label(place, current_radius_by_id.get(place_id, 0)), width="content"):
                st.caption(place_label(place))
                if place.get("kind") == "city":
                    st.number_input(
                        "Radius (km)", 0, 200, current_radius_by_id[place_id], step=5, key=radius_key,
                        on_change=_save_place_radius, args=(place_id, radius_key),
                        help="0 km matches the city name. A larger radius also matches recognised nearby towns.",
                    )
                if st.button("Remove", key=_stable_widget_key("discovery_remove_place", place_id)):
                    st.session_state["discovery_place_values"] = [
                        value for value in place_values
                        if str(get_place(value).get("id") or "") != place_id
                    ]
                    _save_places(st.session_state["discovery_place_values"])
                    st.rerun()

    # 3. Work mode (replaces "Location scope": the place itself says whether it is a city, region or country).
    work_modes = {
        "onsite": "On-site or hybrid in my places",
        "onsite_remote": "Also remote jobs in my countries",
        "remote_anywhere": "Remote only, from anywhere",
    }
    legacy_mode = {"region_remote": "onsite_remote", "worldwide_remote": "remote_anywhere"}.get(previous_scope, "onsite")
    saved_mode = str(settings.get("work_mode") or legacy_mode)
    work_mode = st.radio(
        "Work mode",
        list(work_modes),
        index=list(work_modes).index(saved_mode) if saved_mode in work_modes else 0,
        format_func=work_modes.get,
        horizontal=True,
        key="discovery_work_mode",
        on_change=lambda: _save_setting_changes(
            work_mode=st.session_state["discovery_work_mode"],
            preferred_scope="worldwide_remote" if st.session_state["discovery_work_mode"] == "remote_anywhere" else "local",
        ),
    )
    region = "worldwide_remote" if work_mode == "remote_anywhere" else "local"
    if work_mode == "remote_anywhere":
        selected_places = []  # "from anywhere" is not limited to the chosen places
    remote_places = [country_by_code[code] for code in search_countries if code in country_by_code] if work_mode == "onsite_remote" else []
    location_filter = "; ".join(display_place(place) for place in selected_places)

    needs_location = region == "local"
    if needs_location and not selected_places:
        st.warning("Add at least one city, region or country.")
    elif selected_places or work_mode == "remote_anywhere":
        summary = [chip_label(place, current_radius_by_id.get(str(place.get("id") or ""), 0)) for place in selected_places]
        if remote_places:
            summary.append("remote jobs in " + ", ".join(str(place.get("name")) for place in remote_places))
        if work_mode == "remote_anywhere":
            summary = ["remote jobs open to applicants anywhere"]
        st.caption("Searching: " + " · ".join(summary))
    snapshot_col, refresh_col = st.columns([4, 1], vertical_alignment="center")
    with snapshot_col:
        if rx_snapshot.get("fetched_at"):
            snapshot_col.caption(f"RxResume duplicate check · {len(rx_snapshot.get('applications', []))} tracker entries · last refreshed {rx_snapshot['fetched_at']}")
        if rx_snapshot.get("error"):
            prefix = "Using the last saved RxResume snapshot; the latest read failed. " if rx_snapshot.get("fetched_at") else "RxResume duplicate checking is unavailable. "
            snapshot_col.warning(prefix + str(rx_snapshot["error"]))
        elif not rx_snapshot.get("fetched_at"):
            snapshot_col.caption("Connect RxResume to compare new search results with your application history.")
    if refresh_col.button("Refresh tracker", key="discovery_refresh_rxresume"):
        with st.spinner("Reading your Reactive Resume Applications list…"):
            get_rxresume_application_snapshot(force_refresh=True)
        st.rerun()

    term_keys = [_stable_widget_key("scan_term", term.casefold()) for term in terms]
    saved_search_phrases = settings.get("selected_search_phrases")
    saved_phrase_set = {str(item).casefold() for item in saved_search_phrases} if isinstance(saved_search_phrases, list) else None
    for key, term in zip(term_keys, terms):
        st.session_state.setdefault(key, saved_phrase_set is None or term.casefold() in saved_phrase_set)
    def save_phrases() -> None:
        _save_setting_changes(selected_search_phrases=[term for key, term in zip(term_keys, terms) if st.session_state.get(key, True)])

    def set_all_phrases(value: bool) -> None:
        for key in term_keys:
            st.session_state[key] = value
        save_phrases()

    with st.expander(f"Choose search phrases · {len(terms)} configured", expanded=False):
        select_all_col, clear_all_col = st.columns(2)
        select_all_col.button("Select all phrases", key="scan_select_all_terms", on_click=set_all_phrases, args=(True,))
        clear_all_col.button("Clear phrases", key="scan_clear_terms", on_click=set_all_phrases, args=(False,))
        term_columns = st.columns(3)
        for index, term in enumerate(terms):
            term_columns[index % 3].checkbox(term, key=term_keys[index], on_change=save_phrases)
    selected_terms = [term for index, term in enumerate(terms) if st.session_state.get(term_keys[index], True)]

    if candidate_skill_terms:
        with st.expander(f"Search by skills and software from your CV · {len(candidate_skill_terms)} available", expanded=False):
            st.caption("These are skill phrases found in your selected master CV, plus skills you added to the learning watchlist. Select the tools or skills to search for in job descriptions.")
            skill_term_keys = [_stable_widget_key("scan_profile_skill", term.casefold()) for term in candidate_skill_terms]
            saved_skills = settings.get("selected_search_skills")
            saved_skill_set = {str(item).casefold() for item in saved_skills} if isinstance(saved_skills, list) else set()
            for key, term in zip(skill_term_keys, candidate_skill_terms):
                st.session_state.setdefault(key, term.casefold() in saved_skill_set)
            def save_skills() -> None:
                _save_setting_changes(selected_search_skills=[
                    term for key, term in zip(skill_term_keys, candidate_skill_terms) if st.session_state.get(key, False)
                ])

            def set_all_skills(value: bool) -> None:
                for key in skill_term_keys:
                    st.session_state[key] = value
                save_skills()

            skill_all_col, skill_clear_col = st.columns(2)
            skill_all_col.button("Select all CV skills", key="scan_select_all_cv_skills", on_click=set_all_skills, args=(True,))
            skill_clear_col.button("Clear CV skills", key="scan_clear_cv_skills", on_click=set_all_skills, args=(False,))
            skill_columns = st.columns(3)
            for index, term in enumerate(candidate_skill_terms):
                skill_columns[index % 3].checkbox(term, key=skill_term_keys[index], on_change=save_skills)
            selected_skills = [term for index, term in enumerate(candidate_skill_terms) if st.session_state.get(skill_term_keys[index], False)]
            selected_terms.extend(selected_skills)
    selected_terms = list(dict.fromkeys(term for term in selected_terms if term.strip()))

    scope_query = {
        "local": f"jobs in {location_filter}" if location_filter else "jobs in your selected location",
        "country": f"jobs in {location_filter}" if location_filter else "jobs in your selected country",
        "region_remote": f"remote jobs in {location_filter}" if location_filter else "remote jobs in your region",
        "worldwide_remote": "fully remote jobs worldwide",
    }.get(region, "jobs")
    google_query_terms = selected_terms[:8]
    google_terms = " OR ".join(f'"{term}"' for term in google_query_terms)
    google_query = f"({google_terms}) {scope_query}" if google_terms else scope_query
    google_url = "https://www.google.com/search?" + urlencode({"q": google_query})
    google_col, google_note = st.columns([1.2, 3], vertical_alignment="center")
    google_col.link_button("Search Google for selected phrases ↗", google_url, width="stretch")
    google_note.caption("Opening this link sends up to 8 selected phrases and the location scope to Google. Use the results to find employer pages, then paste original employer URLs below. Python checks public access; if you choose AI scrape, the selected AI provider extracts job details into selectable cards.")
    with st.expander("About Google Cloud Talent Solution"):
        st.caption("Cloud Talent Solution searches jobs that an organization has already added to its own Google Cloud index. It is not a public API for all jobs shown by Google Search. This workspace uses Google Search as a discovery handoff, then Python reads selected employer posting URLs and your selected AI provider can extract fields after you consent.")

    st.markdown("### Python sources")
    feeds = settings.get("feed_sources", [])
    source_cols = st.columns(5)
    chosen_sources: set[str] = set()
    source_key_defaults = {
        "scan_source_arbeitnow": True,
        "scan_source_boards": bool(boards),
        "scan_source_feeds": False,
        "scan_source_hiringcafe": False,
        "scan_source_englishjobs": False,
    }
    saved_sources = settings.get("selected_search_sources")
    if isinstance(saved_sources, list):
        saved_sources = {str(item) for item in saved_sources}
        source_key_defaults = {key: key in saved_sources for key in source_key_defaults}
    for key, default in source_key_defaults.items():
        st.session_state.setdefault(key, default)

    def save_sources() -> None:
        _save_setting_changes(selected_search_sources=[key for key in source_key_defaults if bool(st.session_state.get(key))])

    if source_cols[0].checkbox("Arbeitnow public API", key="scan_source_arbeitnow", on_change=save_sources):
        chosen_sources.add("Arbeitnow public API")
    if source_cols[1].checkbox("Saved company boards", key="scan_source_boards", disabled=not boards, on_change=save_sources):
        chosen_sources.add("Saved company boards")
    if source_cols[2].checkbox("Configured public feeds", key="scan_source_feeds", disabled=not feeds, on_change=save_sources):
        chosen_sources.add("Configured public feeds")
    if source_cols[3].checkbox("HiringCafe read-only search", key="scan_source_hiringcafe", on_change=save_sources):
        chosen_sources.add("HiringCafe read-only search")
    if source_cols[4].checkbox("EnglishJobs.de (market-specific)", key="scan_source_englishjobs", on_change=save_sources):
        chosen_sources.add("EnglishJobs.de public search")
    if chosen_sources:
        st.caption("Sources: " + " · ".join(sorted(chosen_sources)))
    if boards and "Saved company boards" in chosen_sources:
        board_cols = st.columns(min(4, len(boards)))
        selected_boards = []
        for index, board in enumerate(boards):
            label = f"{board.get('company')} · {board.get('provider')}"
            board_key = _stable_widget_key("scan_board", f"{board.get('provider')}|{board.get('slug')}")
            st.session_state.setdefault(board_key, True)
            if board_cols[index % len(board_cols)].checkbox(label, key=board_key):
                selected_boards.append(board)
    else:
        selected_boards = []
    if feeds and "Configured public feeds" in chosen_sources:
        feed_columns = st.columns(min(4, len(feeds)))
        selected_feeds = []
        for index, feed in enumerate(feeds):
            label = str(feed.get("name") or f"Feed {index + 1}")
            feed_key = _stable_widget_key("scan_feed", str(feed.get("url") or label).casefold())
            st.session_state.setdefault(feed_key, True)
            if feed_columns[index % len(feed_columns)].checkbox(label, key=feed_key):
                selected_feeds.append(feed)
    else:
        selected_feeds = []
    if "HiringCafe read-only search" in chosen_sources:
        st.caption("HiringCafe allows one Python search per selected phrase; this scan caps it at 5 phrases.")
    if "EnglishJobs.de public search" in chosen_sources:
        st.caption("EnglishJobs.de covers Germany only; remote-tag results are Germany listings, not a full Europe/worldwide search. Its automatic filtering can be noisy, so review the employer page. It reads up to 12 selected phrases per scan (30 cards per phrase); click-through links open in your browser and are not fetched by Hirondesk.")

    scan_col, scan_help = st.columns([1, 3], vertical_alignment="center")
    if scan_col.button("Run Python scan", type="primary", disabled=not selected_terms or not chosen_sources or (needs_location and not selected_places), width="stretch"):
        st.session_state["python_scan_results"] = _run_python_scan(
            selected_terms, region, chosen_sources, selected_boards, selected_feeds, location_filter,
            selected_places=selected_places, radius_by_id=current_radius_by_id, remote_places=remote_places,
        )
        st.session_state["python_scan_query"] = ", ".join(selected_terms[:12])
        _log_event(
            "Python job scan",
            source=", ".join(sorted(chosen_sources)),
            query=", ".join(selected_terms),
            region=region,
            outcome="completed",
            result_count=len(st.session_state["python_scan_results"]),
        )
        st.rerun()
    scan_help.caption("Runs only when you press the button. Public APIs and configured company boards are queried by Python; job listings stay local until you choose a destination.")

    results = st.session_state.get("python_scan_results", [])
    failures = st.session_state.get("python_scan_failures", [])
    if failures:
        with st.expander(f"{len(failures)} source warning(s)"):
            for failure in failures:
                st.warning(failure)
    excluded_terms = load_ranking_preferences().get("excluded_job_types", [])
    excluded_results = [item for item in results if excluded_title_hits(str(item.get("title") or ""), excluded_terms)]
    if excluded_results:
        excluded_counts = list(dict.fromkeys(
            phrase for item in excluded_results
            for phrase in excluded_title_hits(str(item.get("title") or ""), excluded_terms)
        ))
        show_excluded = st.checkbox(
            f"Show {len(excluded_results)} roles matching excluded job types",
            value=False,
            key="discovery_show_excluded_job_types",
            help="Excluded roles are normally hidden in Discover jobs and are marked vetoed in Rank & shortlist.",
        )
        if show_excluded:
            st.info("Showing roles with excluded title terms: " + ", ".join(excluded_counts))
        else:
            st.info(f"{len(excluded_results)} role(s) hidden by title exclusions: " + ", ".join(excluded_counts))
            results = [item for item in results if item not in excluded_results]
    if results:
        st.markdown(f"### {len(results)} unique job posting(s)")
        st.caption("Duplicates are merged by posting URL, while their search phrases and source boards are retained.")
        _annotate_discovery_applications(results, rx_snapshot.get("applications", []), local_jobs)
        hide_previous = st.checkbox(
            "Hide roles already tracked or applied to",
            value=True,
            key="discovery_hide_previous_applications",
            help="Previously tracked and recent applications are hidden by default. An exact rejected posting stays blocked; a role with a previous application can become eligible six months later when its date is known.",
        )
        previously_tracked = [item for item in results if (item.get("application_match") or {}).get("hide_by_default")]
        visible_results = [
            item for item in results
            if not hide_previous or not (item.get("application_match") or {}).get("hide_by_default")
        ]
        if previously_tracked:
            st.info(f"{len(previously_tracked)} previously tracked or applied posting(s) {'hidden' if hide_previous else 'shown'} in this search. Rejected exact postings stay blocked; submitted roles may become eligible after six months.")
        if not visible_results:
            st.info("All results are already tracked, already applied to, rejected, or awaiting the six-month reapplication date. Turn off the filter above to review them.")
        visible_results = web_pages.sort_by_score(SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords), visible_results)
        web_pages.select_all_box([_selection_key(item, "discovery") for item in visible_results if not (item.get("application_match") or {}).get("blocked")],
                                 "discovery_select_all_box", "Select all selectable results")
        for item in visible_results:
            _render_job_card(item, evidence, namespace="discovery")
        selected = [
            item for item in _selected_jobs(visible_results, namespace="discovery")
            if not (item.get("application_match") or {}).get("blocked")
        ]
        if selected:
            action_cols = st.columns([1, 1, 1.1, 1.3])
            if action_cols[2].button(f"🅿️ Save {len(selected)} for later", key="scan_save_for_later",
                                     help="Keeps these postings in your local database but out of this overview and out of the pipeline. "
                                          "Find them under Discover jobs → Saved for later when you want to decide."):
                try:
                    saved_ids = _save_search_records(selected, st.session_state.get("python_scan_query", ""), region, "discovered")
                    saved_for_later.park(saved_ids, reason="Discover · Python scan")
                    gone = {str(item.get("url") or item.get("source_key")) for item in selected}
                    st.session_state["python_scan_results"] = [item for item in results if str(item.get("url") or item.get("source_key")) not in gone]
                    st.success(f"Saved {len(saved_ids)} posting(s) for later. They are out of this overview; open Discover jobs → Saved for later to decide.")
                    st.rerun()
                except (SourceError, ValueError) as exc:
                    st.error(f"Could not save the selected postings: {exc}")
            if action_cols[0].button(f"Add {len(selected)} to pipeline", type="primary", key="scan_add_to_pipeline"):
                try:
                    saved_ids = _save_search_records(selected, st.session_state.get("python_scan_query", ""), region, "discovered")
                    st.success(f"Added {len(saved_ids)} posting(s) to the New stage of your pipeline.")
                    st.rerun()
                except (SourceError, ValueError) as exc:
                    st.error(f"Could not import the selected postings: {exc}")
            if action_cols[1].button(f"Shortlist {len(selected)}", key="scan_shortlist"):
                try:
                    saved_ids = _save_search_records(selected, st.session_state.get("python_scan_query", ""), region, "shortlisted")
                    st.success(f"Added {len(saved_ids)} posting(s) directly to your shortlist.")
                    st.rerun()
                except (SourceError, ValueError) as exc:
                    st.error(f"Could not import the selected postings: {exc}")
            if action_cols[3].button(
                "Clear selected cards",
                key="scan_clear_selected",
                on_click=_set_selection,
                args=(selected, False, "discovery"),
            ):
                st.rerun()
        if hide_previous and previously_tracked:
            with st.expander(f"Show {len(previously_tracked)} matching tracker roles for reference"):
                for item in previously_tracked:
                    _render_job_card(item, evidence, namespace="discovery")

    st.divider()
    with st.expander("Import web results with AI or Python", expanded=False):
        if st.session_state.pop("ai_job_scrape_consent_reset", False):
            st.session_state["ai_job_scrape_consent"] = False
        st.caption("Paste or type links to public employer postings into the table. AI extraction supports HTML pages and PDFs with selectable text. Python checks robots.txt, blocks private network addresses, and does not sign in or scrape Google result pages. After your consent, the selected AI provider extracts job fields from the page text; results appear as selectable discovery cards and are not saved until you choose Add to pipeline or Shortlist.")
        st.markdown("### Add several job links")
        initial_link_rows = [{"Posting URL": ""} for _ in range(5)]
        # The table's starting data must stay the same while you edit: when it changes between reruns, Streamlit
        # rebuilds the table and the link you just pasted disappears. So it changes only when the table is built
        # fresh (first visit, or coming back from another page), and then starts from the links you had.
        if "ai_job_link_table_editor" not in st.session_state or "ai_job_link_table_base" not in st.session_state:
            saved_rows = [row for row in st.session_state.get("ai_job_link_table_rows", []) or []
                          if isinstance(row, dict) and str(row.get("Posting URL") or "").strip()]
            st.session_state["ai_job_link_table_base"] = (saved_rows + initial_link_rows)[:max(5, len(saved_rows) + 2)]
        edited_link_table = st.data_editor(
            st.session_state["ai_job_link_table_base"],
            key="ai_job_link_table_editor",
            num_rows="dynamic",
            hide_index=True,
            width="stretch",
            column_config={
                "Posting URL": st.column_config.TextColumn(
                    "Original employer posting URL",
                    help="Paste one public job posting URL per row. You can paste multiple cells from a list or spreadsheet.",
                    width="large",
                ),
            },
        )
        if hasattr(edited_link_table, "to_dict"):
            link_rows = edited_link_table.to_dict(orient="records")
        elif isinstance(edited_link_table, list):
            link_rows = edited_link_table
        else:
            link_rows = initial_link_rows
        st.session_state["ai_job_link_table_rows"] = link_rows
        batch_urls = list(dict.fromkeys(
            str(row.get("Posting URL") or "").strip()
            for row in link_rows
            if isinstance(row, dict) and isinstance(row.get("Posting URL"), str) and row.get("Posting URL", "").strip()
        ))
        queue_source_key = "ai_job_scrape_queue_source"
        queue_pending_key = "ai_job_scrape_pending_urls"
        attempted_key = "ai_job_scrape_attempted_urls"
        attempted_urls = st.session_state.get(attempted_key, [])
        if not isinstance(attempted_urls, list):
            attempted_urls = []
        if st.session_state.get(queue_source_key) != batch_urls:
            st.session_state[queue_source_key] = batch_urls
            attempted_set = set(attempted_urls)
            st.session_state[queue_pending_key] = [posting_url for posting_url in batch_urls if posting_url not in attempted_set]
            st.session_state["ai_job_scrape_consent"] = False
            failures_by_url = st.session_state.get("ai_job_scrape_failures_by_url", {})
            if isinstance(failures_by_url, dict):
                failures_by_url = {url: message for url, message in failures_by_url.items() if url in batch_urls}
                st.session_state["ai_job_scrape_failures_by_url"] = failures_by_url
                st.session_state["google_public_job_failures"] = list(failures_by_url.values())
        pending_urls = st.session_state.get(queue_pending_key, list(batch_urls))
        if not isinstance(pending_urls, list):
            pending_urls = list(batch_urls)
            st.session_state[queue_pending_key] = pending_urls
        failures_by_url = st.session_state.get("ai_job_scrape_failures_by_url", {})
        failures_by_url = failures_by_url if isinstance(failures_by_url, dict) else {}
        retry_urls = [posting_url for posting_url in batch_urls if posting_url in failures_by_url]
        batch_controls = st.columns([1, 1, 2])
        if batch_controls[0].button(
            f"Retry {len(retry_urls)} failed link(s)",
            key="ai_job_retry_failed_links",
            disabled=not retry_urls,
            width="stretch",
        ):
            retry_set = set(retry_urls)
            attempted_urls = [posting_url for posting_url in attempted_urls if posting_url not in retry_set]
            st.session_state[attempted_key] = attempted_urls
            st.session_state[queue_pending_key] = list(dict.fromkeys(retry_urls + pending_urls))
            st.rerun()
        ai_provider = _preferred_ai_provider()
        ai_provider_name = provider_label(ai_provider)
        if batch_controls[1].button(
            "Restart all links",
            key="ai_job_restart_all_links",
            disabled=not batch_urls,
            help="Reprocess every link currently in the table. Your AI provider may apply rate limits or usage fees.",
            width="stretch",
        ):
            st.session_state[attempted_key] = []
            st.session_state[queue_source_key] = list(batch_urls)
            st.session_state[queue_pending_key] = list(batch_urls)
            st.rerun()
        batch_controls[2].caption(f"{len(pending_urls)} link(s) waiting · {len(batch_urls) - len(pending_urls)} already attempted")
        if len(batch_urls) > 15:
            st.info(f"{len(batch_urls)} links are in the table. Each click handles up to 15; the next click continues with the remaining links.")

        ai_provider_ready, readiness_message = provider_status(ai_provider)
        ai_consent = st.checkbox(
            f"I agree to send the selected public posting text and URLs to {ai_provider_name} for job-field extraction.",
            key="ai_job_scrape_consent",
        )
        st.caption("This consent resets after each AI batch and whenever you change the link table.")
        if not ai_provider_ready:
            st.warning(readiness_message)
            if st.button("Open Connections to choose an AI provider", key="ai_job_scrape_open_connections"):
                _navigate("Connections")
                st.rerun()
        else:
            st.caption(f"For each link, Python fetches the allowed public posting and {ai_provider_name} receives up to 32,000 characters of visible posting text. No candidate profile is included. Job details stay in this local discovery preview until you select them for the pipeline. Calls run one at a time with a short pause.")

        ai_col, python_col = st.columns([2, 1])
        if ai_col.button(
            f"AI scrape next {min(len(pending_urls), 15)} posting(s)" if pending_urls else "AI scrape these job postings",
            key="ai_scrape_public_job_batch",
            type="primary",
            disabled=not pending_urls or not ai_provider_ready or not ai_consent,
            width="stretch",
        ):
            batch_records: list[dict] = []
            batch_failures: dict[str, str] = {}
            current_batch = list(pending_urls[:15])
            with st.status(f"Python and {ai_provider_name} are processing {len(current_batch)} job posting(s)…", expanded=True) as scrape_status:
                for index, posting_url in enumerate(current_batch, start=1):
                    if index > 1:
                        time.sleep(2)
                    host = "Invalid URL"
                    try:
                        host = urlsplit(posting_url).hostname or host
                    except ValueError:
                        pass
                    scrape_status.update(label=f"Reading page {index}/{len(current_batch)} · {host}")
                    try:
                        page = read_public_job_posting_page(posting_url)
                        batch_records.append(extract_public_job_posting_with_ai(page, provider_key=ai_provider))
                    except (SourceError, JobExtractionError, ValueError) as exc:
                        batch_failures[posting_url] = f"{host}: {exc}"
                scrape_status.update(
                    label=f"Processed {len(current_batch)} link(s): {len(batch_records)} extracted, {len(batch_failures)} need review",
                    state="complete",
                    expanded=False,
                )
            st.session_state[queue_pending_key] = list(pending_urls[len(current_batch):])
            st.session_state[attempted_key] = list(dict.fromkeys(attempted_urls + current_batch))
            existing_records = st.session_state.get("google_public_job_results", [])
            records_by_url = {
                str(item.get("url") or item.get("source_key") or ""): item
                for item in existing_records
                if isinstance(item, dict) and str(item.get("url") or item.get("source_key") or "")
            }
            records_by_url.update({str(item.get("url") or item.get("source_key") or ""): item for item in batch_records})
            st.session_state["google_public_job_results"] = list(records_by_url.values())
            failures_by_url = st.session_state.get("ai_job_scrape_failures_by_url", {})
            failures_by_url = dict(failures_by_url) if isinstance(failures_by_url, dict) else {}
            for posting_url in current_batch:
                failures_by_url.pop(posting_url, None)
            failures_by_url.update(batch_failures)
            st.session_state["ai_job_scrape_failures_by_url"] = failures_by_url
            st.session_state["google_public_job_failures"] = list(failures_by_url.values())
            st.session_state["ai_job_scrape_consent_reset"] = True
            _log_event(
                "AI job postings extracted from public links",
                source=f"Python + {ai_provider_name}",
                region=region,
                outcome="completed" if batch_records else "failed",
                result_count=len(batch_records),
                detail=f"{len(batch_failures)} link(s) need review",
            )
            st.rerun()

        if python_col.button(
            f"Python only · next {min(len(pending_urls), 15)}" if pending_urls else "Use Python structured data only",
            key="read_public_job_batch_schema_only",
            disabled=not pending_urls,
            width="stretch",
            help="No AI call. Reads only pages that publish Schema.org JobPosting data.",
        ):
            batch_records = []
            batch_failures: dict[str, str] = {}
            current_batch = list(pending_urls[:15])
            with st.status(f"Python is reading {len(current_batch)} public page(s)…", expanded=True) as scrape_status:
                for index, posting_url in enumerate(current_batch, start=1):
                    host = "Invalid URL"
                    try:
                        host = urlsplit(posting_url).hostname or host
                    except ValueError:
                        pass
                    scrape_status.update(label=f"Reading page {index}/{len(current_batch)} · {host}")
                    try:
                        batch_records.append(scrape_job_posting_url(posting_url))
                    except (SourceError, ValueError) as exc:
                        batch_failures[posting_url] = f"{host}: {exc}"
                scrape_status.update(
                    label=f"Processed {len(current_batch)} link(s): {len(batch_records)} extracted, {len(batch_failures)} need review",
                    state="complete",
                    expanded=False,
                )
            st.session_state[queue_pending_key] = list(pending_urls[len(current_batch):])
            st.session_state[attempted_key] = list(dict.fromkeys(attempted_urls + current_batch))
            existing_records = st.session_state.get("google_public_job_results", [])
            records_by_url = {
                str(item.get("url") or item.get("source_key") or ""): item
                for item in existing_records
                if isinstance(item, dict) and str(item.get("url") or item.get("source_key") or "")
            }
            records_by_url.update({str(item.get("url") or item.get("source_key") or ""): item for item in batch_records})
            st.session_state["google_public_job_results"] = list(records_by_url.values())
            failures_by_url = st.session_state.get("ai_job_scrape_failures_by_url", {})
            failures_by_url = dict(failures_by_url) if isinstance(failures_by_url, dict) else {}
            for posting_url in current_batch:
                failures_by_url.pop(posting_url, None)
            failures_by_url.update(batch_failures)
            st.session_state["ai_job_scrape_failures_by_url"] = failures_by_url
            st.session_state["google_public_job_failures"] = list(failures_by_url.values())
            _log_event(
                "Public job links read",
                source="Python Schema.org JobPosting reader",
                region=region,
                outcome="completed" if batch_records else "failed",
                result_count=len(batch_records),
                detail=f"{len(batch_failures)} link(s) could not be read",
            )
            st.rerun()

        batch_failures = st.session_state.get("google_public_job_failures", [])
        if batch_failures:
            with st.expander(f"{len(batch_failures)} posting link(s) need manual review"):
                for failure in batch_failures:
                    st.warning(failure)
        batch_records = st.session_state.get("google_public_job_results", [])
        if batch_records:
            _annotate_discovery_applications(batch_records, rx_snapshot.get("applications", []), local_jobs)
            st.markdown(f"### {len(batch_records)} posting(s) extracted for discovery")
            st.caption("Check each employer, title, location and description. The AI provider may omit fields that were not visible on the public page. Select only the roles you want to keep.")
            batch_evidence = load_candidate_evidence(PROJECT_ROOT)
            batch_records = web_pages.sort_by_score(SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords), batch_records)
            web_pages.select_all_box([_selection_key(item, "google_batch") for item in batch_records if not (item.get("application_match") or {}).get("blocked")],
                                     "google_batch_select_all_box", "Select all selectable postings")
            for item in batch_records:
                _render_job_card(item, batch_evidence, namespace="google_batch")
            picked_batch = [
                item for item in _selected_jobs(batch_records, namespace="google_batch")
                if not (item.get("application_match") or {}).get("blocked")
            ]
            if picked_batch:
                batch_action_cols = st.columns(3)
                if batch_action_cols[0].button(f"Add {len(picked_batch)} to pipeline", key="google_batch_add", type="primary"):
                    try:
                        _save_search_records(picked_batch, "User-provided employer posting links", region, "discovered")
                        st.success(f"Added {len(picked_batch)} posting(s) to the New stage.")
                        st.rerun()
                    except (SourceError, ValueError) as exc:
                        st.error(f"Could not add the selected postings: {exc}")
                if batch_action_cols[1].button(f"Shortlist {len(picked_batch)}", key="google_batch_shortlist"):
                    try:
                        _save_search_records(picked_batch, "User-provided employer posting links", region, "shortlisted")
                        st.success(f"Shortlisted {len(picked_batch)} posting(s).")
                        st.rerun()
                    except (SourceError, ValueError) as exc:
                        st.error(f"Could not shortlist the selected postings: {exc}")
                if batch_action_cols[2].button("Clear selected cards", key="google_batch_clear_selected"):
                    _set_selection(picked_batch, False, "google_batch")
                    st.rerun()

        if not pending_urls and batch_urls:
            st.caption("All links currently in the table have been attempted. Use Retry failed links for errors, Restart all links to intentionally reprocess the table, or add new URLs; previously attempted links will not run again automatically.")

        st.divider()
        st.markdown("### Or read one posting")
        url = st.text_input("Public job-posting URL", placeholder="https://careers.example.com/jobs/…", key="posting_url_to_read")
        if st.button("Read structured job details", key="read_public_job"):
            try:
                st.session_state["public_job_preview"] = scrape_job_posting_url(url)
                _log_event("Job posting page read", source="Python JobPosting reader", region=region, outcome="completed", result_count=1)
                st.rerun()
            except (SourceError, ValueError) as exc:
                st.error(str(exc))
        preview = st.session_state.get("public_job_preview")
        if preview:
            _annotate_discovery_applications([preview], rx_snapshot.get("applications", []), local_jobs)
            _render_job_card(preview, load_candidate_evidence(PROJECT_ROOT), namespace="public_url")
            preview_blocked = bool((preview.get("application_match") or {}).get("blocked"))
            if preview_blocked:
                st.warning("This posting is already tracked or is inside the six-month reapplication window. The existing record is shown above and cannot be added again from here.")
            elif st.session_state.get(_selection_key(preview, "public_url")):
                add_col, shortlist_col = st.columns(2)
                if add_col.button("Add this posting to the pipeline", key="public_url_add"):
                    try:
                        _save_search_records([preview], "manual public URL", region, "discovered")
                        st.rerun()
                    except (SourceError, ValueError) as exc:
                        st.error(f"Could not save the posting: {exc}")
                if shortlist_col.button("Shortlist this posting", key="public_url_shortlist"):
                    try:
                        _save_search_records([preview], "manual public URL", region, "shortlisted")
                        st.rerun()
                    except (SourceError, ValueError) as exc:
                        st.error(f"Could not save the posting: {exc}")
        with st.form("paste_job_posting_form"):
            st.markdown("**If the website blocks public reading, paste the posting manually.** For pages without structured job data, use the multi-link AI extractor above or enter the details here.")
            pasted_company = st.text_input("Company", key="paste_company")
            pasted_title = st.text_input("Role title", key="paste_title")
            pasted_location = st.text_input("Location", key="paste_location")
            pasted_url = st.text_input("Posting URL", key="paste_url")
            pasted_description = st.text_area("Posting text", height=140, key="paste_description")
            pasted_submit = st.form_submit_button("Save pasted posting to pipeline")
        if pasted_submit:
            try:
                saved_id = _save_manual_job(pasted_company, pasted_title, pasted_url, pasted_location, pasted_description)
                st.success(f"Saved posting #{saved_id} to the New stage.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

    st.markdown("### Search the other platforms")
    st.caption("These sites remain official-site searches unless they offer a permitted public API or board feed. Results are not scraped from logged-in or restricted pages.")
    selected_keyword = selected_terms[0] if selected_terms else "Job title"
    platforms = [item for item in job_portals.all_portals(SEARCH_CONFIG.get("platforms", []), include_hidden=False) if item.get("name") != "Arbeitnow"]
    platform_columns = st.columns(3)
    for index, platform in enumerate(platforms):
        search_url = job_portals.search_url(platform, selected_keyword, region, _platform_search_url, location=location_filter)
        platform_columns[index % 3].link_button(f"{platform.get('name', 'Job board')} ↗", search_url, width="stretch")


def _match_cards_view(jobs: list[dict], hidden_duplicates: list[dict] | None = None) -> None:
    """Rank & shortlist → Cards: each role with the terms it shares with your CV; select several and act on them."""
    evidence = load_candidate_evidence(PROJECT_ROOT)
    if evidence.get("available"):
        st.caption(f"Using local evidence from {evidence.get('document_name', 'your selected master CV')}. Your CV text stays on this computer.")
    else:
        st.warning(evidence.get("reason", "Candidate evidence is unavailable. You can still organize jobs."))
    history_without_url = sum(not str(job.get("url") or "").strip() for job in jobs)
    if history_without_url:
        st.caption(f"{history_without_url} imported historical tracker record(s) without URLs are kept on the Application desk board and left out of the cards.")
    filtered = [job for job in jobs if str(job.get("url") or "").strip()]
    if not filtered:
        st.info("No roles match these filters. Use Discover jobs to collect postings.")
        _render_hidden_duplicate_list(hidden_duplicates or [], "match")
        return
    web_pages.select_all_box([_selection_key(job) for job in filtered], "match_select_all_box", f"Select all {len(filtered)} visible job cards")
    st.caption("✓ terms are in both the posting and your CV. A phrase match is a review clue, not a fit score or eligibility decision.")
    card_columns = st.columns(2)
    for index, job in enumerate(filtered):
        with card_columns[index % 2]:
            _render_job_card(job, evidence, namespace="saved")
    selected = _selected_jobs(filtered)
    if selected:
        _render_integration_actions(selected, "match")
        with st.expander("See why the selected roles match"):
            for job in selected:
                st.markdown(f"#### {job.get('title')} — {job.get('company')}")
                _render_match_details(job, evidence)
    _render_hidden_duplicate_list(hidden_duplicates or [], "match")


def _linkless_history_section(linkless_history: list[dict]) -> None:
    """Old tracker records without the employer's link: review them, or acknowledge and archive them as rejected."""
    from application_autopilot import history_archive
    import pandas as pd

    archived = history_archive.archived_ids()
    open_records = [job for job in linkless_history if int(job["id"]) not in archived]
    st.markdown(f"### 🗄️ Old records without a posting link · {len(open_records)}")
    st.caption("These came from your Reactive Resume history without the employer's link, so they cannot be opened, applied to or synced. "
               "Select them, confirm, and archive them: they are marked **Rejected** here (Reactive Resume is not changed), leave this list, "
               "and stay in Job overview → Outcomes so the six-month reapplication check still knows them.")
    if archived & {int(job["id"]) for job in linkless_history}:
        st.caption(f"{len(archived & {int(job['id']) for job in linkless_history})} record(s) already archived.")
    if not open_records:
        st.success("Nothing left to archive.")
        return
    with st.expander(f"Review and archive {len(open_records)} record(s)", expanded=False):
        rows = []
        for job in open_records:
            attempts = job.get("application_history") or []
            rows.append({
                "id": int(job["id"]),
                "Select": False,
                "Role": str(job.get("title") or "Role not listed"),
                "Company": str(job.get("company") or "Company not listed"),
                "Location": str(job.get("location") or ""),
                "Stage": STATUS_LABELS.get(str(job.get("status") or ""), str(job.get("status") or "")),
                "Applied": str((attempts[0].get("applied_on") if attempts else "") or "Not recorded"),
            })
        everything, version = web_pages.select_all_table_box("pipeline_linkless_select_all", f"Select all {len(rows)} records")
        for row in rows:
            row["Select"] = everything
        history_edited = st.data_editor(
            pd.DataFrame(rows).set_index("id"),
            key=f"pipeline_linkless_history_editor_{version}",
            hide_index=True,
            width="stretch",
            num_rows="fixed",
            row_height=42,
            column_order=["Select", "Role", "Company", "Location", "Stage", "Applied"],
            column_config={
                "Select": st.column_config.CheckboxColumn("Select"),
                "Role": st.column_config.TextColumn("Role", disabled=True, width="large"),
                "Company": st.column_config.TextColumn("Company", disabled=True, width="medium"),
                "Location": st.column_config.TextColumn("Location", disabled=True),
                "Stage": st.column_config.TextColumn("Stage", disabled=True),
                "Applied": st.column_config.TextColumn("Applied", disabled=True),
            },
        )
        chosen_ids = {int(job_id) for job_id, row in history_edited.iterrows() if bool(row.get("Select"))}
        chosen = [job for job in open_records if int(job["id"]) in chosen_ids]
        acknowledged = st.checkbox(
            f"I understand these {len(chosen)} record(s) have no posting link. Archive them and mark them as rejected.",
            key=f"pipeline_linkless_ack_{version}",
            disabled=not chosen,
        )
        if st.button(f"🗄️ Archive {len(chosen)} record(s) as rejected", type="primary", disabled=not (chosen and acknowledged),
                     key="pipeline_linkless_archive"):
            count = history_archive.archive(chosen)
            st.session_state["stage_move_notice"] = f"Archived {count} record(s) without a posting link and marked them as rejected."
            st.rerun()
        st.caption("Have the real link for one of them? Add it in Applications & insights instead; it then becomes a normal role.")


def _application_desk_page(jobs: list[dict], hidden_duplicates: list[dict] | None = None) -> None:
    """Apply → Application desk: the stage board and the one-role preparation in one place."""
    _page_hero(
        "Apply · from shortlist to submitted",
        "Application desk",
        "Everything you are applying to, in one place. Prepare & apply takes one role (or a batch for Claude Code), creates its CV "
        "and letter from your own facts, and opens the employer's form for you to check and send. The Board tab gives the overview: "
        "every role by stage, and you can move several together.",
    )
    prepare_tab, board_tab = st.tabs(["📝 Prepare & apply", "🛤️ Board · overview of every role by stage"])
    with prepare_tab:
        _application_desk_tab(jobs)
    with board_tab:
        _pipeline_board_tab(jobs, hidden_duplicates)


def _pipeline_board_tab(jobs: list[dict], hidden_duplicates: list[dict] | None = None) -> None:
    web_pages.rxresume_sync_bar(PROJECT_ROOT, "pipeline")
    query = st.text_input("Find a role", placeholder="Search company, title or location", key="pipeline_board_query").casefold().strip()
    filtered = [
        job for job in jobs
        if not query or query in " ".join(str(job.get(field) or "") for field in ("company", "title", "location")).casefold()
    ]
    linkless_history = [job for job in filtered if not str(job.get("url") or "").strip()]
    linked_jobs = [job for job in filtered if str(job.get("url") or "").strip()]
    from application_autopilot.history_archive import archived_ids

    linkless_open = [job for job in linkless_history if int(job["id"]) not in archived_ids()]
    counts = {status: sum(job.get("status") == status for job in filtered) for status in STATUSES}
    summary = st.columns(7)
    summary[0].metric("New", counts["discovered"])
    summary[1].metric("Reviewing", counts["reviewing"])
    summary[2].metric("Shortlisted", counts["shortlisted"])
    summary[3].metric("Preparing", counts["preparing"] + counts["ready_for_review"])
    summary[4].metric("Applied", counts["submitted_verified"] + counts["submission_unknown"])
    summary[5].metric("Hiring process", counts["screening"] + counts["interview"] + counts["offer"])
    summary[6].metric("Old records · no link", len(linkless_open), help="Imported without the employer's link. Archive them at the bottom of this tab.")
    if not filtered:
        st.info("No saved roles yet. Start with Discover jobs.")
        _render_hidden_duplicate_list(hidden_duplicates or [], "pipeline")
        return
    web_pages.select_all_box([_selection_key(job) for job in linked_jobs], "pipeline_board_select_all_box", f"Select all {len(linked_jobs)} linked job cards")
    st.caption("Every section starts closed. Open the ones you want to work on; the numbers show how many roles each holds.")
    starred = web_pages._role_marks.starred_ids()
    lane_columns = st.columns(2, gap="large")
    for index, (lane_name, statuses) in enumerate(PIPELINE_LANES):
        lane_jobs = [job for job in linked_jobs if job.get("status") in statuses]
        stars = sum(int(job.get("id") or 0) in starred for job in lane_jobs)
        selected_here = sum(bool(st.session_state.get(_selection_key(job))) for job in lane_jobs)
        label = f"{lane_name} · {len(lane_jobs)}" + (f" · ⭐ {stars}" if stars else "") + (f" · {selected_here} selected" if selected_here else "")
        with lane_columns[index % 2]:
            with st.expander(label, expanded=False):
                if not lane_jobs:
                    st.caption("No roles here")
                web_pages.select_all_box([_selection_key(job) for job in lane_jobs], f"pipeline_lane_select_all_{index}", "Select all in this section")
                for job in lane_jobs:
                    _render_job_card(job, compact=True, nested=True)
    selected = _selected_jobs(linked_jobs)
    if selected:
        _render_integration_actions(selected, "pipeline")
        st.caption("“Advance one step” moves New → Review → Shortlisted → Preparing → Ready for review. Applied and closed roles need deliberate handling.")
    if linkless_history:
        _linkless_history_section(linkless_history)
    st.caption("Record an application only after you sent it on the employer's site: open the job card → Application history. Hirondesk never submits for you.")
    _render_hidden_duplicate_list(hidden_duplicates or [], "pipeline")


RX_RECENT_CLUSTER = "📱 From Reactive Resume · 7 days"
JOB_OVERVIEW_CLUSTERS = (
    ("All positions", None),
    (RX_RECENT_CLUSTER, set()),
    ("Discovery", {"discovered", "reviewing"}),
    ("Saved for later", set()),
    ("Shortlist", {"shortlisted"}),
    ("Preparation", {"preparing", "ready_for_review"}),
    ("Saved in RxResume", {"rxresume_saved"}),
    ("Applied", {"submitted_verified", "submission_unknown"}),
    ("Hiring process", {"screening", "interview", "offer"}),
    ("Outcomes", {"rejected", "not_interested", "closed"}),
)


def _job_overview_tab(jobs: list[dict]) -> None:
    _page_hero(
        "Every position · one table",
        "Job overview",
        "See every saved and imported role grouped by where it stands. Reject a position from a card or select several rows here; rejected roles stay in your history and are kept out of future processing.",
    )
    query = st.text_input(
        "Find a company, role, or location",
        placeholder="Search all positions",
        key="job_overview_query",
    ).casefold().strip()
    visible = [
        job for job in jobs
        if not query or query in " ".join(str(job.get(field) or "") for field in ("company", "title", "location")).casefold()
    ]
    active_count = sum(job.get("status") not in {"rejected", "not_interested", "closed"} for job in visible)
    rejected_count = sum(job.get("status") == "rejected" for job in visible)
    rx_failed = sum(((job.get("integrations") or {}).get("rxresume") or {}).get("state") == "failed" for job in visible)
    metrics = st.columns(4)
    metrics[0].metric("Positions in view", len(visible))
    metrics[1].metric("Active", active_count)
    metrics[2].metric("Rejected", rejected_count)
    metrics[3].metric("RxResume updates to retry", rx_failed)
    st.caption("The cluster tabs below are just views of the same inventory. Your pipeline stage and application history are kept on each row.")
    st.caption("Color key: ⭐🟧 starred (always on top) · 🟩 applied in the last 2 months · 🟥 applied 2 to <6 months ago · 🟨 possible duplicate · 🟦 in your pipeline and not yet applied. Stars come first, then recent application colors, then duplicate highlighting.")

    parked_overview = saved_for_later.parked_ids()
    recent_rx = recent_rxresume_imports()
    if recent_rx:
        st.info(f"📱 {len(recent_rx)} role(s) came in from Reactive Resume in the last 7 days. They are marked in the Imported column "
                f"with the date and time, and listed together under “{RX_RECENT_CLUSTER}”.")

    def in_cluster(job: dict, label: str, statuses: set | None) -> bool:
        # a role saved for later sits only in "Saved for later" (and All positions), never in its old stage's list
        parked = int(job["id"]) in parked_overview
        if label == RX_RECENT_CLUSTER:  # an extra view: these roles also stay in their stage's list
            return int(job["id"]) in recent_rx
        if label == "Saved for later":
            return parked
        return statuses is None or (job.get("status") in statuses and not parked)

    cluster_tabs = st.tabs([
        f"{label} · {sum(in_cluster(job, label, cluster) for job in visible)}"
        for label, cluster in JOB_OVERVIEW_CLUSTERS
    ])
    for tab, (label, statuses) in zip(cluster_tabs, JOB_OVERVIEW_CLUSTERS):
        with tab:
            cluster_jobs = [job for job in visible if in_cluster(job, label, statuses)]
            if not cluster_jobs:
                st.info("No positions in this group yet.")
                continue
            import pandas as pd

            rows = []
            for job in cluster_jobs:
                rx_sync = ((job.get("integrations") or {}).get("rxresume") or {})
                rx_state = str(rx_sync.get("state") or "")
                visual_status = _job_visual_status(job)
                if rx_state == "failed":
                    tracker_state = "Update needed"
                elif rx_state in {"synced", "already_exists"}:
                    tracker_state = "Connected"
                else:
                    tracker_state = "Not linked"
                rows.append({
                    "id": int(job["id"]),
                    "Select": False,
                    "Score": web_pages.score_of(SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords), job),
                    "Position": str(job.get("title") or "Role not listed"),
                    "Company": str(job.get("company") or "Company not listed"),
                    "Location": str(job.get("location") or ""),
                    "Cluster": _job_cluster_label(job) if label == RX_RECENT_CLUSTER else label if statuses is not None else ("Saved for later" if int(job["id"]) in parked_overview else _job_cluster_label(job)),
                    "Current state": ("🅿️ Saved for later · " if int(job["id"]) in parked_overview else "")
                                     + STATUS_LABELS.get(str(job.get("status") or ""), str(job.get("status") or "Unknown")),
                    "Visual signal": f"{visual_status['symbol']} {visual_status['label']}" if visual_status else "",
                    "Imported": ("📱 " + import_label(recent_rx[int(job["id"])]).removeprefix("Imported from ")) if int(job["id"]) in recent_rx else "",
                    "Updated": str(job.get("status_updated_at") or "")[:10],
                    "Last applied": str(job.get("latest_applied_on") or "Not recorded"),
                    "Listing": "Hidden duplicate" if job.get("duplicate_of_job_id") else "Current",
                    "RxResume": tracker_state,
                    "Posting": str(job.get("url") or ""),
                })
            everything, version = web_pages.select_all_table_box(_stable_widget_key("job_overview_select_all", label), f"Select all {len(rows)} positions")
            for row in rows:
                row["Select"] = everything
            frame = pd.DataFrame(rows).set_index("id")
            edited = st.data_editor(
                frame,
                key=_stable_widget_key("job_overview_table", label) + f"_{version}",
                hide_index=True,
                width="stretch",
                num_rows="fixed",
                row_height=42,
                column_order=["Select", "Score", "Position", "Company", "Location", "Cluster", "Current state", "Imported", "Visual signal", "Updated", "Last applied", "Listing", "RxResume", "Posting"],
                column_config={
                    "Select": st.column_config.CheckboxColumn("Select"),
                    "Score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100, format="%d", width="small"),
                    "Position": st.column_config.TextColumn("Position", disabled=True, width="large"),
                    "Company": st.column_config.TextColumn("Company", disabled=True, width="medium"),
                    "Location": st.column_config.TextColumn("Location", disabled=True, width="medium"),
                    "Cluster": st.column_config.TextColumn("Cluster", disabled=True, width="small"),
                    "Current state": st.column_config.TextColumn("Current state", disabled=True, width="medium"),
                    "Visual signal": st.column_config.TextColumn("Color signal", disabled=True, width="large"),
                    "Imported": st.column_config.TextColumn("Imported", disabled=True, width="medium",
                                                            help="Roles brought in from Reactive Resume in the last 7 days, with the import date and time."),
                    "Updated": st.column_config.TextColumn("Updated", disabled=True, width="small"),
                    "Last applied": st.column_config.TextColumn("Last applied", disabled=True, width="small"),
                    "Listing": st.column_config.TextColumn("Listing", disabled=True, width="small"),
                    "RxResume": st.column_config.TextColumn("RxResume", disabled=True, width="small"),
                    "Posting": st.column_config.LinkColumn("Original posting", display_text="Open ↗", disabled=True, width="small"),
                },
            )
            selected_ids = {int(job_id) for job_id, row in edited.iterrows() if bool(row.get("Select"))}
            selected_jobs = [job for job in cluster_jobs if int(job["id"]) in selected_ids]
            if selected_jobs:
                st.caption(f"{len(selected_jobs)} position(s) selected")
                action_col, retry_col = st.columns([1.4, 1.8])
                if action_col.button("Mark selected rejected", type="primary", key=f"overview_reject_{len(cluster_jobs)}_{label}"):
                    try:
                        result = _mark_jobs_rejected(selected_jobs)
                    except (SourceError, ValueError) as exc:
                        st.error(f"Could not reject the selected positions: {exc}")
                    else:
                        st.success(f"Rejected locally: {result['local_rejected']} · Reactive Resume updated: {result['rxresume_synced']} · Needs attention: {result['rxresume_failed']}")
                        if result["rxresume_failed"]:
                            with st.expander("Review Reactive Resume updates"):
                                for item in result["results"]:
                                    if item["state"] == "failed":
                                        st.warning(f"Job #{item['job_id']}: {item['detail']}")
                        st.rerun()
                retryable = [
                    job for job in selected_jobs
                    if job.get("status") == "rejected"
                    and ((job.get("integrations") or {}).get("rxresume") or {}).get("state") == "failed"
                ]
                if retry_col.button("Retry rejected RxResume updates", disabled=not retryable, key=f"overview_retry_rejected_{len(cluster_jobs)}_{label}"):
                    result = _mark_jobs_rejected(retryable)
                    st.success(f"Reactive Resume updated: {result['rxresume_synced']} · Still needs attention: {result['rxresume_failed']}")
                    st.rerun()


def _job_cluster_label(job: dict) -> str:
    status = str(job.get("status") or "")
    for label, statuses in JOB_OVERVIEW_CLUSTERS:
        if statuses and status in statuses:
            return label
    return "Other"


def _source_adapter_cards() -> None:
    st.markdown("### Python collection adapters")
    adapters = [
        ("Arbeitnow", "Public job-board API", "Python searches cached public listings across your selected keywords."),
        ("Greenhouse", "Public company board API", "Uses each saved company board's public JSON endpoint."),
        ("Lever", "Public company board API", "Uses each saved company board's public JSON endpoint."),
        ("EnglishJobs.de", "Public search-page reader", "Reads listing cards for selected phrases in Germany; keeps employer click-through links for you to open."),
        ("Public feeds & URLs", "RSS / Atom / JSON / JobPosting", "Reads configured feeds or selected public posting URLs; checks robots.txt."),
        ("Google handoff", "Search link + multi-link AI extraction", "Search Google, paste several employer URLs into Discover jobs, review the extracted cards, and select what to add."),
    ]
    for start in range(0, len(adapters), 3):
        adapter_columns = st.columns(3)
        for index, (name, method, description) in enumerate(adapters[start:start + 3]):
            with adapter_columns[index]:
                with st.container(border=True):
                    st.markdown(f"**{name}**")
                    st.caption(method)
                    st.write(description)
    st.caption("HiringCafe uses its documented read-only search. Indeed and other portal links remain manual unless a compliant public feed/API is available.")


def _application_desk_tab(jobs: list[dict]) -> None:
    st.caption("Choose one shortlisted role. Hirondesk opens the employer site in a visible browser, fills only your confirmed contact details, "
               "uploads the PDFs you choose and waits for your final review. You press Submit yourself.")
    jobs = [job for job in jobs if job.get("status") not in {"rejected", "not_interested", "closed"}]
    data_dir = database_path().parent
    profile = load_application_profile(data_dir)
    profile_ready = bool(profile.get("email") and (profile.get("full_name") or (profile.get("first_name") and profile.get("last_name"))))
    if not jobs:
        st.info("There are no active positions ready for application preparation. Rejected and closed roles remain visible in Job overview and on the Application desk board (Outcomes).")
        # Contact details don't depend on a job: keep them editable before the first role is saved.
        with st.expander("Contact details for application forms · review, edit or add", expanded=not profile_ready):
            web_pages.contact_details_editor(data_dir)
        return
    contact_count = sum(bool(profile.get(key)) for key, _ in PROFILE_FIELDS)
    setup, documents, browser, tracker = st.columns(4)
    with setup:
        with st.container(border=True):
            st.markdown("#### 1 · Contact profile")
            st.metric("Fields saved", f"{contact_count}/{len(PROFILE_FIELDS)}")
            st.success("Ready" if profile_ready else "Needs your details")
            st.caption("Private to this computer. Values are never sent to the cloud.")
    with documents:
        with st.container(border=True):
            st.markdown("#### 2 · Documents")
            st.markdown("**Reactive Resume**")
            st.caption("Choose the resume and optional motivation letter by ID from its inventory.")
            web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), "application-autopilot rx resumes\napplication-autopilot rx letters", key="desk_rx_inventory", interactive=False, title="Reactive Resume documents", compact=True)
    browser_status = browser_support_status()
    with browser:
        with st.container(border=True):
            st.markdown("#### 3 · Employer form")
            if browser_status["available"]:
                st.success(str(browser_status["label"]))
            else:
                st.warning(str(browser_status["label"]))
            st.caption(str(browser_status["detail"]))
            st.caption("A visible browser opens. Sign-in, unusual questions and legal answers stay under your control; a clear Apply button is shown for your confirmation.")
    with tracker:
        with st.container(border=True):
            st.markdown("#### 4 · Application record")
            st.markdown("**Reactive Resume + local audit**")
            st.caption("Only a clear employer confirmation moves the tracker to Applied. Uncertain results are held for review.")

    with st.expander("Contact details for application forms · review, edit or add", expanded=not profile_ready):
        web_pages.contact_details_editor(data_dir)

    with st.expander("Set up the one-time pieces", expanded=not profile_ready or not browser_status["available"]):
        st.markdown(
            "1. Add your name, email and any contact links you want reused under **Contact details for application forms** above (or run `hirondesk apply profile setup` in Terminal).\n"
            "2. From the Hirondesk folder, run `./install.sh` once to install browser support. If the browser status above says macOS 13 has no supported browser, install Google Chrome or update macOS, then restart Hirondesk.\n"
            "3. Run `application-autopilot rx resumes` and `application-autopilot rx letters`. Copy the ID of the exact documents you want to send.\n"
            "4. Select one job card below. Use the command shown for that job. The command asks for confirmation before it syncs that posting, prepares documents or opens the employer page."
        )
        st.caption(f"Private contact profile: {profile_path(data_dir)}. A separate local browser profile stores sign-in cookies; use it only on a trusted computer.")

    eligible = [job for job in jobs if job.get("status") in {"shortlisted", "preparing", "ready_for_review", "submitted_verified"} and str(job.get("url") or "").strip()]
    linkless_eligible = [job for job in jobs if job.get("status") in {"shortlisted", "preparing", "ready_for_review", "submitted_verified"} and not str(job.get("url") or "").strip()]
    desk_ctx_batch = SimpleNamespace(project_root=PROJECT_ROOT, navigate=_navigate, search_keywords=_search_keywords, status_labels=STATUS_LABELS)
    desk_mode = st.radio(
        "How do you want to prepare?",
        ["Claude Code batch · draft several roles", "One role in detail"],
        horizontal=True,
        key="desk_mode",
    )
    if desk_mode.startswith("Claude Code batch"):
        web_pages.desk_batch(desk_ctx_batch, jobs)
        return
    st.markdown("### Choose one role to prepare")
    st.caption("The six-month reapply rule is checked before the employer page opens. A role with an uncertain prior submission stays locked until you resolve it.")
    if linkless_eligible:
        st.info(f"{len(linkless_eligible)} historical role(s) have no original posting URL. They are excluded here until a real employer link is attached in Applications & insights.")
    if not eligible:
        st.info("Shortlist a role in Rank & shortlist or move it to Preparing on the Board tab. It will appear here.")
        st.button("Open your permanent answer library", on_click=_navigate, args=("Answer library",), key="application_desk_open_answer_library_empty")
        return

    selected_ids = [int(job["id"]) for job in eligible if st.session_state.get(f"application_desk_job_{int(job['id'])}", False)]
    picked = []
    for job in eligible:
        job_id = int(job["id"])
        already_selected = st.session_state.get(f"application_desk_job_{job_id}", False)
        other_selected = bool(selected_ids and job_id not in selected_ids)
        with st.container(border=True):
            check, detail, action = st.columns([0.12, 0.72, 0.16])
            selected = check.checkbox(
                "Select",
                key=f"application_desk_job_{job_id}",
                label_visibility="collapsed",
                disabled=other_selected and not already_selected,
            )
            if selected:
                picked.append(job)
            detail.markdown(f"**{html_lib.escape(str(job.get('title') or 'Untitled role'))}**")
            detail.write(f"{html_lib.escape(str(job.get('company') or 'Company not listed'))} · {html_lib.escape(str(job.get('location') or 'Location not listed'))}")
            detail.caption(f"{STATUS_LABELS.get(str(job.get('status') or ''), str(job.get('status') or ''))} · Job #{job_id}")
            detail.markdown(web_pages.readiness_pill(web_pages.readiness_for(job)), unsafe_allow_html=True)
            if job.get("url"):
                action.link_button("Open posting", str(job["url"]), width="stretch")

    if len(picked) > 1:
        st.error("Choose one role for an application session.")
        return
    if not picked:
        st.caption("Select one card to see the exact command for that role.")
        return

    job = picked[0]
    job_id = int(job["id"])
    desk_ctx = SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords)
    _early_reapply_prompt(job, "desk")
    web_pages.desk_integrity_and_rank(desk_ctx, job)
    st.markdown("### Prepare with AI")
    st.caption("Generate a private job-specific brief first. The brief includes the posting and only your approved Answer library entries for this language. Any uncovered application question must be recorded for review before the application can proceed.")
    local_settings = _load_local_settings()
    workflow_options = ["Any AI service · download and upload the brief", "Claude Code · isolated job workspace"]
    saved_workflow = str(local_settings.get("ai_workflow") or local_settings.get("claude_workflow") or workflow_options[0])
    if saved_workflow.startswith("Claude Desktop"):
        saved_workflow = workflow_options[0]
    workflow_index = workflow_options.index(saved_workflow) if saved_workflow in workflow_options else 0
    selected_workflow = st.radio(
        "How do you want to use an AI assistant?", workflow_options, index=workflow_index, horizontal=True, key="ai_workflow_choice",
        on_change=lambda: _save_setting_changes(ai_workflow=st.session_state["ai_workflow_choice"]),
    )
    language_detection = detect_job_language(job)
    detected_language = str(language_detection["language"])
    confidence_note = "strong wording signals" if language_detection["confidence"] == "high" else "limited wording signals"
    st.caption(f"Detected posting language: **{detected_language}** ({confidence_note}). Documents and answer translation default to this language.")
    language_choice = st.radio(
        "Application language",
        ["Automatic", "English", "German"],
        index=0,
        horizontal=True,
        key=f"application_language_choice_{job_id}",
        help="Automatic follows the posting language. Choose English or German to override it for this role.",
    )
    document_language = detected_language if language_choice == "Automatic" else language_choice
    angle_choice = web_pages.desk_angle_selector(SimpleNamespace(project_root=PROJECT_ROOT, navigate=_navigate), job, document_language)
    evidence = load_candidate_evidence(PROJECT_ROOT)
    profile_file = _candidate_profile_path()
    try:
        candidate_source = json.loads(profile_file.read_text(encoding="utf-8"))
        master_reference = candidate_source.get("sources", {}).get("master_resume", {}).get("path")
        resume_reference = Path(str(master_reference)).expanduser() if master_reference else None
        data_root = database_path().parent.resolve()
        candidates = ([resume_reference] if resume_reference and resume_reference.is_absolute()
                      else [data_root / resume_reference, PROJECT_ROOT / resume_reference] if resume_reference else [])
        master_resume_path = next(
            path.resolve() for path in candidates
            if path.is_file() and any(
                path.resolve() == base or base in path.resolve().parents
                for base in (data_root, PROJECT_ROOT.resolve())
            )
        ) if candidates else None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        master_resume_path = None
    german_profile_path = database_path().parent / "candidate_profile_de.json"
    catalog = load_answer_catalog(database_path().parent)
    question_file = latest_unanswered_questions_file(data_dir, job_id)
    if question_file:
        st.markdown("### Uncovered application questions")
        try:
            claude_questions = load_unanswered_questions(question_file)
        except (OSError, ValueError) as exc:
            st.error(f"The question file needs attention: {exc}")
            claude_questions = []
        if claude_questions:
            review_catalog = load_answer_catalog(data_dir)
            question_rows = [
                {
                    "Question": item["question"],
                    "Language": item["language"],
                    "Category": item["category"],
                    "Answer status": "Approved exact answer" if matching_answer(item["question"], review_catalog, language=item["language"]) else "Needs your answer and approval",
                }
                for item in claude_questions
            ]
            st.dataframe(question_rows, hide_index=True, width="stretch")
            pending_ai = [
                item for item in claude_questions
                if matching_answer(item["question"], review_catalog, language=item["language"]) is None
            ]
            if pending_ai:
                if st.button("Add uncovered questions to Answer library review", type="primary", key=f"claude_questions_import_{job_id}"):
                    try:
                        for item in pending_ai:
                            save_pending_question(
                                item["question"],
                                category=item["category"],
                                source="claude_brief",
                                language=item["language"],
                                data_dir=data_dir,
                            )
                    except ValueError as exc:
                        st.error(f"Could not add the questions: {exc}")
                    else:
                        st.success("Added to Answer library → Review queue. Add and approve an exact answer in the detected language before starting this application.")
                        st.rerun()
            else:
                st.success("Every question in this brief has an exact approved answer in its detected language.")
        else:
            st.caption("No uncovered questions were found in the latest brief.")
    posting_suspicious = web_pages.integrity_for(job)["verdict"] == "suspicious"
    allow_suspicious_posting = False
    if posting_suspicious:
        allow_suspicious_posting = st.checkbox(
            "I read the original posting, the flagged text is harmless, and I want to create an AI brief anyway",
            value=False,
            key=f"allow_suspicious_brief_{job_id}",
        )
    web_pages.tone_settings_box()
    if st.button(
        "Create AI brief for this job",
        type="primary",
        key=f"create_claude_brief_{job_id}",
        disabled=posting_suspicious and not allow_suspicious_posting,
    ):
        try:
            brief_path = build_application_brief(
                job,
                evidence,
                catalog["answers"],
                language=document_language,
                data_dir=database_path().parent,
                master_resume_path=angle_choice["base_resume"] or master_resume_path or "",
                german_profile_path=german_profile_path,
                positioning_section=angle_choice["section"],
                angle_id=angle_choice["angle_id"],
                allow_suspicious_posting=allow_suspicious_posting,
            )
            st.session_state[f"ai_brief_path_{job_id}"] = str(brief_path)
            st.success(f"Private job-specific brief created on this computer: {brief_path}")
        except (OSError, ValueError) as exc:
            st.error(f"Could not create the AI brief: {exc}")
    brief_name = st.session_state.get(f"ai_brief_path_{job_id}")
    if brief_name and Path(brief_name).is_file():
        brief_text = Path(brief_name).read_text(encoding="utf-8")
        workspace_dir = Path(brief_name).parent
        isolated_master_copy = workspace_dir / "master_resume.json"
        isolated_german_copy = workspace_dir / "candidate_profile_de.json"
        output_folder = workspace_dir / "drafts"
        st.download_button("Download AI brief", brief_text, file_name=Path(brief_name).name, mime="text/markdown", key=f"download_ai_brief_{job_id}")
        if selected_workflow.startswith("Claude Code"):
            st.markdown("**Connect with Claude Code**")
            st.markdown("1. Install Claude Code using the [official setup guide](https://code.claude.com/docs/en/quickstart). 2. Sign in from the **Connections** page. 3. Review the brief, grant access to this one workspace, then review every draft and claims audit before saving PDFs.")
            st.code(
                f'cd "{workspace_dir}"\nclaude "Read and follow the instructions in application_brief.md"',
                language="bash",
            )
            if claude_code_path():
                st.caption("The launch button opens the unmodified Claude Code CLI from this isolated job workspace. Its default permission prompts remain enabled, and Hirondesk strips API-key environment variables from the launched process.")
                allow_workspace = st.checkbox(
                    "I reviewed the brief and allow Claude Code to read and write files in this selected job workspace",
                    key=f"allow_claude_workspace_{job_id}_{workspace_dir.name}",
                )
                if st.button(
                    "Open this brief in Claude Code",
                    type="primary",
                    disabled=not allow_workspace,
                    key=f"launch_claude_workspace_{job_id}_{workspace_dir.name}",
                    width="stretch",
                ):
                    try:
                        open_claude_brief_terminal(workspace_dir, database_path().parent)
                        st.success("Claude Code opened in Terminal for this job workspace. Review its file-access prompts there.")
                    except RuntimeError as exc:
                        st.error(str(exc))
            else:
                st.info("Claude Code CLI is not available on the dashboard PATH. Open Connections for sign-in and installation guidance, or download the brief for Claude Desktop/Claude.ai.")
                if st.button("Open Connections", key=f"open_connections_from_brief_{job_id}"):
                    _navigate("Connections")
                    st.rerun()
        else:
            st.markdown("**Use the AI service or model you choose**")
            st.warning("Uploading this brief or the candidate files below shares their contents with that AI service. Check its privacy and retention terms first. A local model can keep processing on this computer if its server is truly local.")
            st.markdown("Download the brief and upload it, with only the candidate files you choose, to your preferred AI website or local AI tool. Ask it to follow the instructions in the brief, then review every claim and save the approved PDFs below.")
            candidate_files = [str(path) for path in (isolated_master_copy, isolated_german_copy) if path.is_file()]
            st.code("\n".join([*(f"Candidate file: {path}" for path in candidate_files), f"Draft folder: {output_folder}"]), language="text")

    st.markdown("### Save reviewed PDFs for this application")
    st.caption("After reviewing Claude’s drafts and claims audit, upload the final PDFs here. They are stored privately on this computer and attached to the matching Saved RxResume entry when you run the application command.")
    resume_upload = st.file_uploader("Tailored resume PDF", type=["pdf"], key=f"prepared_resume_upload_{job_id}")
    letter_upload = st.file_uploader("Tailored motivation letter PDF", type=["pdf"], key=f"prepared_letter_upload_{job_id}")
    if st.button("Save reviewed PDFs locally", key=f"save_prepared_pdfs_{job_id}"):
        if not resume_upload:
            st.error("Upload the reviewed resume PDF first.")
        else:
            try:
                resume_saved_path = save_prepared_pdf(database_path().parent, job_id, "resume", resume_upload.getvalue(), job=job, language=document_language)
                letter_saved_path = save_prepared_pdf(database_path().parent, job_id, "letter", letter_upload.getvalue(), job=job, language=document_language) if letter_upload else None
                st.session_state[f"prepared_resume_path_{job_id}"] = str(resume_saved_path)
                st.session_state[f"prepared_letter_path_{job_id}"] = str(letter_saved_path) if letter_saved_path else ""
                st.success("Reviewed PDF files saved privately. They will be linked to Reactive Resume when the selected application is prepared.")
            except (OSError, ValueError) as exc:
                st.error(str(exc))
    saved_resume_path = str(st.session_state.get(f"prepared_resume_path_{job_id}") or "")
    saved_letter_path = str(st.session_state.get(f"prepared_letter_path_{job_id}") or "")
    if not saved_resume_path:
        existing_documents = web_pages._drafts.prepared_documents(job_id, database_path().parent)
        saved_resume_path = str(existing_documents["resume"] or "")
        if not saved_letter_path:
            saved_letter_path = str(existing_documents["letter"] or "")
    if saved_resume_path:
        st.caption("Saved resume: " + saved_resume_path)
        if saved_letter_path:
            st.caption("Saved motivation letter: " + saved_letter_path)

    web_pages.desk_ats_check(
        desk_ctx,
        job,
        {"resume": resume_upload, "letter": letter_upload},
        {"resume": saved_resume_path, "letter": saved_letter_path},
    )

    st.markdown("### Your next step")
    if not profile_ready:
        st.warning("Add your name and email first. The setup asks for contact details once and keeps them on this computer.")
        web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), "hirondesk apply profile setup", key=f"desk_profile_setup_{job_id}", interactive=True, title="Contact profile setup")
    st.markdown(f"**{html_lib.escape(str(job.get('title') or 'Untitled role'))}** at **{html_lib.escape(str(job.get('company') or 'Company not listed'))}**")
    if not os.environ.get("RXRESUME_API_KEY") or not os.environ.get("RXRESUME_WRITE_API_KEY"):
        st.warning("Reactive Resume read and application-tracking keys must be available in the project .env before this flow can start.")
    st.caption("The job record stays in the local database. Only the Reactive Resume tracker entry for this one role is created or updated.")
    if saved_resume_path:
        local_doc_command = f'application-autopilot apply start {job_id} --resume-pdf "{saved_resume_path}"'
        if saved_letter_path:
            local_doc_command += f' --letter-pdf "{saved_letter_path}"'
        web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), local_doc_command, key=f"desk_apply_pdf_{job_id}", interactive=True, title=f"Apply · job {job_id}")
        st.caption("This uses your reviewed local PDFs, stores the same files in the local run record, and attaches them to a new or compatible Saved RxResume entry before opening the employer form.")
    else:
        angle_resume_id = str(angle_choice.get("resume_id") or "").strip() or "RESUME_ID"
        angle_letter_id = str(angle_choice.get("letter_id") or "").strip() or "LETTER_ID"
        web_pages.command_block(
            SimpleNamespace(project_root=PROJECT_ROOT),
            f"application-autopilot apply start {job_id} --resume-id {angle_resume_id} --letter-id {angle_letter_id}",
            key=f"desk_apply_ids_{job_id}",
            interactive=True,
            title=f"Apply · job {job_id}",
            runnable=angle_resume_id != "RESUME_ID" and angle_letter_id != "LETTER_ID",
        )
        if angle_resume_id != "RESUME_ID":
            st.caption(f"The resume ID comes from the {angle_choice['resolved']['profile']['label']} angle on the Positioning page.")
        st.caption("RESUME_ID and LETTER_ID are placeholders. Before pasting the command, replace them with the IDs shown by `application-autopilot rx resumes` and `application-autopilot rx letters` in Terminal. Or upload your tailored reviewed PDFs above; the local-PDF command will use their saved file paths for you.")
    st.info(f"After you paste the command into Terminal and press Return, check the company and role it prints. When Terminal asks `Continue with job {job_id}? Type APPLY {job_id}:`, type exactly `APPLY {job_id}` and press Return. This starts preparation and opens the employer site; it does not submit the application.")
    with st.expander(f"Terminal walkthrough for job {job_id}: prompts and what they mean", expanded=True):
        st.markdown(
            f"**1 · Confirm you have the right job.** Type `APPLY {job_id}` only after the company, role, language and posting link printed above it all look right. This is permission to prepare this one job, save/link its PDFs in RxResume, and open the employer site. It is **not** the employer’s Submit button. If the details are wrong, type `CANCEL` and press Return; Terminal will say no application was opened."
        )
        st.markdown(
            f"**2 · Follow any extra safety prompts.** If Terminal asks `LINK DOCS {job_id}`, confirm adding the selected PDFs to the existing Saved RxResume entry. If it finds one clear Apply action, check the employer website it prints before typing `OPEN APPLICATION {job_id}`. `FILL {job_id}` fills only empty, clearly labelled contact fields. `ATTACH {job_id}` adds the selected PDFs to the employer’s form; if you skip it, attach them yourself in the browser."
        )
        st.markdown(
            f"**3 · Work in the visible employer browser.** Sign in yourself if needed. When asked, press Return after the application form is open so Hirondesk can inspect it. Complete missing fields, legal choices and verification steps yourself. A new question pauses the run and is added to the Answer library; answer and approve it there before starting this job again."
        )
        st.markdown(
            f"**4 · Submit only after your final review.** At the final review prompt, check the employer, role, website, every answer and both files. If RxResume has saved answer drafts, enter them on the employer site first, then type `ANSWERS SENT {job_id}` when asked. The final `SUBMIT {job_id}` prompt is the one that authorizes clicking the employer’s Submit button."
        )
        st.markdown(
            "**How to read the ending:** `Employer confirmation detected` means the submission was confirmed and Hirondesk updated the same RxResume entry to Applied, then checked its attachments. `The submission result is uncertain` means check the employer site or email and do not submit again yet; RxResume stays Saved. `Reactive Resume needs attention` means the employer submission was confirmed but the tracker update needs repair; use the job-specific `hirondesk apply sync` command shown in Terminal. If Terminal says the run stopped or no employer page was opened, no employer application was submitted by this run."
        )
    st.button("Open your permanent answer library", on_click=_navigate, args=("Answer library",), key="application_desk_open_answer_library")


def _workflow_guide_tab() -> None:
    st.caption("Use this guide when you are unsure where to click, when to open Terminal, what Python does, how AI fits in, or when your documents reach Reactive Resume.")
    with st.expander("Starting the workspace: when to use Terminal", expanded=False):
        st.markdown(
            "**If the dashboard is already open, you can stay in the browser.** For normal job searching, reviewing, and moving selected jobs, use the dashboard buttons. "
            "Terminal is only needed to start the local dashboard, do the one-time browser/contact setup, optionally sign in to Claude Code, and run the exact command shown for one application."
        )
        st.markdown("**To start the dashboard on this Mac:** open Terminal and run these lines:")
        st.code(f'cd "{PROJECT_ROOT}"\n./run.sh', language="bash")
        st.caption("Leave that Terminal window open while using the dashboard. Open the local address it prints (usually http://localhost:8501). Press Control+C in that same window when you want to stop the dashboard.")
        with st.expander("Only if this computer has not been set up for the browser flow yet"):
            st.markdown("If browser-assisted applications are unavailable or the dashboard asks you to refresh browser support, rerun the installer:")
            st.code(f'cd "{PROJECT_ROOT}"\n./install.sh', language="bash")
            web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), "hirondesk apply profile setup", key="guide_profile_setup", interactive=True, title="Contact profile setup")
            st.caption("On macOS 13, if Playwright cannot install Chromium, Hirondesk can use Google Chrome when it is installed. Otherwise the dashboard will explain that browser-assisted applications are unavailable. The private contact setup is needed before an application and can be edited locally. Use only the exact job-specific command shown in the dashboard.")

    st.markdown("### The complete path")
    steps = [
        ("1", "Set up", "Profile, languages, search terms and connections"),
        ("2", "Discover", "Python searches selected sources when you ask"),
        ("3", "Select", "Compare, shortlist and organize roles"),
        ("4", "Prepare", "Create one private, role-specific brief"),
        ("5", "Review", "Approve answers and accurate PDFs"),
        ("6", "Apply", "Python opens one visible application"),
        ("7", "Track", "RxResume keeps documents and outcome"),
    ]
    flow_html = ['<div class="autopilot-workflow-map">']
    for index, (number, title, note) in enumerate(steps):
        flow_html.append(
            '<div class="autopilot-workflow-node">'
            f'<span class="autopilot-workflow-number">{number}</span>'
            f'<strong>{html_lib.escape(title)}</strong>'
            f'<small>{html_lib.escape(note)}</small>'
            '</div>'
        )
        if index < len(steps) - 1:
            flow_html.append('<div class="autopilot-workflow-arrow" aria-hidden="true">→</div>')
    flow_html.append('</div>')
    st.markdown("".join(flow_html), unsafe_allow_html=True)
    st.caption("You make every job choice and final submission decision. Python collects and organizes; your selected AI provider can help draft documents; Reactive Resume tracks applications and holds their attachments.")

    st.markdown("### Step-by-step")
    guide_steps = [
        (
            "01 · Open the workspace",
            "Do this once when starting the local app. If the dashboard is already open, stay in the browser; you do not need Terminal for everyday search or review.",
            "The Streamlit dashboard is the main workspace. Terminal is used for initial setup and the one-job application command, which keeps the browser session visible and reviewable.",
        ),
        (
            "02 · Confirm your profile and connections",
            "Use **Candidate profile** to choose English or German and review your experience, language levels and editable skill phrases. Use **Sources & settings** for search terms, boards and feeds. Use **Connections** and **System & sync** to check account links.",
            "Before an application, the private contact profile needs your name and email. If it is not ready, the Application desk shows the Terminal command `hirondesk apply profile setup`. Contact details are stored locally by default. When you approve an employer form or submission, the selected answers and documents are sent to that employer. Reactive Resume receives only the tracker entry and the PDFs you chose for that role, never your answer library.",
        ),
        (
            "03 · Find jobs with Python",
            "Open **Discover jobs**, choose a city, country, regional remote, or worldwide remote scope, enter a location when needed, then select your role phrases and any CV skills/software. Choose sources and press **Run Python scan**. Searches run only when you press the button.",
            "Python reads selected public APIs, company boards, feeds and EnglishJobs.de listings. For Google or another portal, open its search page, copy original employer posting URLs into the multi-link table under Discover jobs, and choose AI scrape. Python checks robots.txt and fetches permitted public pages; with your consent, the selected AI provider extracts the employer, title, location, work setup, employment type, date and description. Each click handles up to 15 links, one at a time with a short pause, and the next click continues the queue. Claude Code uses your signed-in Claude account; an OpenAI-compatible provider uses the configured endpoint and may require its own key. Results are previews until you select cards and add them to the pipeline or shortlist. Hirondesk does not scrape Google's result page.",
        ),
        (
            "04 · Review and organize roles",
            "Use **Job overview** to see all roles and their current stages. Use **Rank & shortlist** to compare job descriptions with evidence from your CV. Use the board in **Application desk** to move several selected jobs together, reject them, mark them not interested or remove local records.",
            "Yellow means possible duplicate; check the employer, title, location and posting date before keeping both. A recent application color takes priority: green for less than two months, red from two to less than six months. Blue means a role is in your pipeline but you have not applied. These colors are review cues; your explicit rejection and six-month reapply checks still control the workflow.",
        ),
        (
            "05 · Check the Answer library before tailoring",
            "Open **Answer library** and focus the table on approved answers, answers to review or questions awaiting your answer. Review language pairs and approve only answers that are accurate. Similar questions that need opposite answers belong in different rows.",
            "Only an exact approved answer in the posting's language can be reused. If an application reveals a new question, the process pauses. Add a definite answer, choose its category and language, translate/review the pair if needed, and check the final approval box before continuing.",
        ),
        (
            "06 · Create a brief and use your AI",
            "Move one role to **Shortlist** or **Prepare**, then open **Application desk** and select that one job. Choose the language and click **Create AI brief**. Choose the general option to download it for a service/model of your choice, or Claude Code for its isolated local workspace.",
            "The brief is created locally and includes the posting, selected profile facts and only approved answers in that language. Uploading it to a remote AI service shares that content with the provider. Ask your chosen AI to return a tailored CV, a motivation letter and a claims audit. Check every date, skill, metric, certification and statement against your real experience. Do not use a draft until you are satisfied it is accurate.",
        ),
        (
            "07 · Save reviewed PDFs",
            "In **Application desk**, upload the reviewed resume PDF and, if you created one, the reviewed motivation-letter PDF. Click **Save reviewed PDFs locally**. The page then shows the exact command for this job.",
            "The local copies stay private in the Hirondesk data folder. When you run the command, Hirondesk attaches those PDFs (and selected Reactive Resume document IDs when used) to that job's Saved Reactive Resume entry and reads the entry back to verify the files. It will not replace a conflicting existing attachment; it stops and asks you to review that tracker record.",
        ),
        (
            "08 · Start one application from Terminal",
            "Copy the exact command shown on **Application desk** and run it in Terminal. For local PDFs it looks like `application-autopilot apply start JOB_ID --resume-pdf \"/path/to/resume.pdf\" --letter-pdf \"/path/to/letter.pdf\"`. Type the requested `APPLY JOB_ID` only after checking the employer and role.",
            "The Python application runner checks prior applications and rejected status, creates or links the Saved RxResume entry, attaches and verifies the chosen PDFs, then opens the employer site in a visible browser. You sign in yourself, review the form, and confirm any clearly labelled Apply action. Contact fields are filled only when clearly identified; legal/consent choices and verification challenges stay with you.",
        ),
        (
            "09 · Finish and verify tracking",
            "Complete the employer form. If an unfamiliar question appears, answer it in the library and get it approved before restarting. Review the final page, role, website and files. Type `SUBMIT JOB_ID` only when you want to submit.",
            "After a clear employer confirmation, Hirondesk records the attempt locally, moves the same Reactive Resume entry from Saved to Applied, then reads it back and verifies that the resume and (if supplied) motivation letter are still attached. The final tracker record therefore contains both the outcome and the tailored application documents. If confirmation is unclear, the local record is marked uncertain and RxResume stays Saved; check the employer site or email before resolving it. The Application desk shows commands to sync a confirmed result if the tracker update needs attention.",
        ),
    ]
    for title, user_action, system_action in guide_steps:
        with st.container(border=True):
            st.markdown(f"#### {title}")
            action_col, system_col = st.columns(2)
            action_col.markdown("**What you do**")
            action_col.write(user_action)
            system_col.markdown("**What the app does**")
            system_col.write(system_action)

    st.markdown("### When to use each tool")
    tool_rows = [
        {"Tool": "Dashboard", "Use it for": "Search controls, selecting jobs, matching, pipeline stages, answer review, language/profile review, PDFs and setup health."},
        {"Tool": "Python", "Use it for": "Public source searches on demand, safe job-page reading, matching helpers and the one-job application runner. You do not need to write Python for normal use."},
        {"Tool": "Terminal", "Use it for": "Starting the dashboard, one-time browser/profile setup, signing into Claude Code, and running the exact `apply start` command displayed for a selected job."},
        {"Tool": "Your AI provider", "Use it for": "Drafting a role-specific CV and motivation letter from the prepared brief, then producing a claims audit. You review and upload the final PDFs."},
        {"Tool": "Reactive Resume", "Use it for": "Your original resume/letter library plus the application tracker. Each job's Saved entry receives the reviewed application PDFs; a verified submission moves that entry to Applied."},
    ]
    st.dataframe(tool_rows, hide_index=True, width="stretch")

    st.markdown("### Color guide")
    st.markdown(
        "⭐ **Light orange** — starred: a role you are very excited about. Always shown on top and before every other color.  "
        "🟩 **Light green** — applied within the last two calendar months.  "
        "🟥 **Light red** — applied from two up to (but not including) six months ago.  "
        "🟨 **Light yellow** — a possible duplicate needs review.  "
        "🟦 **Light blue** — already in the pipeline and not yet applied."
    )
    st.caption("When multiple cues apply, a recent application color is shown before duplicate or pipeline colors. Six months after an application, the recent-application tint ends; other duplicate and pipeline signals can then show again.")

    st.markdown("### Where to find things in this workspace")
    workspace_rows = [
        {"Section": "Home", "Tab": "Command center", "Purpose": "Today's focus: roles to triage, follow-ups, deadlines, interviews, integrity warnings, funnel and best next roles."},
        {"Section": "Home", "Tab": "Command center → How Hirondesk works", "Purpose": "A plain-language map of the full process, dashboard pages, tools and color signals."},
        {"Section": "Find", "Tab": "Discover jobs", "Purpose": "Select location, search phrases, skills, public sources and job cards."},
        {"Section": "Find", "Tab": "Discover jobs → Saved for later", "Purpose": "Postings you found but are not ready to decide on: kept out of every working list, with a reminder date and a note, until you bring them back or drop them."},
        {"Section": "Find", "Tab": "Rank & shortlist", "Purpose": "Ranked list or job cards with CV evidence; transparent review-priority score, deal-breakers, language gate, deadlines and posting integrity; batch shortlist."},
        {"Section": "Find", "Tab": "Job overview", "Purpose": "One searchable table of all roles with stage, application date, color signal and tracker state."},
        {"Section": "Apply", "Tab": "Application desk", "Purpose": "Board: every role by stage; move several together, reject or archive old records. Prepare & apply · batch mode: select several roles, Claude drafts CV + letter for each in a background queue, you review, edit and approve PDFs. Detail mode: integrity gate, brief, PDFs, ATS check and the one-job command."},
        {"Section": "Apply", "Tab": "Apply now", "Purpose": "Every role with a reviewed CV and letter, in your order. Reorder, tick the ones to send and start them one after another in Terminal with the usual APPLY/SUBMIT confirmations."},
        {"Section": "Apply", "Tab": "Answer library", "Purpose": "Keep bilingual application answers, review new questions and approve exact reuse."},
        {"Section": "Apply", "Tab": "Follow-ups", "Purpose": "Silent applications and finished interviews with editable follow-up / thank-you drafts. You send them yourself."},
        {"Section": "Apply", "Tab": "Interview prep", "Purpose": "Private STAR story bank, likely questions per posting, gaps and a prep pack for a mock interview with your AI of choice."},
        {"Section": "Grow", "Tab": "Applications & insights", "Purpose": "Review imported Reactive Resume history, stats and missing original posting links."},
        {"Section": "Grow", "Tab": "Reports & salary", "Purpose": "Offline HTML dashboard export and bring-your-own-data salary benchmarks."},
        {"Section": "Grow", "Tab": "Skill intelligence", "Purpose": "Skill demand, gap heatmap, prioritised learning plan and study log."},
        {"Section": "Setup", "Tab": "Positioning", "Purpose": "Optional primary and adjacent-career profiles, automatic job matching, per-role overrides, and per-profile base CVs."},
        {"Section": "Setup", "Tab": "Candidate profile", "Purpose": "Review English/German profile wording, languages and skills."},
        {"Section": "Setup", "Tab": "Sources & settings", "Purpose": "Add/remove search terms, save company boards and configure public feeds."},
        {"Section": "Setup", "Tab": "Connections", "Purpose": "Choose an AI provider and check optional Claude Code sign-in."},
        {"Section": "Setup", "Tab": "System & sync", "Purpose": "Check local setup health, AI status and send selected roles to Reactive Resume."},
    ]
    st.dataframe(workspace_rows, hide_index=True, width="stretch")
    st.info("The full printable/readable guide is also saved in the project as `docs/WORKSPACE_GUIDE.md`.")


def _clear_pending_application_form_state() -> None:
    job_id = st.session_state.pop("_autopilot_reset_application_form", None)
    if job_id is None:
        return
    for suffix in ("applied_on", "application_reference", "application_note", "application_confirmed"):
        st.session_state.pop(_stable_widget_key(f"saved_{suffix}", str(job_id)), None)


def _clear_pending_duplicate_selection() -> None:
    job_id = st.session_state.pop("_autopilot_deselect_duplicate_job", None)
    if job_id is not None:
        st.session_state.pop(_selection_key({"id": int(job_id)}), None)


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


def _current_page() -> str:
    page = st.session_state.get("autopilot_page")
    if not page:
        slug = str(st.query_params.get("page", "") or "")
        page = next((name for name in (*PAGE_NAMES, *PAGE_ALIASES) if _page_slug(name) == slug), "Command center")
        if page == "Saved for later":
            st.session_state["open_saved_for_later"] = True
        if page == "How it works":
            st.session_state["open_how_it_works"] = True
    page = PAGE_ALIASES.get(page, page)
    if page not in PAGE_NAMES:
        page = "Command center"
    st.session_state["autopilot_page"] = page
    return page


BRAND_DIR = Path(__file__).with_name("resources") / "brand"


def _brand_image(name: str) -> str:
    """A logo file from resources/brand as a data URI, for HTML in the page."""
    return "data:image/svg+xml;base64," + base64.b64encode((BRAND_DIR / name).read_bytes()).decode("ascii")


def _sidebar(page: str, jobs: list[dict], hidden_duplicates: list[dict], counts: dict, badges: dict[str, int]) -> None:
    with st.sidebar:
        st.markdown(
            f'<div class="ap-brand"><img class="ap-brand-logo" src="{_brand_image("hirondesk-logo-on-dark.svg")}" alt="Hirondesk">'
            '<div class="ap-brand-sub">Free · runs on your computer</div></div>',
            unsafe_allow_html=True,
        )
        query = st.text_input("Quick find", placeholder="🔍  Find a role or company", key="sidebar_quick_find", label_visibility="collapsed")
        if query.strip():
            needle = query.casefold().strip()
            hits = [job for job in jobs if needle in f"{job.get('title')} {job.get('company')} {job.get('location')}".casefold()][:6]
            if not hits:
                st.caption("No saved role matches.")
            for job in hits:
                title = html_lib.escape(str(job.get("title") or "Untitled role"))
                link = str(job.get("url") or "")
                title_html = f'<a href="{html_lib.escape(link)}" target="_blank" rel="noopener noreferrer">{title}</a>' if link.startswith(("http://", "https://")) else title
                st.markdown(
                    f'<div class="ap-quick-hit">{title_html}<br><small>{html_lib.escape(str(job.get("company") or ""))} · '
                    f'{html_lib.escape(STATUS_LABELS.get(str(job.get("status") or ""), str(job.get("status") or "")))} · #{int(job["id"])}</small></div>',
                    unsafe_allow_html=True,
                )
        for section, pages in NAV_SECTIONS:
            st.markdown(f'<div class="ap-nav-section">{section}</div>', unsafe_allow_html=True)
            for name, icon in pages:
                badge = badges.get(name, 0)
                label = f"{icon}  {name}" + (f"  ·  {badge}" if badge else "")
                st.button(
                    label,
                    key=f"nav_{_page_slug(name)}",
                    type="primary" if name == page else "secondary",
                    on_click=_navigate,
                    args=(name,),
                    width="stretch",
                )
        total = len(jobs) or 1
        applied = sum(1 for job in jobs if job.get("latest_applied_on") or job.get("status") in {"submitted_verified", "submission_unknown", "screening", "interview", "offer"})
        st.markdown(
            f'<div class="ap-side-progress"><small>Search pulse</small>'
            f'<div class="ap-side-progress-bar"><span style="width:{min(100, round(100 * applied / total))}%"></span></div>'
            f'<small>{counts["discovered"] + counts["reviewing"]} to review · {counts["shortlisted"]} shortlisted · {applied} applied</small></div>',
            unsafe_allow_html=True,
        )
        if hidden_duplicates:
            st.caption(f"{len(hidden_duplicates)} duplicate(s) hidden")
        st.caption("Employer websites handle applications. Only records you select are synced.")
        _sidebar_footer()



# ------------------------------------------------------------------ updates
def _installed_release() -> str | None:
    """The release this copy runs, or None for a development copy (looked up once per session)."""
    if "installed_release" not in st.session_state:
        st.session_state["installed_release"] = app_update.installed_version(PROJECT_ROOT)
    return st.session_state["installed_release"]


def _update_button(tag: str, key: str) -> None:
    """Install `tag` in place: a terminal window opens, stops this page, updates and restarts Hirondesk."""
    allowed, reason = self_update.can_update(PROJECT_ROOT)
    if st.button(f"Update to {tag}", type="primary", key=key, disabled=not allowed, help=reason or None):
        try:
            self_update.start(PROJECT_ROOT, database_path().parent, tag, installed=_installed_release())
        except self_update.UpdateError as exc:
            st.error(f"{exc} You can update by hand in a terminal, in the Hirondesk folder:")
            st.code(self_update.manual_steps(tag), language=None)
        else:
            st.session_state["update_started"] = tag
            st.rerun()


def _sidebar_footer() -> None:
    """Bottom of the sidebar: which version runs, check for a new one, and stop Hirondesk."""
    installed = _installed_release()
    st.divider()
    st.caption(f"Hirondesk {installed}" if installed else "Hirondesk · development copy")
    actions = st.container(horizontal=True)
    if installed and actions.button("Check for updates", key="sidebar_check_updates"):
        state = app_update.check(database_path().parent, force=True)
        missed = app_update.missed_releases(installed, state["releases"])
        st.session_state["manual_update_check"] = True
        st.session_state.pop("update_later", None)
        if state["error"]:
            st.session_state["sidebar_update_message"] = state["error"]
        elif missed:
            st.session_state["sidebar_update_message"] = f"Hirondesk {missed[0]['tag']} is out: see the banner above."
        else:
            st.session_state["sidebar_update_message"] = "You have the latest version."
        st.rerun()
    if actions.button("Quit", key="sidebar_quit"):
        st.session_state["confirm_quit"] = True
    message = st.session_state.get("sidebar_update_message")
    if message:
        st.caption(message)
    if st.session_state.get("confirm_quit"):
        st.caption("Stop Hirondesk? Unsaved text in open forms is lost.")
        confirm = st.container(horizontal=True)
        if confirm.button("Stop", type="primary", key="sidebar_quit_confirm"):
            st.session_state["quitting"] = True
            st.rerun()
        if confirm.button("Cancel", key="sidebar_quit_cancel"):
            st.session_state.pop("confirm_quit", None)
            st.rerun()


def _stopped_page() -> None:
    """Shown after Stop; the dashboard process ends a moment later, so the page can still render."""
    st.markdown("## Hirondesk is stopped")
    st.write("You can close this tab. To start Hirondesk again, use Hirondesk.command (macOS), run.sh or run.ps1.")
    threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGTERM)).start()


@st.cache_resource
def _record_dashboard(data_dir: str, pid: int) -> None:
    """Once per dashboard process: note where it runs, so a second launch reopens it instead of starting another."""
    try:
        launcher.record(Path(data_dir), pid, f"http://127.0.0.1:{st.get_option('server.port')}")
    except OSError:
        pass


def _update_started_notice() -> bool:
    tag = st.session_state.get("update_started")
    if tag:
        st.success(
            f"Updating to Hirondesk {tag} in the window that just opened. This page stops in a moment; "
            "Hirondesk reopens in your browser when the update is done. Your data is not touched."
        )
    return bool(tag)


def _update_banner() -> None:
    """Top of every page: ask once whether to check for updates, then show a new release when there is one."""
    installed = _installed_release()
    if not installed:
        return  # development copy: follows main with git pull
    settings = _load_local_settings()
    choice = settings.get("update_check")
    manual = bool(st.session_state.get("manual_update_check"))  # "Check for updates" in the sidebar
    if choice not in {"on", "off"} and not manual:
        with st.container(border=True):
            st.markdown("**Get new versions of Hirondesk?**")
            st.caption(
                "Once a day Hirondesk can ask GitHub whether a newer release is out. The request contains nothing about "
                "you or your job search (GitHub sees your IP address, like any website you open). You can change this "
                "later in Sources & settings."
            )
            answer = st.container(horizontal=True)
            if answer.button("Yes, check once a day", type="primary", key="update_check_yes"):
                settings["update_check"] = "on"
                _save_local_settings(settings)
                st.rerun()
            if answer.button("No thanks", key="update_check_no"):
                settings["update_check"] = "off"
                _save_local_settings(settings)
                st.rerun()
        return
    if _update_started_notice() or (choice != "on" and not manual):
        return
    state = app_update.cached(database_path().parent) if manual else app_update.check(database_path().parent)
    missed = app_update.missed_releases(installed, state["releases"])
    if not missed or st.session_state.get("update_later") == missed[0]["tag"]:
        return
    with st.container(border=True):
        st.markdown(f"**Hirondesk {missed[0]['tag']} is out** (you have {installed}).")
        actions = st.container(horizontal=True)
        with actions:
            _update_button(missed[0]["tag"], "update_banner_button")
        with actions.popover("What's new"):
            st.markdown(app_update.whats_new(missed))
        if actions.button("Later", key="update_later_button"):
            st.session_state["update_later"] = missed[0]["tag"]  # hidden until the next release or app restart
            st.rerun()


def _updates_settings_section() -> None:
    st.markdown("### Updates")
    installed = _installed_release()
    if not installed:
        st.caption(
            "This is a development copy (its Git folder is not on a release tag), so it never checks for updates: "
            "get the latest code with `git pull`. Installed releases can check GitHub once a day for a newer version."
        )
        return
    settings = _load_local_settings()
    enabled = st.toggle("Check GitHub for a new version once a day", value=settings.get("update_check") == "on",
                        help="Asks GitHub's public API for the latest Hirondesk releases. Nothing about you is sent.")
    if enabled != (settings.get("update_check") == "on"):
        settings["update_check"] = "on" if enabled else "off"
        _save_local_settings(settings)
        st.rerun()
    data_dir = database_path().parent
    state = app_update.check(data_dir, force=True) if st.button("Check now") else app_update.cached(data_dir)
    missed = app_update.missed_releases(installed, state["releases"])
    if _update_started_notice():
        return
    if missed:
        st.info(f"Hirondesk {missed[0]['tag']} is out (you have {installed}).")
        _update_button(missed[0]["tag"], "update_settings_button")
    elif state["checked_at"]:
        st.caption(f"You have Hirondesk {installed}, the latest release.")
    else:
        st.caption(f"You have Hirondesk {installed}. Not checked yet.")
    if state["checked_at"]:
        st.caption("Last checked " + datetime.fromtimestamp(state["checked_at"]).strftime("%d.%m.%Y %H:%M") + ".")
    if state["error"]:
        st.caption(state["error"] + " The last known answer is kept.")
    if state["releases"]:
        latest = state["releases"][0]
        with st.expander(f"What's new in Hirondesk {latest['tag']}"):
            st.markdown(app_update.whats_new([latest]))


def main() -> None:
    _clear_pending_application_form_state()
    _clear_pending_duplicate_selection()
    load_local_environment(PROJECT_ROOT / ".env")
    configured_data = Path(os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR", "").strip() or ".application-autopilot").expanduser()
    if not configured_data.is_absolute():
        configured_data = PROJECT_ROOT / configured_data
    os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = str(configured_data.resolve())
    try:  # Claude Code sessions opened in this folder get /humanizer and application-writing without any setup
        from application_autopilot.project_skills import install as _install_project_skills

        _install_project_skills(PROJECT_ROOT)
    except Exception:
        pass
    st.set_page_config(page_title="Hirondesk", page_icon=str(BRAND_DIR / "hirondesk-icon-128.png"), layout="wide", initial_sidebar_state="expanded")
    _apply_theme()
    if st.session_state.get("quitting"):
        _stopped_page()
        st.stop()
    _record_dashboard(os.environ["APPLICATION_AUTOPILOT_DATA_DIR"], os.getpid())
    all_jobs = web_pages.sort_by_score(SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords), _load_jobs())
    hidden_duplicates = [job for job in all_jobs if job.get("duplicate_of_job_id")]
    later_entries = saved_for_later.load()
    parked = saved_for_later.parked_ids(entries=later_entries)
    # postings saved for later stay in the database but out of every working list
    jobs = [job for job in all_jobs if not job.get("duplicate_of_job_id") and int(job.get("id") or 0) not in parked]
    counts = {status: sum(job.get("status") == status for job in jobs) for status in STATUSES}
    try:
        followups_due = sum(1 for row in web_pages.followup_rows(jobs) if row["action"])
    except Exception:  # a damaged private file must not break navigation
        followups_due = 0
    badges = {
        "Rank & shortlist": counts["discovered"] + counts["reviewing"],
        "Application desk": counts["shortlisted"] + counts["preparing"] + counts["ready_for_review"],
        "Follow-ups": followups_due,
        "Interview prep": counts["interview"],
        "Discover jobs": len(saved_for_later.due(later_entries)),
    }
    try:
        badges["Apply now"] = len(web_pages._apply_queue.ready_jobs(
            [job for job in jobs if job.get("status") in web_pages.READINESS_STATUSES],
            web_pages.doc_states([job for job in jobs if job.get("status") in web_pages.READINESS_STATUSES]),
        ))
    except Exception:
        pass
    page = _current_page()
    _sidebar(page, jobs, hidden_duplicates, counts, badges)
    ctx = SimpleNamespace(
        status_labels=STATUS_LABELS,
        project_root=PROJECT_ROOT,
        navigate=_navigate,
        move_jobs_to=_move_jobs_to,
        load_activity=lambda limit=6: _load_activity(limit=limit),
        search_keywords=_search_keywords,
        render_cards=_match_cards_view,
        render_guide=_workflow_guide_tab,
        nav_sections=NAV_SECTIONS,
    )

    web_pages.usage_header(ctx)
    _update_banner()

    notice = st.session_state.pop("stage_move_notice", "")
    if notice:
        st.warning(notice)

    rx_snapshot = {}
    if page in {"Command center", "Applications & insights", "Discover jobs"}:
        rx_snapshot = get_rxresume_application_snapshot()

    if page == "Command center":
        web_pages.command_center(ctx, jobs, len(hidden_duplicates), rx_snapshot)
    elif page == "Job overview":
        _job_overview_tab(all_jobs)
    elif page == "Applications & insights":
        _application_insights_tab(rx_snapshot)
    elif page == "Discover jobs":
        _discovery_workspace_tab(rx_snapshot, all_jobs, later_entries)
    elif page == "Rank & shortlist":
        web_pages.rank_and_triage(ctx, jobs, hidden_duplicates)
    elif page == "Application desk":
        _application_desk_page(jobs, hidden_duplicates)
    elif page == "Apply now":
        web_pages.apply_now_page(ctx, jobs)
    elif page == "Answer library":
        _answer_library_tab(jobs)
    elif page == "Follow-ups":
        web_pages.followups_page(ctx, jobs)
    elif page == "Interview prep":
        web_pages.interview_prep_page(ctx, jobs)
    elif page == "Reports & salary":
        web_pages.reports_and_salary(ctx, jobs)
    elif page == "Skill intelligence":
        _skill_intelligence_tab(jobs)
    elif page == "Positioning":
        web_pages.positioning_page(ctx, jobs)
    elif page == "Candidate profile":
        _candidate_tab(jobs)
    elif page == "Connections":
        _connections_tab()
        web_pages.setup_check_panel(ctx)
        web_pages.claude_usage_panel(ctx)
    elif page == "Sources & settings":
        _sources_settings_tab()
        _source_adapter_cards()
        _updates_settings_section()
    elif page == "System & sync":
        _infrastructure_tab(all_jobs)


if __name__ == "__main__":
    main()
