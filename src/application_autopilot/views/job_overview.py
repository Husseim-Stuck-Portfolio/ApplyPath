"""Job overview: every saved job, grouped by where it stands."""

from __future__ import annotations

from types import SimpleNamespace

import streamlit as st

from application_autopilot import role_marks, saved_for_later, web_pages
from application_autopilot.application_insights import import_label, recent_rxresume_imports
from application_autopilot.sources import SourceError
from application_autopilot.web_common import PROJECT_ROOT, STATUS_LABELS, _page_hero, _stable_widget_key
from application_autopilot.web_jobs import _job_visual_status, _mark_jobs_rejected
from application_autopilot.web_search import _search_keywords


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
    marks = role_marks.load_marks()
    interviews_had = {int(key): len(role_marks.held_interviews(value.get("interviews", []))) for key, value in marks.items()}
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
                    "Interviews": interviews_had.get(int(job["id"]), 0),
                    "Listing": "Hidden duplicate" if job.get("duplicate_of_job_id") else "Current",
                    "RxResume": tracker_state,
                    "Posting": str(job.get("url") or ""),
                })
            everything, version = web_pages.select_all_table_box(_stable_widget_key("job_overview_select_all", label), f"Select all {len(rows)} positions")
            for row in rows:
                row["Select"] = everything
            frame = pd.DataFrame(rows).set_index("id")
            saves_key = _stable_widget_key("job_overview_interview_saves", label)
            editor_key = _stable_widget_key("job_overview_table", label) + f"_{version}_{st.session_state.get(saves_key, 0)}"
            edited = st.data_editor(
                frame,
                key=editor_key,
                hide_index=True,
                width="stretch",
                num_rows="fixed",
                row_height=42,
                column_order=["Select", "Score", "Position", "Company", "Location", "Cluster", "Current state", "Imported", "Visual signal", "Updated", "Last applied", "Interviews", "Listing", "RxResume", "Posting"],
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
                    "Interviews": st.column_config.NumberColumn(
                        "🎤 Interviews had", min_value=0, max_value=30, step=1, format="%d", width="small",
                        help="How many interviews you had for this role. Type a number to change it; it counts in Reports & salary and in the "
                             "report for the Agentur für Arbeit. Lowering it removes only interviews added with this count, never rounds you "
                             "described on the role card. Add dates on the role card (🎤 Interview) to see them per month."),
                    "Listing": st.column_config.TextColumn("Listing", disabled=True, width="small"),
                    "RxResume": st.column_config.TextColumn("RxResume", disabled=True, width="small"),
                    "Posting": st.column_config.LinkColumn("Original posting", display_text="Open ↗", disabled=True, width="small"),
                },
            )
            changed = {int(job_id): int(row["Interviews"]) for job_id, row in edited.iterrows()
                       if pd.notna(row.get("Interviews")) and int(row["Interviews"]) != interviews_had.get(int(job_id), 0)}
            if changed:
                kept = save_interview_counts(changed, cluster_jobs)
                st.session_state[saves_key] = st.session_state.get(saves_key, 0) + 1  # a fresh table shows the saved counts
                st.toast(f"Interviews saved for {len(changed)} role(s)." + (" Rounds you described were kept: " + "; ".join(kept) if kept else ""))
                st.rerun()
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


def save_interview_counts(changed: dict[int, int], jobs: list[dict], directory=None) -> list[str]:
    """Interview counts typed into the overview table. Returns the roles whose count stayed higher because
    rounds described on the role card are kept."""
    by_id = {int(job["id"]): job for job in jobs}
    kept = []
    for job_id, count in changed.items():
        job = by_id.get(int(job_id)) or {}
        result = role_marks.set_interviews_had(int(job_id), int(count), company=str(job.get("company") or ""), directory=directory)
        if result != int(count):
            kept.append(f"{job.get('title')} · {job.get('company')}: {result}")
    return kept


def _job_cluster_label(job: dict) -> str:
    status = str(job.get("status") or "")
    for label, statuses in JOB_OVERVIEW_CLUSTERS:
        if statuses and status in statuses:
            return label
    return "Other"
