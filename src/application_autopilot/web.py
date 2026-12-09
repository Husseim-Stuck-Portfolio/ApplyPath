from __future__ import annotations

import base64
import html as html_lib
import os
import shutil
import signal
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import streamlit as st

from application_autopilot import job_portals, saved_for_later
from application_autopilot.cli import _platform_search_url
from application_autopilot.application_insights import (
    get_rxresume_application_snapshot,
)
from application_autopilot.application_answers import (
    normalize_question,
    save_translation_drafts,
)
from application_autopilot.config import load_local_environment
from application_autopilot.db import (
    STATUSES,
    connect,
    database_path,
    get_job,
    log_activity,
    update_status,
    upsert_job,
)
from application_autopilot.matching import load_candidate_evidence
from application_autopilot.translation import translate_application_answers_batch
from application_autopilot.sources import (
    HIRINGCAFE_SEARCH_SCOPES,
    SourceError,
    arbeitnow_job_record,
    arbeitnow_search_jobs,
    BOARD_PROVIDERS,
    greenhouse_jobs,
    portal_results_jobs,
    hiringcafe_job_details,
    hiringcafe_job_record,
    hiringcafe_search_jobs,
    lever_jobs,
)
from application_autopilot import ui_theme as ui
from application_autopilot import launcher
from application_autopilot import self_update
from application_autopilot import update as app_update
from application_autopilot import web_pages
from application_autopilot.web_common import (
    NAV_SECTIONS,
    PAGE_ALIASES,
    PAGE_NAMES,
    PROJECT_ROOT,
    STATUS_LABELS,
    _load_local_settings,
    _navigate,
    _page_hero,
    _page_slug,
    _save_local_settings,
    _stable_widget_key,
)
from application_autopilot.views.guide import _workflow_guide_tab
from application_autopilot.views.connections import _connections_tab
from application_autopilot.views.insights import _application_insights_tab
from application_autopilot.web_search import (
    SEARCH_CONFIG,
    _search_keywords,
)
from application_autopilot.views.answers import _answer_library_tab
from application_autopilot.views.candidate import _candidate_tab
from application_autopilot.views.sources import _sources_settings_tab
from application_autopilot.views.skills import _skill_intelligence_tab
from application_autopilot.web_jobs import (
    _load_jobs,
)
from application_autopilot.views.application_desk import _application_desk_tab
from application_autopilot.views.job_overview import _job_overview_tab
from application_autopilot.web_job_cards import (
    _load_activity,
    _log_event,
    _match_summary,
    _move_jobs_to,
    _record_matches_search,
    _render_hidden_duplicate_list,
    _render_integration_actions,
    _render_job_card,
    _render_match_details,
    _save_manual_job,
    _selected_jobs,
    _selection_key,
)
from application_autopilot.views.discover import _discovery_workspace_tab
from application_autopilot.views.pipeline import _pipeline_board_tab
from application_autopilot.views.infrastructure import _infrastructure_tab


def _apply_theme() -> None:
    ui.apply_theme()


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


DIRECT_STAGE_ACTIONS = (
    ("Send to review", "reviewing"),
    ("Shortlist", "shortlisted"),
    ("Start preparing", "preparing"),
    ("Ready for review", "ready_for_review"),
    ("Close locally", "closed"),
    ("Mark rejected", "rejected"),
    ("Not interested", "not_interested"),
)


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
            self_update.start(PROJECT_ROOT, database_path().parent, tag, installed=_installed_release(),
                              port=int(st.get_option("server.port")))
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
    version = f"Hirondesk {installed}" if installed else "Hirondesk · development copy"
    st.markdown(f"<div class='ap-sidebar-meta'>{html_lib.escape(version)}</div>", unsafe_allow_html=True)
    actions = st.container(horizontal=True, horizontal_alignment="center")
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
        st.markdown(f"<div class='ap-sidebar-meta'>{html_lib.escape(str(message))}</div>", unsafe_allow_html=True)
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
        st.success(f"Updating to Hirondesk {tag} in the window that just opened. This page comes back by itself.")
        # Covers the page (and Streamlit's "Connection error" box) until the new version answers, then reloads.
        import streamlit.components.v1 as components

        components.html(self_update.overlay_html(tag), height=0)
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
