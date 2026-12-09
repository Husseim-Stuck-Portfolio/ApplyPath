"""Job cards and job stages, shared by the pages that list jobs: the card itself, match details, selection, moving jobs between stages, re-apply confirmation, manual jobs and the activity log."""

from __future__ import annotations

import hashlib
import html as html_lib
import os
import re
from datetime import date
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import streamlit as st

from application_autopilot import saved_for_later, ui_theme as ui, web_pages
from application_autopilot.db import (
    canonicalize_url,
    connect,
    delete_jobs,
    list_activity,
    log_activity,
    mark_job_duplicate,
    record_application,
    restore_job_duplicate,
    set_integration_sync,
    update_status,
    upsert_job,
)
from application_autopilot.location_search import matches_selected_places
from application_autopilot.matching import match_job
from application_autopilot.rxresume_applications import RxResumeApplicationError, sync_saved_jobs_to_rxresume
from application_autopilot.sources import SourceError
from application_autopilot.web_common import PROJECT_ROOT, STATUS_LABELS, _stable_widget_key
from application_autopilot.web_jobs import _early_reapply_prompt, _job_visual_status, _mark_jobs_rejected, _preview_job
from application_autopilot.web_search import _search_keywords


def _load_activity(limit: int = 20) -> list[dict]:
    connection = connect()
    try:
        return [dict(row) for row in list_activity(connection, limit=limit)]
    finally:
        connection.close()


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


def _reapply_key(job: dict) -> str:
    return _application_url_key(job.get("url")) or f"{job.get('company')}|{job.get('title')}|{job.get('location')}".casefold()


def _reapply_confirmed_keys() -> set[str]:
    keys = st.session_state.get("discovery_reapply_confirmed")
    return keys if isinstance(keys, set) else set()


def _confirm_discovery_reapply(job: dict) -> None:
    st.session_state["discovery_reapply_confirmed"] = _reapply_confirmed_keys() | {_reapply_key(job)}


def _log_event(action: str, **fields) -> None:
    connection = connect()
    try:
        with connection:
            log_activity(connection, action, **fields)
    finally:
        connection.close()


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


NEXT_STATUS = {
    "discovered": "reviewing",
    "reviewing": "shortlisted",
    "shortlisted": "preparing",
    "preparing": "ready_for_review",
}


def _selection_key(job: dict, namespace: str = "saved") -> str:
    if namespace == "saved" and job.get("id"):
        return f"selected_job_{int(job['id'])}"
    identity = f"{job.get('source') or ''}|{job.get('source_key') or job.get('url') or job.get('id') or ''}"
    token = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:18]
    return f"{namespace}_selected_{token}"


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
