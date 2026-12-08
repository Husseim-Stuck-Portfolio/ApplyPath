"""Insights: what happened to the applications tracked in Reactive Resume."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta

import streamlit as st

from application_autopilot.application_insights import attach_posting_url, get_rxresume_application_snapshot, import_linked_applications, imported_application_ids, imported_posting_urls
from application_autopilot.db import canonicalize_url, database_path
from application_autopilot.deduplication import add_months
from application_autopilot.web_common import _application_is_rejected, _page_hero, _rxresume_status_key, _timestamp_date


def _application_has_been_submitted(application: dict) -> bool:
    status = str(application.get("status") or "").strip().casefold().replace(" ", "_")
    if application.get("appliedAt"):
        return True
    return status not in {"", "saved", "draft", "new", "wishlist", "interested", "closed"}


def _rxresume_status(application: dict) -> str:
    if _application_is_rejected(application):
        return "Rejected · Not selected"
    return str(application.get("status") or "Unknown").strip().replace("_", " ").title()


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
