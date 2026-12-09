"""Discover jobs: search phrases and job families, places, scanning job sources, and saved-for-later jobs."""

from __future__ import annotations

import html as html_lib
import os
import time
from datetime import date
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit

import streamlit as st

from application_autopilot import job_portals, saved_for_later, web_pages
from application_autopilot.ai_job_extraction import JobExtractionError, extract_public_job_posting_with_ai
from application_autopilot.ai_provider import provider_label, provider_status
from application_autopilot.application_answers import parse_question_phrasings
from application_autopilot.application_insights import (
    get_rxresume_application_snapshot,
    import_linked_applications,
    imported_application_ids,
)
from application_autopilot.cli import _platform_search_url
from application_autopilot.db import (
    allow_early_reapply,
    canonicalize_url,
    connect,
    database_path,
    delete_jobs,
    log_activity,
    update_status,
    upsert_job,
)
from application_autopilot.deduplication import add_months, same_role
from application_autopilot.fit_ranking import load_ranking_preferences
from application_autopilot.location_search import (
    chip_label,
    country_places,
    display_place,
    get_place,
    place_aliases,
    place_label,
    place_options_for_countries,
    selected_places as resolve_selected_places,
)
from application_autopilot.matching import load_candidate_evidence
from application_autopilot.search_preferences import (
    LANGUAGE_NAMES,
    excluded_title_hits,
    family_languages,
    load_role_families,
    unique_phrases,
)
from application_autopilot.sources import (
    BOARD_PROVIDERS,
    SourceError,
    arbeitnow_job_record,
    arbeitnow_search_jobs,
    englishjobs_search_jobs,
    greenhouse_jobs,
    hiringcafe_job_details,
    hiringcafe_job_record,
    hiringcafe_search_jobs,
    public_job_feed,
    read_public_job_posting_page,
    scrape_job_posting_url,
)
from application_autopilot.web_common import (
    PROJECT_ROOT,
    STATUS_LABELS,
    _application_is_rejected,
    _load_local_settings,
    _load_skill_learning,
    _navigate,
    _preferred_ai_provider,
    _rxresume_status_key,
    _save_local_settings,
    _save_setting_changes,
    _stable_widget_key,
    _timestamp_date,
)
from application_autopilot.web_job_cards import (
    _application_url_key,
    _log_event,
    _move_jobs_to,
    _reapply_confirmed_keys,
    _reapply_key,
    _record_matches_search,
    _render_job_card,
    _save_manual_job,
    _selected_jobs,
    _selection_key,
    _set_selection,
)
from application_autopilot.web_jobs import _preview_job
from application_autopilot.web_search import (
    SEARCH_CONFIG,
    _built_in_search_keywords,
    _family_terms_for,
    _search_country_codes,
    _search_keywords,
)


def _application_may_be_a_prior_attempt(application: dict) -> bool:
    status = str(application.get("status") or "").strip().casefold().replace(" ", "_")
    return status not in {"", "saved", "draft", "new", "wishlist", "interested"}


def _application_is_active(application: dict) -> bool:
    return _rxresume_status_key(application) in {"screening", "interview", "interviewing", "offer", "offered"}


def _same_role_in_rxresume(job: dict, application: dict) -> bool:
    return same_role(job, {**application, "title": application.get("role") or application.get("title") or ""})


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
    new_terms = set(_family_terms_for(selected_families, settings))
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
        item for item in unique_phrases([*_search_keywords(), *_family_terms_for(selected_families)])
        if item.casefold() in selected_terms_casefold
    ]
    _save_setting_changes(selected_search_phrases=phrases)
    for term in new_terms - old_terms:  # phrases a family just added show as ticked
        st.session_state[_stable_widget_key("scan_term", term.casefold())] = True


def _on_role_families_change() -> None:
    previous_families = list(_load_local_settings().get("selected_role_families", []))
    selected_families = list(st.session_state.get("discovery_role_families") or [])
    _apply_family_selection(previous_families, selected_families, set(_family_terms_for(previous_families)))


def _on_search_countries_change() -> None:
    """Countries also decide the languages of the job family titles: swap them in the search phrases."""
    families = list(_load_local_settings().get("selected_role_families", []))
    old_terms = set(_family_terms_for(families))
    _save_setting_changes(search_countries=list(st.session_state.get("discovery_search_countries") or []))
    if families:
        _apply_family_selection(families, families, old_terms)


def _family_languages_caption(settings: dict) -> str:
    languages = family_languages(_search_country_codes(settings))
    if languages is None:
        return ("Titles in every language are added. Choose the countries you are looking in, further down, "
                "to keep only English and the languages of those countries.")
    names = [LANGUAGE_NAMES["en"], *sorted(LANGUAGE_NAMES.get(item, item) for item in languages - {"en", "any"})]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"Titles in {listed} are added: English, plus the languages of the countries you are looking in."


def _role_families_editor(settings: dict) -> None:
    """Discover jobs: choose job families; creating and deleting families is one step further, under a toggle."""
    from application_autopilot.search_preferences import add_custom_family, hidden_builtin_families, remove_family, restore_builtin_families

    families = load_role_families()
    family_by_id = {str(item["id"]): item for item in families}
    previous_families = [item for item in settings.get("selected_role_families", []) if item in family_by_id]
    label = f"👥 Job families · {len(previous_families)} in your search" if previous_families else "👥 Job families · pick the kinds of roles you want"
    with st.expander(label, expanded=False):
        st.caption("A **job family** groups the usual job titles for one kind of work. Pick the families you want: "
                   "their titles are added to your search phrases below, where you can still untick any of them.")
        st.multiselect(  # saved by _on_role_families_change
            "Job families in my search",
            options=list(family_by_id),
            default=previous_families,
            format_func=lambda family_id: str(family_by_id[family_id].get("name") or family_id),
            key="discovery_role_families",
            on_change=_on_role_families_change,
            placeholder="Choose one or more job families",
        )
        st.caption(_family_languages_caption(settings))
        if not st.toggle("Manage job families: create your own, or delete one", key="family_manage"):
            return
        for family in families:
            family_id = str(family["id"])
            by_language = family.get("terms_by_language", {})
            titles = " · ".join(
                (f"{LANGUAGE_NAMES.get(language, language)}: " if language != "any" else "") + ", ".join(phrases)
                for language, phrases in by_language.items() if phrases
            )
            name_col, remove_col = st.columns([0.85, 0.15], vertical_alignment="center")
            name_col.markdown(
                f"**{html_lib.escape(str(family.get('name') or family_id))}**" + (" · *yours*" if family.get("custom") else "")
                + (f" — {html_lib.escape(str(family.get('description')))}" if family.get("description") else "")
                + f"<br><span class='autopilot-card-meta'>{html_lib.escape(titles)}</span>",
                unsafe_allow_html=True,
            )
            removal_help = ("Deletes this family you created." if family.get("custom")
                            else "Hides this built-in family. You can bring it back below.")
            if remove_col.button("Delete", key=f"family_remove_{family_id}", help=removal_help):
                old_terms = set(_family_terms_for(previous_families))
                remove_family(family_id)
                st.session_state.pop("discovery_role_families", None)
                _apply_family_selection(previous_families, [item for item in previous_families if item != family_id], old_terms)
                st.rerun()
        hidden = hidden_builtin_families()
        if hidden and st.button(f"↩️ Bring back {len(hidden)} deleted built-in famil{'y' if len(hidden) == 1 else 'ies'}", key="family_restore"):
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
                old_terms = set(_family_terms_for(previous_families))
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
        on_change=_on_search_countries_change,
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
