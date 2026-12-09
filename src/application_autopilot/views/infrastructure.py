"""Infrastructure: the local workspace, AI on this computer, the application tracker, sync progress and recent events."""

from __future__ import annotations

import html as html_lib
import os
import platform

import streamlit as st

from application_autopilot import web_pages
from application_autopilot.ai_provider import provider_label, provider_status
from application_autopilot.db import connect, database_path
from application_autopilot.matching import load_candidate_evidence
from application_autopilot.web_common import PROJECT_ROOT, _candidate_profile_path, _page_hero
from application_autopilot.web_job_cards import (
    _load_activity,
    _render_hidden_duplicate_list,
    _render_integration_actions,
    _render_job_card,
    _selected_jobs,
    _selection_key,
    _set_selection,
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
