"""Pipeline board: jobs in lanes by stage."""

from __future__ import annotations

import streamlit as st

from application_autopilot import web_pages
from application_autopilot.db import STATUSES
from application_autopilot.web_common import PROJECT_ROOT, STATUS_LABELS
from application_autopilot.web_job_cards import (
    _render_hidden_duplicate_list,
    _render_integration_actions,
    _render_job_card,
    _selected_jobs,
    _selection_key,
)


PIPELINE_LANES = (
    ("New & review", ("discovered", "reviewing")),
    ("Shortlisted", ("shortlisted",)),
    ("Preparing", ("preparing", "ready_for_review")),
    ("Applied", ("submitted_verified", "submission_unknown")),
    ("Hiring process", ("screening", "interview", "offer")),
    ("Saved in RxResume", ("rxresume_saved",)),
    ("Outcomes", ("rejected", "not_interested", "closed")),
)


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
