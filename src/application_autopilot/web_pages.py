"""New dashboard pages: Command center, Rank & shortlist, Follow-ups,
Interview prep, Reports & salary, plus shared ranking/integrity helpers.

``web.py`` passes a small context object (``ctx``) with the helpers these
pages need, so this module never imports ``web.py`` (which runs as a script).
Required ctx attributes: ``status_labels``, ``project_root``, ``navigate``,
``move_jobs_to``, ``load_activity``, ``search_keywords``.
"""

from __future__ import annotations

import json
import os
import re
import zlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import streamlit as st

from application_autopilot import ui_theme as ui
from application_autopilot.application_profile import load_application_profile
from application_autopilot.ats_check import ats_report, extract_pdf_text
from application_autopilot.application_insights import import_label, recent_rxresume_imports
from application_autopilot.db import connect, database_path
from application_autopilot.fit_ranking import DEFAULT_WEIGHTS, DIMENSION_LABELS, load_ranking_preferences, rank_job, save_ranking_preferences
from application_autopilot.search_preferences import default_excluded_job_types
from application_autopilot.followups import draft_message, followup_queue, load_followup_log, record_followup
from application_autopilot.html_report import build_html_report, funnel_counts, job_channels, report_metrics
from application_autopilot.interview_prep import STAGES, build_prep_pack, likely_questions, load_story_bank, question_story_map, save_story_bank
from application_autopilot.language_detection import detect_job_language
from application_autopilot.matching import load_candidate_evidence, match_job
from application_autopilot.positioning import ANGLE_IDS, LIST_FIELDS, all_target_titles, angles_enabled, archived_resume_options, brief_section, load_job_angles, load_positioning, reset_positioning, resolve_base_resume, resolve_job_angle, save_positioning, set_angles_enabled, set_job_angle, set_job_angles
from application_autopilot import followups as _fu
from application_autopilot import role_marks as _role_marks
from application_autopilot.posting_integrity import integrity_for_job
from application_autopilot.salary_benchmark import load_salary_rows, lookup_salary, parse_salary_csv, save_salary_rows

ACTIVE_REVIEW = {"discovered", "reviewing", "shortlisted", "preparing", "ready_for_review"}
OUTCOMES = {"rejected", "not_interested", "closed"}
RANK_FIELDS = ("id", "title", "company", "location", "workplace_type", "employment_type", "description_text", "published_at", "first_seen_at", "url", "status")


# ---------------------------------------------------------------- helpers
@st.cache_data(show_spinner=False, ttl=60)
def _evidence_json(project_root: str) -> str:
    return json.dumps(load_candidate_evidence(project_root), ensure_ascii=False, sort_keys=True, default=str)


@st.cache_data(show_spinner=False, max_entries=5000, ttl=900)
def _rank_one(job_json: str, evidence_json: str, prefs_json: str, keywords: tuple[str, ...], today: str) -> dict:
    job = json.loads(job_json)
    evidence = json.loads(evidence_json)
    match = match_job(job, evidence, list(keywords))
    language = str(detect_job_language(job).get("language") or "")
    result = rank_job(job, match, evidence, json.loads(prefs_json), today=date.fromisoformat(today), posting_language=language)
    result["posting_language"] = language
    result["match"] = match
    return result


@st.cache_data(show_spinner=False, max_entries=5000, ttl=3600)
def _integrity_one(job_json: str) -> dict:
    return integrity_for_job(json.loads(job_json))


def _job_json(job: dict) -> str:
    return json.dumps({key: job.get(key) for key in RANK_FIELDS}, ensure_ascii=False, sort_keys=True, default=str)


def evidence_for(ctx) -> dict:
    return json.loads(_evidence_json(str(ctx.project_root)))


def _effective_preferences(preferences: dict | None = None) -> dict:
    preferences = dict(preferences or load_ranking_preferences())
    if not preferences.get("target_titles"):
        preferences["target_titles"] = all_target_titles(load_positioning())
    return preferences


@st.cache_data(show_spinner=False, max_entries=5000, ttl=900)
def _angle_one(job_json: str, positioning_json: str, overrides_json: str) -> dict:
    resolved = resolve_job_angle(json.loads(job_json), json.loads(positioning_json), json.loads(overrides_json))
    resolved.pop("profile", None)
    return resolved


def angle_for(job: dict, positioning: dict | None = None, overrides: dict | None = None) -> dict:
    """Resolved angle for a job (manual override first, then automatic), with its profile."""
    positioning = positioning or load_positioning()
    overrides = load_job_angles() if overrides is None else overrides
    resolved = _angle_one(_job_json(job), json.dumps(positioning, sort_keys=True), json.dumps(overrides, sort_keys=True))
    resolved["profile"] = positioning[resolved["angle"]]
    return resolved


def angle_pill(resolved: dict) -> str:
    profile = resolved["profile"]
    tone = "violet" if resolved["angle"] == "adjacent" else "blue"
    label = profile["short_label"] + (" · manual" if resolved["source"] == "manual" else "")
    return ui.pill(label, tone, profile.get("icon", ""))


def rank_for(ctx, job: dict, preferences: dict | None = None) -> dict:
    preferences = _effective_preferences(preferences)
    return _rank_one(
        _job_json(job),
        _evidence_json(str(ctx.project_root)),
        json.dumps(preferences, sort_keys=True),
        tuple(ctx.search_keywords()),
        date.today().isoformat(),
    )


def integrity_for(job: dict) -> dict:
    return _integrity_one(json.dumps({key: job.get(key) for key in ("title", "description_text", "description_html")}, ensure_ascii=False, default=str))


def ranked(ctx, jobs: list[dict], statuses: set[str] | None = None) -> list[tuple[dict, dict]]:
    preferences = _effective_preferences()
    starred = _role_marks.starred_ids()
    rows = [(job, rank_for(ctx, job, preferences)) for job in jobs if statuses is None or job.get("status") in statuses]
    rows.sort(key=lambda item: (int(item[0].get("id") or 0) not in starred, -item[1]["score"], item[1]["vetoed"], str(item[0].get("title") or "").casefold()))
    return rows


def score_of(ctx, job: dict) -> int:
    try:
        return int(rank_for(ctx, job)["score"])
    except Exception:  # a broken record must never break ordering
        return -1


def sort_by_score(ctx, jobs: list[dict]) -> list[dict]:
    """Starred roles first, then highest review-priority score; ties keep their previous order."""
    starred = _role_marks.starred_ids()
    return sorted(jobs, key=lambda job: (int(job.get("id") or 0) not in starred, -score_of(ctx, job)))


# ---------------------------------------------------------------- select all / deselect all box (every job selection)
def _apply_select_all(box_key: str, keys: list[str]) -> None:
    value = bool(st.session_state.get(box_key))
    for key in keys:
        st.session_state[key] = value


def select_all_box(keys: list[str], box_key: str, label: str = "Select all", container=None) -> None:
    """One checkbox in the header of a job list: ticked = every job selected, unticked = none.

    It also follows the list: it shows ticked only while every job is selected.
    """
    keys = list(dict.fromkeys(keys))
    if not keys:
        return
    st.session_state[box_key] = all(bool(st.session_state.get(key)) for key in keys)
    chosen = sum(bool(st.session_state.get(key)) for key in keys)
    (container or st).checkbox(f"{label} · {chosen}/{len(keys)} selected", key=box_key, on_change=_apply_select_all, args=(box_key, keys),
                               help="Tick to select every job in this list, untick to clear the selection.")


def _apply_select_all_list(box_key: str, list_key: str, options: list[str]) -> None:
    st.session_state[list_key] = list(options) if st.session_state.get(box_key) else []


def select_all_list_box(options: list[str], list_key: str, box_key: str, label: str = "Select all", container=None) -> None:
    """The same box for a multiselect of jobs."""
    options = list(options)
    if not options:
        return
    current = [value for value in st.session_state.get(list_key, []) if value in options]
    st.session_state[box_key] = len(current) == len(options)
    (container or st).checkbox(f"{label} · {len(current)}/{len(options)} selected", key=box_key, on_change=_apply_select_all_list, args=(box_key, list_key, options),
                               help="Tick to select every job in this list, untick to clear the selection.")


def _bump(version_key: str) -> None:
    st.session_state[version_key] = int(st.session_state.get(version_key, 0)) + 1


def select_all_table_box(box_key: str, label: str = "Select all", container=None) -> tuple[bool, int]:
    """The same box above a table with a selection column. Returns (value for every row, editor version to add to its key)."""
    version_key = f"{box_key}__version"
    value = (container or st).checkbox(label, key=box_key, on_change=_bump, args=(version_key,),
                                       help="Tick to select every row in this table, untick to clear them. You can still change single rows afterwards.")
    return bool(value), int(st.session_state.get(version_key, 0))


def _table_box_changed(base: str, column: str) -> None:
    """A select-all box above an editable table changed: keep what you already typed in the table, then set the column."""
    version = int(st.session_state.get(f"{base}__version", 0))
    edits = (st.session_state.get(f"{base}_{version}") or {}).get("edited_rows", {}) or {}
    carried = st.session_state.setdefault(f"{base}__carried", {})
    for position, changes in edits.items():
        carried.setdefault(int(position), {}).update(changes)
    forced = st.session_state.setdefault(f"{base}__forced", {})
    forced[column] = bool(st.session_state.get(f"{base}__all_{column}"))
    for changes in carried.values():
        changes.pop(column, None)
    st.session_state[f"{base}__version"] = version + 1


def table_select_all(base: str, rows: list[dict], boxes: list[tuple[str, str]], container=None) -> str:
    """'Select all' boxes for the tick columns of an editable table (st.data_editor). Changes `rows` in place so the table
    shows your earlier edits plus the ticked columns, and returns the key to give the table. `boxes` is [(column, label)]."""
    target = container or st
    columns = target.columns(len(boxes)) if len(boxes) > 1 else [target]
    for column_slot, (column, label) in zip(columns, boxes):
        column_slot.checkbox(f"{label} ({len(rows)})", key=f"{base}__all_{column}", on_change=_table_box_changed, args=(base, column),
                             help="Tick to select this column in every row of the table, untick to clear it. You can still change single rows afterwards.")
    carried = st.session_state.get(f"{base}__carried", {})
    forced = st.session_state.get(f"{base}__forced", {})
    for position, row in enumerate(rows):
        for column, value in forced.items():
            if column in row:
                row[column] = value
        for column, value in (carried.get(position) or {}).items():
            if column in row:
                row[column] = value
    return f"{base}_{int(st.session_state.get(f'{base}__version', 0))}"


def table_select_all_reset(base: str, columns: list[str]) -> None:
    """After the table was saved: forget carried edits and untick the boxes."""
    for key in (f"{base}__carried", f"{base}__forced", *(f"{base}__all_{column}" for column in columns)):
        st.session_state.pop(key, None)
    st.session_state[f"{base}__version"] = int(st.session_state.get(f"{base}__version", 0)) + 1


# ---------------------------------------------------------------- stars and interview markers (every role card)
def star_marker(job: dict, marks: dict | None = None) -> str:
    """Hidden marker that tints the surrounding bordered card light orange, plus the ⭐ label."""
    marks = _role_marks.load_marks() if marks is None else marks
    if not (marks.get(str(int(job.get("id") or 0))) or {}).get("starred"):
        return ""
    return ('<span class="autopilot-card-tone-marker autopilot-card-tone-orange" aria-hidden="true"></span>'
            '<span class="autopilot-card-tone-label autopilot-card-tone-orange" role="img" aria-label="Starred">⭐ Starred · you are excited about this one</span>')


def mark_pills(job: dict, marks: dict | None = None) -> str:
    """Interview pills for a role card: next interview, how many you had and when, rejected after interview, the company before."""
    marks = _role_marks.load_marks() if marks is None else marks
    job_id = int(job.get("id") or 0)
    pills = []
    upcoming = _role_marks.open_interview(job_id, marks)
    if upcoming:
        label, tone = _role_marks.interview_state(upcoming)
        pills.append(ui.pill(f"Interview · {label}", tone, "🎤"))
    rounds = _role_marks.interviews_for(job_id, marks)
    past = [item for item in rounds if item is not upcoming and (item.get("done") or item.get("outcome") or (item.get("date") and item["date"] < date.today().isoformat()))]
    if past:
        dates = sorted(item["date"] for item in past if item.get("date"))
        pills.append(ui.pill(f"{len(past)} interview(s)" + (f" · last {dates[-1]}" if dates else ""), "violet", "🗓️"))
    if _role_marks.rejected_after_interview(job, marks):
        pills.append(ui.pill("Rejected after interview", "red", "💔"))
    pills.append(ghost_pill(job, marks))
    before = _role_marks.interviewed_before(str(job.get("company") or ""), marks, exclude_job_id=job_id)
    if before:
        dates = sorted(item["date"] for item in before if item.get("date"))
        pills.append(ui.pill(f"Interviewed at {job.get('company')} before · {len(before)}×" + (f" · last {dates[-1]}" if dates else ""), "blue", "🔁"))
    return "".join(pills)


def ghost_pill(job: dict, marks: dict | None = None, log: dict | None = None) -> str:
    """👻 on a role card: no answer for weeks (closes automatically at the set day), or closed without an answer."""
    try:
        marks = _role_marks.load_marks() if marks is None else marks
        badge = _fu.ghost_badge(job, log, has_interviews=bool((marks.get(str(job.get("id"))) or {}).get("interviews")))
    except Exception:  # a damaged private file must not break a card
        return ""
    return ui.pill(badge[0], badge[1], "👻") if badge else ""


def rxresume_sync_bar(project_root, key: str) -> None:
    """Reactive Resume → Hirondesk stage sync: status, Sync now, schedule settings and the latest changes."""
    from application_autopilot import tracker_pull

    state = tracker_pull.load_state()
    last = tracker_pull._parse(state.get("last_run_at"))
    result = state.get("last_result") or {}
    due = tracker_pull.next_due(state)
    if tracker_pull.is_running():
        status = "syncing now…"
    elif last is None:
        status = "never synced"
    else:
        status = f"last sync {_age_label(last)[0]}" + (" · ⚠️ " + result["error"] if result.get("error") else f" · {result.get('change_count', 0)} change(s)")
    if state["enabled"]:
        if due and due > datetime.now(timezone.utc):
            minutes = int((due - datetime.now(timezone.utc)).total_seconds() // 60)
            status += f" · next in {minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f" · next in {minutes} min"
        else:
            status += " · due"
    else:
        status += " · automatic sync off"
    text, now_col, settings_col = st.columns([0.62, 0.19, 0.19], vertical_alignment="center")
    text.markdown(f"🔄 **Reactive Resume sync** <small style='color:#627d98'>{ui.esc(status)}</small>", unsafe_allow_html=True)
    if now_col.button("🔄 Sync now", key=f"rx_pull_now_{key}", width="stretch", disabled=tracker_pull.is_running(),
                      help="Reads your Reactive Resume Applications (what you marked on your phone: rejected, interview, offer, no response…) "
                           "and updates the roles here. Then closes applications without any answer after the set number of days."):
        with st.spinner("Reading Reactive Resume…"):
            outcome = tracker_pull.pull()
        st.session_state["rx_pull_result"] = outcome
        st.rerun()
    with settings_col.popover("⚙️ Sync settings", width="stretch"):
        enabled = st.toggle("Sync automatically", value=state["enabled"], key=f"rx_pull_enabled_{key}",
                            help="While the dashboard is open it syncs in the background when it is due.")
        hours = st.slider("Every … hours", 1, 24, state["every_hours"], key=f"rx_pull_hours_{key}")
        if st.button("Save", key=f"rx_pull_save_{key}", type="primary"):
            tracker_pull.save_settings(enabled=enabled, every_hours=hours)
            st.rerun()
        schedule = tracker_pull.schedule_status()
        st.divider()
        st.caption("Also sync while the dashboard is closed (macOS background job, runs when the Mac is awake):")
        if schedule["installed"]:
            st.success(f"Background sync on · every {schedule['every_hours']} h")
            if st.button("Turn off background sync", key=f"rx_pull_unschedule_{key}"):
                tracker_pull.remove_schedule()
                st.rerun()
        elif st.button(f"Turn on background sync · every {hours} h", key=f"rx_pull_schedule_{key}"):
            try:
                tracker_pull.install_schedule(project_root, every_hours=hours)
                st.toast("Background sync installed.")
            except Exception as exc:  # shown, nothing else changes
                st.error(str(exc))
    outcome = st.session_state.pop("rx_pull_result", None)
    if outcome:
        if outcome.get("ok"):
            st.success(f"Synced: {outcome['matched']} of {outcome['checked']} Reactive Resume applications belong to roles here · {len(outcome['changes'])} change(s)"
                       + (f" · 👻 {outcome['ghosts_closed']} closed without an answer" if outcome.get("ghosts_closed") else ""))
        else:
            st.error("Sync failed: " + str(outcome.get("error") or "unknown error"))
    if state["changes"]:
        with st.expander(f"Latest changes from Reactive Resume · {len(state['changes'])}"):
            st.dataframe([{"When": str(item.get("at", ""))[:16].replace("T", " "), "Role": item.get("title", ""), "Company": item.get("company", ""),
                           "Change": item.get("change", "")} for item in reversed(state["changes"])], hide_index=True, width="stretch")


def role_marks_bar(ctx, job: dict, key: str, marks: dict | None = None) -> None:
    """⭐ star toggle and 🎤 interview marker. Works on any card that has a saved job id."""
    job_id = int(job.get("id") or 0)
    if not job_id:
        return
    marks = _role_marks.load_marks() if marks is None else marks
    entry = marks.get(str(job_id)) or {}
    starred = bool(entry.get("starred"))
    star_col, interview_col = st.columns(2)
    if star_col.button("⭐ Starred" if starred else "☆ Star", key=f"star_{key}_{job_id}", width="stretch",
                       type="primary" if starred else "secondary",
                       help="Star roles you are very excited about: they get a light orange card and always stay on top."):
        _role_marks.set_star(job_id, not starred)
        st.rerun()
    rounds = entry.get("interviews", [])
    open_rounds = [item for item in rounds if not item.get("done") and not item.get("outcome")]
    held = _role_marks.held_interviews(rounds)
    label = "🎤 Interview" + (f" · {len(held)} had" if held else "") + (f" · {len(open_rounds)} coming" if open_rounds else "")
    with interview_col.popover(label, width="stretch",
                               help="How many interviews you had for this role, and interviews that are coming, with or without a date."):
        interviews_had_counter(job, key=f"{key}_{job_id}", held=len(held))
        interview_editor(ctx, job, key=f"{key}_{job_id}", rounds=rounds)


def interviews_had_counter(job: dict, key: str, held: int) -> None:
    """Quick count of the interviews you had for a role; they show in the stats, charts and the report."""
    job_id = int(job["id"])
    with st.form(f"iv_count_{key}", border=True):
        count = st.number_input("Interviews you had for this role", min_value=0, max_value=30, value=held, step=1,
                                help="Counts in Reports & salary and in the report for the Agentur für Arbeit. Lowering it removes only "
                                     "interviews added with this count, never rounds you described below.")
        when = st.date_input("Date of the interviews you add (optional)", value=None, format="YYYY-MM-DD",
                             help="Dated interviews appear in the interviews-per-month chart.")
        saved = st.form_submit_button("Save count", width="stretch")
    if saved and int(count) != held:
        result = _role_marks.set_interviews_had(job_id, int(count), on=when.isoformat() if when else "", company=str(job.get("company") or ""))
        if result != int(count):
            st.toast(f"Now {result}: rounds you described are kept. Remove them below if you want a lower count.")
        st.rerun()


def interview_editor(ctx, job: dict, key: str, rounds: list[dict] | None = None) -> None:
    """Every interview round of one role: when, with whom, how it went, the questions they asked. No st.columns (often inside a popover)."""
    from application_autopilot import interview_bank as _bank

    job_id = int(job["id"])
    company = str(job.get("company") or "")
    rounds = _role_marks.interviews_for(job_id) if rounds is None else rounds
    st.markdown(f"**{ui.esc(job.get('title') or '')}** · {ui.esc(company)}")
    done = [item for item in rounds if item.get("done") or item.get("outcome")]
    st.caption(f"{len(rounds)} interview round(s) recorded · {len(done)} done" + (" · 💔 rejected after interview" if _role_marks.rejected_after_interview(job, _role_marks.load_marks()) else ""))
    before = _role_marks.interviewed_before(company, _role_marks.load_marks(), exclude_job_id=job_id)
    if before:
        st.info(f"🔁 You interviewed at {company} before (other roles): " + "; ".join(
            f"{item.get('date') or 'date unknown'} · {item.get('stage')}" + (f" with {item['with']}" if item.get("with") else "") for item in before[-5:]))
    for number, item in enumerate(rounds, start=1):
        label, tone = _role_marks.interview_state(item)
        st.markdown(f"**Round {number}** " + ui.pill(label, tone, "🎤") + f" <small>{ui.esc(item.get('stage') or '')} · {ui.esc(item.get('format') or '')}"
                    + (f" · with {ui.esc(item['with'])}" if item.get("with") else "") + "</small>", unsafe_allow_html=True)
        with st.form(f"iv_edit_{key}_{item['id']}", border=True):
            new_date = st.date_input("Date (empty = not known yet)", value=date.fromisoformat(item["date"]) if item.get("date") else None, format="YYYY-MM-DD")
            new_time = st.text_input("Time (HH:MM, optional)", value=item.get("time", ""))
            stage = st.selectbox("Stage", _role_marks.INTERVIEW_STAGES, index=_role_marks.INTERVIEW_STAGES.index(item["stage"]) if item.get("stage") in _role_marks.INTERVIEW_STAGES else len(_role_marks.INTERVIEW_STAGES) - 1)
            kind = st.selectbox("Format", _role_marks.INTERVIEW_FORMATS, index=_role_marks.INTERVIEW_FORMATS.index(item["format"]) if item.get("format") in _role_marks.INTERVIEW_FORMATS else len(_role_marks.INTERVIEW_FORMATS) - 1)
            with_whom = st.text_input("With whom (names, roles)", value=item.get("with", ""))
            happened = st.checkbox("This interview took place", value=bool(item.get("done")))
            outcome = st.selectbox("Outcome", _role_marks.INTERVIEW_OUTCOMES, index=_role_marks.INTERVIEW_OUTCOMES.index(item.get("outcome", "")) if item.get("outcome", "") in _role_marks.INTERVIEW_OUTCOMES else 0,
                                   format_func=lambda value: value or "Not decided yet")
            rating = st.slider("How it went for you (0 = not rated)", 0, 5, int(item.get("rating") or 0))
            note = st.text_area("Notes", value=item.get("note", ""), height=70)
            questions = st.text_area("Questions they asked (one per line)", value=item.get("questions", ""), height=90)
            to_bank = st.checkbox("Add these questions to my interview question bank", value=bool(questions.strip()) if not item.get("questions") else False)
            feedback = st.text_area("Feedback you received", value=item.get("feedback", ""), height=60)
            saved = st.form_submit_button("Save round", type="primary", width="stretch")
        if saved:
            if new_time and not re.fullmatch(r"\d{2}:\d{2}", new_time.strip()):
                st.error("Write the time as HH:MM, e.g. 14:30.")
            else:
                _role_marks.update_interview(job_id, item["id"], date=new_date.isoformat() if new_date else "", time=new_time.strip(), stage=stage, format=kind,
                                             outcome=outcome, done=happened or bool(outcome), rating=rating, note=note, questions=questions, feedback=feedback,
                                             **{"with": " ".join(with_whom.split())[:160]})
                if to_bank and questions.strip():
                    source = f"Asked in interview · {company}" + (f" · {new_date.isoformat()}" if new_date else "")
                    result = _bank.import_text(questions, source=source)
                    st.toast(f"Question bank: {result['added']} new, {result['merged']} already there.")
                if outcome == "Offer" and getattr(ctx, "move_jobs_to", None):
                    ctx.move_jobs_to([job], "offer")
                st.toast("Saved." + (" Use “Mark rejected” on the role card so Reactive Resume is updated too." if outcome == "Rejected" else ""))
                st.rerun()
        if st.button("Remove this round", key=f"iv_remove_{key}_{item['id']}"):
            _role_marks.remove_interview(job_id, item["id"])
            st.rerun()
    st.markdown("**Add an interview** · leave the date empty when you only know that it will happen")
    with st.form(f"iv_add_{key}", clear_on_submit=True, border=True):
        when = st.date_input("Date (optional)", value=None, format="YYYY-MM-DD")
        at = st.time_input("Time (optional)", value=None, step=900)
        stage = st.selectbox("Stage", _role_marks.INTERVIEW_STAGES)
        kind = st.selectbox("Format", _role_marks.INTERVIEW_FORMATS, index=len(_role_marks.INTERVIEW_FORMATS) - 1)
        with_whom = st.text_input("With (optional)", placeholder="e.g. recruiter name, hiring manager")
        note = st.text_area("Notes (optional)", height=70, placeholder="Prep notes, link, what to bring")
        move = st.checkbox("Move the role to the Interview stage", value=str(job.get("status") or "") not in {"interview", "offer", "rejected"})
        if st.form_submit_button("🎤 Mark interview", type="primary", width="stretch"):
            _role_marks.add_interview(job_id, on=when.isoformat() if when else "", at=at.strftime("%H:%M") if at else "", stage=stage,
                                      format=kind, with_whom=with_whom, note=note, company=company)
            if move and getattr(ctx, "move_jobs_to", None):
                try:
                    ctx.move_jobs_to([job], "interview")
                except Exception as exc:  # noqa: BLE001 - the marker is saved either way
                    st.warning(f"Interview saved; the stage could not change: {exc}")
            st.toast("Interview marked" + (f" for {when.isoformat()}." if when else " · date to be confirmed."))
            st.rerun()
    st.markdown("**Log interviews that already happened** · also after a rejection")
    with st.form(f"iv_past_{key}", clear_on_submit=True, border=True):
        count = st.number_input("How many interviews did you have for this role?", 1, 15, 1)
        dates = st.text_input("Dates (optional, comma-separated YYYY-MM-DD, one per interview)")
        people = st.text_input("With whom (optional, comma-separated, one per interview or one list for all)")
        stage = st.selectbox("Stage", _role_marks.INTERVIEW_STAGES, index=len(_role_marks.INTERVIEW_STAGES) - 1, key=f"iv_past_stage_{key}")
        note = st.text_input("Note (optional)")
        if st.form_submit_button("Log past interviews", width="stretch"):
            try:
                _role_marks.log_past_interviews(job_id, int(count), dates=[item for item in dates.split(",") if item.strip()], with_whom=people,
                                                stage=stage, note=note, company=company)
                st.toast(f"Logged {int(count)} interview(s).")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

def _go_button(ctx, label: str, page: str, key: str, primary: bool = False) -> None:
    st.button(label, key=key, type="primary" if primary else "secondary", on_click=ctx.navigate, args=(page,), width="stretch")


def ai_unavailable(ctx, reason: str, key: str) -> None:
    """Say plainly why an AI button is greyed out and how to switch AI on (instead of a silent disabled button)."""
    st.warning("**AI buttons are paused:** " + reason)
    if getattr(ctx, "navigate", None):
        _go_button(ctx, "🔌 Set up AI in Connections", "Connections", key=f"ai_setup_{key}")


def _status(ctx, job: dict) -> str:
    return ctx.status_labels.get(str(job.get("status") or ""), str(job.get("status") or ""))


def followup_timing(jobs: list[dict], log: dict | None = None) -> tuple[int, str, dict]:
    """(days to wait, explanation, response stats): learned from your replies once there are enough, else your setting."""
    from application_autopilot import followups as _fu

    preferences = load_ranking_preferences()
    log = load_followup_log() if log is None else log
    stats = _fu.response_stats(jobs, log)
    if not _fu.load_settings()["use_learned_timing"]:
        return preferences["follow_up_days"], f"Using your fixed setting of {preferences['follow_up_days']} days (learned timing is off).", stats
    days, why = _fu.learned_follow_up_days(stats, preferences["follow_up_days"])
    return days, why, stats


def followup_rows(jobs: list[dict]) -> list[dict]:
    from application_autopilot import followups as _fu

    preferences = load_ranking_preferences()
    log = load_followup_log()
    days, _, _ = followup_timing(jobs, log)
    return followup_queue(jobs, log, follow_up_days=days, max_follow_ups=preferences["max_follow_ups"],
                          marks=_role_marks.load_marks(), ghost_after_days=_fu.load_settings()["ghost_after_days"])


# ---------------------------------------------------------------- Command center
def free_and_local_banner() -> None:
    st.success(
        "**Hirondesk is free and runs on your computer.** No Hirondesk account, no subscription, no Hirondesk server: "
        "your jobs, CV and answers are saved in a folder on this computer. Data leaves it only when you choose an action "
        "that needs it, such as searching a job board, asking your AI, or updating your Reactive Resume tracker.",
        icon="🆓",
    )


def local_ai_setup_card(ctx) -> None:
    """Shown only while no AI is ready: how to switch on AI that runs from this computer (no API key needed)."""
    from application_autopilot.ai_provider import provider_status

    ready, reason = provider_status()
    if ready:
        return
    with st.container(border=True):
        st.markdown("#### 🤖 Switch on AI (optional, takes about 5 minutes)")
        st.caption("Hirondesk does not use an API key or an Hirondesk AI server. It talks to an AI program you run from this computer. "
                   "Everything else works without AI. " + reason)
        claude_tab, local_tab = st.tabs(["Option A · Claude Code (best results)", "Option B · Free local model (Ollama)"])
        with claude_tab:
            st.markdown(
                "1. You need a Claude **Pro or Max** plan (paid) at claude.ai.\n"
                "2. Install Claude Code: open Terminal and run the command from the official guide.\n"
                "3. Run `claude` once in Terminal and sign in with your Claude account (not an API key).\n"
                "4. Restart Hirondesk. It finds Claude Code by itself and this box disappears.\n\n"
                "Claude Code runs from your computer, but the text of each AI request is processed on Anthropic's servers."
            )
            st.link_button("Open the Claude Code install guide", "https://code.claude.com/docs/en/quickstart")
        with local_tab:
            st.markdown(
                "1. Install **Ollama** (free) from ollama.com and run `ollama pull llama3.1` in Terminal.\n"
                "2. In **Setup → Connections**, choose *OpenAI-compatible API or local model*, base URL `http://localhost:11434/v1`, model `llama3.1`, and save.\n\n"
                "Free, and the text never leaves your computer. Answers are usually less polished than Claude's, and the "
                "interactive document workspace still needs Claude Code."
            )
            st.link_button("Open ollama.com", "https://ollama.com")
        _go_button(ctx, "🔌 Open Connections", "Connections", key="cc_ai_setup")


def rxresume_invite_card() -> None:
    """Invite users without Reactive Resume keys to create a free account, so phone updates can reach this dashboard."""
    if os.environ.get("RXRESUME_API_KEY") and os.environ.get("RXRESUME_WRITE_API_KEY"):
        return
    with st.container(border=True):
        st.markdown("#### 📱 Get the full experience with a free Reactive Resume account")
        st.caption("Reactive Resume (rxresu.me) is a free, open-source CV builder with an application tracker you can open on your phone. "
                   "Connect it and you can mark a rejection or a new application on the go, then press **Sync now** in Discover jobs to bring it into Hirondesk.")
        st.markdown(
            "1. Create a free account at rxresu.me.\n"
            "2. In Reactive Resume open **Settings → Developer → API keys** and create a read-only key and a Full access key.\n"
            "3. Add them to the `.env` file in the Hirondesk folder as `RXRESUME_API_KEY=…` and `RXRESUME_WRITE_API_KEY=…`, then restart Hirondesk."
        )
        st.link_button("Create a free Reactive Resume account", "https://rxresu.me")


SECTION_GUIDE = {
    "Find": "Search job boards, score every role and decide what is worth your time.",
    "Apply": "Prepare a tailored CV and letter, apply on the employer's site and keep in touch afterwards.",
    "Grow": "See how your search is going and which skills employers ask for.",
    "Setup": "Tell Hirondesk who you are, what to look for and which services to use. Do this once, adjust any time.",
}
PAGE_GUIDE = {
    "Command center": "Your day at a glance and links to everything.",
    "Discover jobs": "Search job boards by job family, sync roles from Reactive Resume and keep a list of roles saved for later.",
    "Rank & shortlist": "Every role scored 0 to 100 with reasons; shortlist, drop or save roles for later.",
    "Job overview": "Every role in one table, grouped by stage, including recent Reactive Resume imports.",
    "Application desk": "Prepare and apply role by role, with a board of every role by stage.",
    "Apply now": "Roles with a reviewed CV and letter, ready to send.",
    "Answer library": "Your saved answers to application questions, and sharing questions with the community.",
    "Follow-ups": "Follow-up drafts for silent applications, thank-you notes and the interview calendar.",
    "Interview prep": "Likely questions for each role, matched to your STAR stories.",
    "Applications & insights": "What happened to your applications, including your Reactive Resume tracker.",
    "Reports & salary": "Charts of your search, a report for the Agentur für Arbeit, CSV exports and salary benchmarks.",
    "Skill intelligence": "Which skills postings ask for most, and where your CV has gaps.",
    "Positioning": "Your two career angles (primary and adjacent): target titles, base CV and how each role is pitched.",
    "Candidate profile": "The CV facts and skills Hirondesk uses to match you to roles. Check them once.",
    "Sources & settings": "Where to search, keywords, company boards, job types to skip and app updates.",
    "Connections": "Choose your AI (Claude Code, Ollama or another provider), add Reactive Resume keys and run the setup check.",
    "System & sync": "Health of your local workspace, AI on this computer and the Reactive Resume tracker sync.",
}


def section_hub(ctx) -> None:
    """Command center: links to every section, with the Setup pages explained one by one."""
    sections = getattr(ctx, "nav_sections", None)
    if not sections:
        return
    st.markdown("### Where to go")
    work = [(name, pages) for name, pages in sections if name in {"Find", "Apply", "Grow"}]
    columns = st.columns(len(work))
    for column, (section, pages) in zip(columns, work):
        with column, st.container(border=True):
            st.markdown(f"#### {section}")
            st.caption(SECTION_GUIDE.get(section, ""))
            for name, icon in pages:
                st.button(f"{icon}  {name}", key=f"hub_{section}_{name}", on_click=ctx.navigate, args=(name,),
                          help=PAGE_GUIDE.get(name), width="stretch")
    setup = next((pages for name, pages in sections if name == "Setup"), ())
    if setup:
        with st.container(border=True):
            st.markdown("#### Setup")
            st.caption(SECTION_GUIDE["Setup"])
            for name, icon in setup:
                text_col, button_col = st.columns([3, 1], vertical_alignment="center")
                text_col.markdown(f"**{icon} {name}** · {PAGE_GUIDE.get(name, '')}")
                button_col.button(f"Open {name}", key=f"hub_Setup_{name}", on_click=ctx.navigate, args=(name,), width="stretch")


def command_center(ctx, jobs: list[dict], hidden_duplicate_count: int, rx_snapshot: dict) -> None:
    now = datetime.now()
    greeting = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 18 else "Good evening"
    active = [job for job in jobs if job.get("status") not in OUTCOMES]
    counts = Counter(str(job.get("status") or "") for job in jobs)
    to_review = counts["discovered"] + counts["reviewing"]
    preparing = counts["preparing"] + counts["ready_for_review"] + counts["rxresume_saved"]
    in_process = counts["screening"] + counts["interview"] + counts["offer"]
    recent_cutoff = (date.today() - timedelta(days=30)).isoformat()
    applied_30 = sum(str(job.get("latest_applied_on") or "") >= recent_cutoff for job in jobs)
    followups = followup_rows(jobs)
    due = [row for row in followups if row["action"]]

    free_and_local_banner()
    ui.hero(
        f"{now.strftime('%A, %d %B %Y')} · command center",
        f"{greeting}. Here is your search at a glance.",
        "Everything that needs your attention today, ranked by what moves your search forward. All numbers come from your local inventory.",
        stats=[(str(len(active)), "active roles"), (str(to_review), "to review"), (str(applied_30), "applied · 30 days"), (str(len(due)), "follow-ups due")],
    )
    section_hub(ctx)
    if getattr(ctx, "render_guide", None):
        with st.expander("📘 How Hirondesk works · the full process in plain language",
                         expanded=bool(st.session_state.pop("open_how_it_works", False))):
            ctx.render_guide()
    local_ai_setup_card(ctx)
    rxresume_invite_card()
    with st.expander("First visit? Accounts and privacy", expanded=not jobs):
        st.info("You can use the local job tracker, candidate profile, search settings, and answer library without creating any service accounts. Hirondesk has no app account or hosted profile service.")
        st.markdown(
            "- **AI:** if Claude Code is installed, Hirondesk uses it; otherwise AI starts off. If you choose, use Claude Code, any OpenAI-compatible API, or a local Ollama/LM Studio service. Remote AI providers may require their own account and API key; local models need no provider account. Claude Code sends prompts to an AI service for processing; remote endpoints receive the selected text and may charge. A local model stays local only if its service does not relay requests. The interactive job workspace and background multi-role draft generation queue currently require Claude Code.\n"
            "- **Reactive Resume:** an account is needed only if you want to create its CV export or use Hirondesk's built-in Apply now/tracker workflow. Apply now needs a read-only API key and a Full access tracking key; that key can delete data in Reactive Resume, even though Hirondesk does not use it to delete. Without those keys, local search, answers, and document preparation still work.\n"
            "- **LinkedIn:** only needed if you choose to download your own Experience and Skills archive; Hirondesk never asks for login details.\n"
            "- **GitHub:** only needed if you choose to share a reviewed question contribution with the community. Employer websites may require their own sign-in."
        )
    if hidden_duplicate_count:
        st.caption(f"{hidden_duplicate_count} duplicate listing(s) are hidden from these totals. Restore them from the Application desk board.")

    ui.stat_row([
        ("To review", to_review, "new + reviewing", "🔎", "blue"),
        ("Shortlisted", counts["shortlisted"], "worth pursuing", "⭐", "yellow"),
        ("Preparing", preparing, "documents in progress", "📝", "violet"),
        ("Applied · 30d", applied_30, "by application date", "📨", "teal"),
        ("In process", in_process, "screening · interview · offer", "🎤", "green"),
        ("Follow-ups due", len(due), "drafts ready", "⏰", "red" if due else "grey"),
    ])

    review_ranked = ranked(ctx, active, ACTIVE_REVIEW)
    deadlines = [(job, result) for job, result in review_ranked if result["deadline_days"] is not None and 0 <= result["deadline_days"] <= 7]
    integrity_flags = [job for job in active if job.get("status") in ACTIVE_REVIEW and integrity_for(job)["verdict"] == "suspicious"]
    top_unreviewed = [item for item in review_ranked if item[0].get("status") in {"discovered", "reviewing"} and not item[1]["vetoed"]]

    readiness_jobs = [job for job in active if job.get("status") in READINESS_STATUSES]
    ready_to_apply = len(_apply_queue.ready_jobs(readiness_jobs, doc_states(readiness_jobs)))
    st.markdown("### Today's focus")
    tiles = [
        ("🎯", len(top_unreviewed), "Triage new roles", "Ranked by skills, title, location and language gate.", "blue", "Rank & shortlist", "Open triage"),
        ("⏰", len(due), "Follow-ups & thank-yous", "Silent applications and finished interviews with a ready draft.", "red" if due else "grey", "Follow-ups", "Open follow-ups"),
        ("📅", len(deadlines), "Deadlines this week", "Postings with an application deadline in the next 7 days.", "yellow" if deadlines else "grey", "Rank & shortlist", "See deadlines"),
        ("🚀", ready_to_apply, "Ready to apply", f"Reviewed CV + letter saved. {preparing + counts['shortlisted']} more role(s) waiting in Application desk.", "violet", "Apply now", "Open Apply now"),
        ("🎤", counts["interview"] + counts["screening"], "Interview prep", "Map likely questions to your STAR stories.", "green", "Interview prep", "Prepare"),
        ("🛡️", len(integrity_flags), "Integrity warnings", "Hidden text or instruction-like lines in a posting.", "red" if integrity_flags else "grey", "Rank & shortlist", "Inspect"),
    ]
    for start in (0, 3):
        columns = st.columns(3)
        for column, (icon, count, title, body, tone, page, label) in zip(columns, tiles[start:start + 3]):
            with column:
                st.markdown(ui.focus_tile(icon, count, title, body, tone), unsafe_allow_html=True)
                _go_button(ctx, label, page, key=f"cc_focus_{title}")

    try:
        from application_autopilot import saved_for_later as _later

        later = _later.load()
        due_later = _later.due(later)
        if due_later:
            st.info(f"🅿️ {len(due_later)} posting(s) you saved for later have a reminder due today.")
            _go_button(ctx, "Open Saved for later", "Saved for later", key="cc_later")
    except Exception:  # advisory only
        pass
    upcoming = [row for row in _role_marks.interview_rows(jobs) if row["open"]]
    if upcoming:
        with st.container(border=True):
            st.markdown(f"#### 🎤 Interviews · {len(upcoming)} open")
            for row in upcoming[:6]:
                st.markdown(("⭐ " if row["starred"] else "") + f"**{ui.esc(row['company'])}** · {ui.esc(row['title'])} "
                            + ui.pill(row["state"], row["tone"]) + ui.pill(row.get("stage") or "", "grey"), unsafe_allow_html=True)
            _go_button(ctx, "Open the interview calendar", "Follow-ups", key="cc_interviews")

    left, right = st.columns([1.05, 1], gap="large")
    with left:
        with st.container(border=True):
            st.markdown("#### Stage funnel")
            st.markdown(ui.funnel_html(funnel_counts(jobs)), unsafe_allow_html=True)
            metrics = report_metrics(jobs)
            st.caption(f"Response rate {metrics['response_rate']}% · progressed {metrics['progress_rate']}% of {metrics['applied']} application(s). Each role counts toward every stage it reached.")
    with right:
        with st.container(border=True):
            st.markdown("#### Applications per month")
            monthly = Counter(str(job.get("latest_applied_on") or "")[:7] for job in jobs if job.get("latest_applied_on"))
            months = []
            cursor = date.today().replace(day=1)
            for _ in range(12):
                months.append(cursor.strftime("%Y-%m"))
                cursor = (cursor - timedelta(days=1)).replace(day=1)
            months.reverse()
            st.bar_chart({"Month": months, "Applications": [monthly.get(month, 0) for month in months]}, x="Month", y="Applications", height=230, color="#16877f")
            rx_count = len(rx_snapshot.get("applications", []) or [])
            if rx_count:
                st.caption(f"Reactive Resume tracker: {rx_count} record(s) · details in Applications & insights.")

    st.markdown("### Best next roles")
    st.markdown('<div class="ap-note">Top of your review queue by provisional review priority. Scores explain themselves on the Rank & shortlist page; they are not interview probabilities.</div>', unsafe_allow_html=True)
    top = [item for item in review_ranked if not item[1]["vetoed"]][:5]
    if not top:
        st.info("No active roles yet. Discover jobs to fill your queue.")
        _go_button(ctx, "Discover jobs", "Discover jobs", key="cc_discover", primary=True)
    marks = _role_marks.load_marks()
    for job, result in top:
        with st.container(border=True):
            score_col, body_col, action_col = st.columns([0.09, 0.66, 0.25], vertical_alignment="center")
            score_col.markdown(ui.score_badge(result["score"], result["band"], result["tone"]), unsafe_allow_html=True)
            with body_col:
                marker = star_marker(job, marks)
                if marker:
                    st.markdown(marker, unsafe_allow_html=True)
                st.markdown(f"**{ui.esc(job.get('title') or 'Untitled role')}** · {ui.esc(job.get('company') or 'Company not listed')}")
                chips = [ui.pill(result["band"], result["tone"]), angle_pill(angle_for(job)), ui.pill(_status(ctx, job), "grey"), ui.pill(result["location_label"], "blue", "📍"), mark_pills(job, marks)]
                if result["deadline_days"] is not None and result["deadline_days"] >= 0:
                    chips.append(ui.deadline_pill(result["deadline_days"]))
                chips += [ui.pill(skill, "green", "✓") for skill in result["strengths"][:4]]
                chips += [ui.pill(gap, "red", "△") for gap in result["gaps"][:3]]
                st.markdown("".join(chips), unsafe_allow_html=True)
            with action_col:
                role_marks_bar(ctx, job, "cc", marks)
                if job.get("url"):
                    st.link_button("Open posting", str(job["url"]), width="stretch")

    activity_col, export_col = st.columns([1.4, 1], gap="large")
    with activity_col:
        st.markdown("### Recent activity")
        activity = ctx.load_activity(6)
        if not activity:
            st.caption("Searches, changes and sync runs will appear here.")
        for event in activity:
            st.markdown(
                f"{ui.pill(str(event.get('source') or 'local'), 'grey')} **{ui.esc(event.get('action') or 'Activity')}** "
                f"<span style='color:#627d98;font-size:.82rem'>· {ui.esc(str(event.get('created_at') or '')[:16].replace('T', ' '))} · {int(event.get('result_count') or 0)} job(s)</span>",
                unsafe_allow_html=True,
            )
    with export_col:
        st.markdown("### Share a snapshot")
        with st.container(border=True):
            st.write("Download an offline HTML dashboard with KPIs, funnel, timeline, channels and a filterable table. No contact details or answers are included.")
            st.download_button(
                "Download HTML report",
                data=_report_html(ctx, jobs, followups),
                file_name=f"autopilot-report-{date.today().isoformat()}.html",
                mime="text/html",
                width="stretch",
                type="primary",
                key="cc_report_download",
            )


def _report_html(ctx, jobs: list[dict], followups: list[dict]) -> str:
    connection = connect()
    try:
        channels = job_channels(connection)
    finally:
        connection.close()
    return build_html_report(jobs, channels=channels, followups=followups, status_labels=ctx.status_labels)


# ---------------------------------------------------------------- Rank & shortlist
def _angle_explainer(ctx, positioning: dict) -> None:
    """Short, plain explanation of the two application angles, with a way to Positioning."""
    with st.container(border=True):
        text_col, button_col = st.columns([0.78, 0.22], vertical_alignment="center")
        primary, adjacent = positioning["primary"], positioning["adjacent"]
        text_col.markdown(
            "**Application angle** · how you present yourself for a role.  \n"
            f"{primary['icon']} **{primary['label']}**: roles close to what you already do, so you lead with your direct experience.  \n"
            f"{adjacent['icon']} **{adjacent['label']}**: roles next to your field (a career step or switch), so you lead with transferable skills.  \n"
            "Hirondesk picks the angle from the posting's wording; *Both angles* shows every role."
        )
        text_col.caption("**Positioning** is where you set up the two angles: the job titles that belong to each, your headline and pitch, "
                         "and which base CV to use. Your documents and answers then follow the angle of each role.")
        if getattr(ctx, "navigate", None):
            _go_button(ctx, "🧭 Open Positioning", "Positioning", key="rank_open_positioning")


def rank_and_triage(ctx, jobs: list[dict], hidden_duplicates: list[dict] | None = None) -> None:
    preferences = load_ranking_preferences()
    ui.hero(
        "Find · rank & shortlist",
        "Decide which roles are worth your time",
        "Every saved role gets a score from 0 to 100 that explains itself. Filter by stage and application angle, look at the list or the job cards, "
        "then shortlist, drop or save roles for later.",
    )
    st.caption("**How to use it:** 1. Filter the roles · 2. Check the score or the CV evidence · 3. Select roles and press ⭐ Shortlist, 🙅 Not interested or 🅿️ Save for later.")
    status_options = [status for status in ctx.status_labels if status not in {"submitted_verified"}]
    controls = st.columns([2.2, 1.4, 1, 1])
    selected_statuses = controls[0].multiselect(
        "Stages", status_options, default=["discovered", "reviewing", "shortlisted"],
        format_func=lambda value: ctx.status_labels.get(value, value), key="rank_statuses",
    )
    query = controls[1].text_input("Search", placeholder="Role, company or skill", key="rank_query")
    hide_vetoed = controls[2].toggle("Hide vetoed", value=False, key="rank_hide_vetoed")
    deadlines_only = controls[3].toggle("Deadlines ≤ 7d", value=False, key="rank_deadlines_only")

    recent_rx = recent_rxresume_imports()
    include_rx = False
    if recent_rx:
        include_rx = st.toggle(
            f"📱 Include the {len(recent_rx)} role(s) imported from Reactive Resume in the last 7 days, whatever their stage",
            value=True, key="rank_include_rx",
            help="Roles you added or updated in Reactive Resume (for example on your phone) and brought in with Sync now on Discover jobs.",
        )
    wanted = set(selected_statuses) if selected_statuses else None
    rows = ranked(ctx, [job for job in jobs if wanted is None or job.get("status") in wanted or (include_rx and int(job.get("id") or 0) in recent_rx)])
    if include_rx:
        rx_rows = [job for job, _ in rows if int(job.get("id") or 0) in recent_rx]
        with st.expander(f"📱 New from Reactive Resume · {len(rx_rows)} role(s) imported in the last 7 days", expanded=False):
            for job in sorted(rx_rows, key=lambda item: recent_rx[int(item["id"])], reverse=True):
                st.markdown(f"**{ui.esc(job.get('title') or 'Role not listed')}** · {ui.esc(job.get('company') or 'Company not listed')} "
                            + ui.pill(_status(ctx, job), "grey") + ui.pill(import_label(recent_rx[int(job['id'])]), "violet", "📱"),
                            unsafe_allow_html=True)
            st.caption("They are marked 📱 in the list below, with the date and time they were imported.")
    positioning = load_positioning()
    overrides = load_job_angles()
    _angle_explainer(ctx, positioning)
    angle_filter = st.radio(
        "Application angle",
        ["Both angles", *ANGLE_IDS],
        format_func=lambda value: value if value == "Both angles" else f"{positioning[value]['icon']} {positioning[value]['label']}",
        horizontal=True,
        key="rank_angle_filter",
    )
    if angle_filter != "Both angles":
        rows = [item for item in rows if angle_for(item[0], positioning, overrides)["angle"] == angle_filter]
    if query.strip():
        needle = query.casefold().strip()
        rows = [item for item in rows if needle in f"{item[0].get('title')} {item[0].get('company')} {item[0].get('location')} {' '.join(item[1]['strengths'])} {' '.join(item[1]['gaps'])}".casefold()]
    bands = Counter(result["band"] for _, result in rows)
    ui.stat_row([
        ("Priority", bands["Priority"], "score ≥ 90", "🚀", "green"),
        ("Prepare", bands["Prepare"], "80 – 89", "📝", "teal"),
        ("Review", bands["Review"], "70 – 79", "👀", "blue"),
        ("Low priority", bands["Low priority"], "below 70", "💤", "grey"),
        ("Vetoed", bands["Vetoed"], "deal-breaker or language gate", "⛔", "red"),
    ])
    if hide_vetoed:
        rows = [item for item in rows if not item[1]["vetoed"]]
    if deadlines_only:
        rows = [item for item in rows if item[1]["deadline_days"] is not None and 0 <= item[1]["deadline_days"] <= 7]

    view = st.radio("View", ["📋 Ranked list", "🃏 Job cards with CV evidence"], horizontal=True, key="rank_view",
                    help="Same roles, two views: a sortable list with scores, or cards that show which skills the posting shares with your CV.")
    if view != "📋 Ranked list" and getattr(ctx, "render_cards", None):
        ctx.render_cards([job for job, _ in rows], hidden_duplicates)
    elif not rows:
        st.info("No roles match these filters.")
    else:
        table = []
        for job, result in rows:
            integrity = integrity_for(job)
            table.append({
                "ID": int(job["id"]),
                "Score": result["score"],
                "Band": result["band"],
                "Angle": positioning[angle_for(job, positioning, overrides)["angle"]]["short_label"],
                "Role": str(job.get("title") or ""),
                "Company": str(job.get("company") or ""),
                "Where": result["location_label"],
                "Stage": _status(ctx, job),
                "Imported": ("📱 " + import_label(recent_rx[int(job["id"])]).removeprefix("Imported from ")) if int(job["id"]) in recent_rx else "",
                "Strengths": ", ".join(result["strengths"][:5]),
                "Gaps": ", ".join(result["gaps"][:5]),
                "Flags": " · ".join(result["vetoes"] + result["flags"])[:200],
                "Deadline": result["deadline"],
                "Integrity": {"clean": "✓ clean", "caution": "⚠ review", "suspicious": "⛔ suspicious"}.get(integrity["verdict"], "—"),
                "Posting": str(job.get("url") or "") or None,
            })
        # Selection is stored by row position. Tie the widget key to the listed job IDs so a selection
        # resets when rows change (filter, stage action, deletion) instead of pointing at another job.
        listed_ids = "-".join(str(item["ID"]) for item in table)
        event = st.dataframe(
            table,
            hide_index=True,
            width="stretch",
            # Header and rows are 35 px each, plus a 3 px border: no empty strip under the last row.
            height=min(620, 38 + 35 * len(table)),
            on_select="rerun",
            selection_mode="multi-row",
            key=f"rank_table_{zlib.crc32(listed_ids.encode())}",
            column_config={
                "ID": st.column_config.NumberColumn(width="small"),
                "Score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100, format="%d", width="small"),
                "Role": st.column_config.TextColumn(width="large"),
                "Posting": st.column_config.LinkColumn("Posting", display_text="Open"),
            },
        )
        picked_rows = list(getattr(getattr(event, "selection", None), "rows", []) or [])
        picked = [rows[index][0] for index in picked_rows if index < len(rows)]
        st.caption(f"{len(picked)} selected · select rows with the checkbox column, then act on them together.")
        actions = st.columns(5)
        for column, (label, target) in zip(actions, (("⭐ Shortlist", "shortlisted"), ("👀 Mark reviewing", "reviewing"), ("🙅 Not interested", "not_interested"), ("📝 Move to preparing", "preparing"))):
            if column.button(label, key=f"rank_action_{target}", disabled=not picked, width="stretch"):
                updated = ctx.move_jobs_to(picked, target)
                st.toast(f"Updated {updated} role(s).")
                st.rerun()
        if actions[4].button("🅿️ Save for later", key="rank_action_later", disabled=not picked, width="stretch",
                             help="Out of every working list without deciding; they wait under Discover jobs → Saved for later."):
            from application_autopilot import saved_for_later

            added = saved_for_later.park([int(job["id"]) for job in picked], reason="Rank & shortlist")
            st.toast(f"Saved {added} role(s) for later.")
            st.rerun()

        st.markdown("### Why this score?")
        options = {int(job["id"]): f"{result['score']:>3} · {job.get('title')} · {job.get('company')}" for job, result in rows}
        default_id = int(picked[0]["id"]) if picked else next(iter(options))
        chosen_id = st.selectbox("Inspect a role", list(options), index=list(options).index(default_id) if default_id in options else 0, format_func=options.get, key="rank_inspect")
        job, result = next(item for item in rows if int(item[0]["id"]) == chosen_id)
        _render_rank_detail(ctx, job, result)

    with st.expander("⚙️ Ranking preferences, deal-breakers and weights", expanded=False):
        _ranking_preferences_editor(preferences)


def _render_rank_detail(ctx, job: dict, result: dict) -> None:
    integrity = integrity_for(job)
    left, right = st.columns([1.25, 1], gap="large")
    with left:
        with st.container(border=True):
            head, badge = st.columns([0.8, 0.2], vertical_alignment="center")
            head.markdown(f"#### {ui.esc(job.get('title') or 'Untitled role')}")
            head.caption(f"{job.get('company') or 'Company not listed'} · {job.get('location') or 'Location not listed'} · posting language {result.get('posting_language') or 'unknown'}")
            badge.markdown(ui.score_badge(result["score"], result["band"], result["tone"]), unsafe_allow_html=True)
            resolved = angle_for(job)
            st.markdown(angle_pill(resolved) + f"<small style='color:#627d98'> {ui.esc(resolved['reason'])}</small>", unsafe_allow_html=True)
            st.markdown(ui.dimension_bars(result["dimensions"]), unsafe_allow_html=True)
            st.caption(result["note"])
    with right:
        with st.container(border=True):
            if result["vetoes"]:
                st.error("**Vetoed**\n\n" + "\n".join(f"- {item}" for item in result["vetoes"]))
            if result["flags"]:
                st.warning("**Check before applying**\n\n" + "\n".join(f"- {item}" for item in result["flags"]))
            st.markdown("**Strengths with CV evidence**")
            st.markdown("".join(ui.pill(item, "green", "✓") for item in result["strengths"]) or "—", unsafe_allow_html=True)
            st.markdown("**Gaps (no CV phrase found)**")
            st.markdown("".join(ui.pill(item, "red", "△") for item in result["gaps"]) or "—", unsafe_allow_html=True)
            st.caption("A gap means no matching phrase in your selected CV, not that you lack the skill. Never add a skill you cannot evidence.")
        with st.container(border=True):
            tone = {"clean": "green", "caution": "yellow", "suspicious": "red"}.get(integrity["verdict"], "blue")
            st.markdown("**Posting integrity gate** " + ui.pill(integrity["verdict"].title(), tone, "🛡️"), unsafe_allow_html=True)
            st.caption(integrity["summary"])
            for finding in integrity["findings"][:8]:
                st.markdown(f"- **{ui.esc(finding['kind'])}** · {ui.esc(finding['detail'])}" + (f"  \n  <small>{ui.esc(finding['excerpt'])}</small>" if finding.get("excerpt") else ""), unsafe_allow_html=True)


def _ranking_preferences_editor(preferences: dict) -> None:
    st.caption("Stored privately in ranking_preferences.json. Deal-breakers match the posting; job-type exclusions match the title only and are also used by Discover jobs.")
    columns = st.columns(3)
    deal_breakers = columns[0].text_area("Deal-breakers (one per line)", "\n".join(preferences["deal_breakers"]), height=150, placeholder="on-call\nsecurity clearance\nunpaid", key="rank_pref_dealbreakers")
    target_titles = columns[1].text_area("Target titles (one per line)", "\n".join(preferences["target_titles"]), height=150, placeholder="Product Manager\nOperations Lead\nCustomer Success Manager", key="rank_pref_titles")
    avoid = columns[2].text_area("Seniority words to avoid in titles", "\n".join(preferences["avoid_seniority_terms"]), height=150, key="rank_pref_avoid")
    exclusion_options = list(dict.fromkeys([*default_excluded_job_types(), *preferences.get("excluded_job_types", [])]))
    excluded_job_types = st.multiselect(
        "Job types to exclude (matched in the title only)",
        options=exclusion_options,
        default=preferences.get("excluded_job_types", []),
        accept_new_options=True,
        key="rank_pref_excluded_job_types",
        help="These roles are hidden in Discover jobs and vetoed in Rank & shortlist. Add your own terms or clear the selection to disable exclusions.",
    )
    target_seniority = st.selectbox(
        "Target seniority",
        ["Any", "Early career", "Mid-level", "Senior+"],
        index=["Any", "Early career", "Mid-level", "Senior+"].index(preferences.get("target_seniority", "Any")),
        key="rank_pref_target_seniority",
        help="Changes how entry-level and senior title wording affects the score.",
    )
    st.markdown("**Dimension weights** (normalised to 100)")
    weight_columns = st.columns(4)
    weights = {}
    for index, key in enumerate(DEFAULT_WEIGHTS):
        weights[key] = weight_columns[index % 4].slider(DIMENSION_LABELS[key], 0, 50, int(preferences["weights"].get(key, DEFAULT_WEIGHTS[key])), key=f"rank_pref_w_{key}")
    timing = st.columns(3)
    follow_up_days = timing[0].number_input("Follow up after (days of silence)", 3, 60, int(preferences["follow_up_days"]), key="rank_pref_follow_days")
    max_follow_ups = timing[1].number_input("Max follow-ups per application", 1, 4, int(preferences["max_follow_ups"]), key="rank_pref_max_follow")
    stale_days = timing[2].number_input("Treat postings as possibly expired after (days)", 14, 180, int(preferences["stale_after_days"]), key="rank_pref_stale")
    buttons = st.columns([1, 1, 3])
    if buttons[0].button("Save preferences", type="primary", key="rank_pref_save", width="stretch"):
        split = lambda value: [line.strip() for line in value.splitlines() if line.strip()]  # noqa: E731
        save_ranking_preferences({
            "deal_breakers": split(deal_breakers),
            "target_titles": split(target_titles),
            "avoid_seniority_terms": split(avoid),
            "target_seniority": target_seniority,
            "excluded_job_types": [str(item).strip() for item in excluded_job_types if str(item).strip()],
            "weights": weights,
            "follow_up_days": int(follow_up_days),
            "max_follow_ups": int(max_follow_ups),
            "stale_after_days": int(stale_days),
        })
        st.cache_data.clear()
        st.toast("Ranking preferences saved.")
        st.rerun()
    if buttons[1].button("Reset weights", key="rank_pref_reset", width="stretch"):
        save_ranking_preferences({"weights": DEFAULT_WEIGHTS})
        for key in DEFAULT_WEIGHTS:
            st.session_state.pop(f"rank_pref_w_{key}", None)
        st.cache_data.clear()
        st.rerun()


# ---------------------------------------------------------------- Follow-ups
def followups_page(ctx, jobs: list[dict]) -> None:
    from application_autopilot import followups as _fu

    log = load_followup_log()
    settings = _fu.load_settings()
    preferences = load_ranking_preferences()
    wait_days, timing_note, stats = followup_timing(jobs, log)
    rows = followup_rows(jobs)
    marks = _role_marks.load_marks()
    interviews = _role_marks.interview_rows(jobs, marks)
    jobs_by_id = {int(job["id"]): job for job in jobs}
    due = [row for row in rows if row["action"] == "follow_up"]
    thanks = [row for row in rows if row["action"] == "thank_you"]
    prepare = [row for row in rows if row["action"] == "prepare"]
    ghosted = [row for row in rows if row.get("ghosted")]
    week_end = date.today() + timedelta(days=7)
    this_week = [row for row in interviews if row["open"] and row.get("date") and row["date"] <= week_end.isoformat()]
    ui.hero(
        "Apply · follow-ups",
        "Never let a good application go quiet",
        f"Silent applications get a polite follow-up draft after {wait_days} days (max {preferences['max_follow_ups']} each), interviews get a reminder before "
        "and a thank-you draft right after. Record replies here: the timing and the numbers learn from them. Hirondesk never sends anything.",
        stats=[(f"{stats['response_rate']}%", "response rate"), (f"{stats['median_days']:g}d" if stats["median_days"] is not None else "–", "median reply time"),
               (str(len(this_week)), "interviews · 7 days")],
    )
    rxresume_sync_bar(ctx.project_root, "followups")
    ui.stat_row([
        ("Thank-you notes", len(thanks), "after interviews", "🙏", "teal" if thanks else "grey"),
        ("Interview prep", len(prepare), "interview within 7 days", "🎤", "violet" if prepare else "grey"),
        ("Follow-ups due", len(due), f"silent ≥ {wait_days} days", "⏰", "yellow" if due else "grey"),
        ("Likely ghosted", len(ghosted), f"no reply ≥ {settings['ghost_after_days']} days", "👻", "red" if ghosted else "grey"),
        ("Tracked", len(rows), "active applications", "📨", "grey"),
    ])
    goal = _fu.goal_progress(jobs, settings["weekly_goal"])
    goal_col, timing_col, settings_col = st.columns([1.1, 1.6, 0.6], vertical_alignment="center")
    if goal["goal"]:
        goal_col.progress(min(1.0, goal["this_week"] / goal["goal"]), text=f"🎯 This week: {goal['this_week']}/{goal['goal']} applications"
                          + (f" · 🔥 {goal['streak']}-week streak" if goal["streak"] else "") + (f" · {goal['days_left']} day(s) left" if goal["this_week"] < goal["goal"] else " · goal met"))
    timing_col.caption("🧠 " + timing_note)
    with settings_col.popover("⚙️ Settings", width="stretch"):
        weekly = st.number_input("Weekly application goal", 0, 50, settings["weekly_goal"], key="fu_goal")
        learned = st.checkbox("Learn the follow-up timing from my replies", value=settings["use_learned_timing"], key="fu_learned")
        ghost = st.number_input("Show 👻 after (days without reply)", 14, 120, settings["ghost_after_days"], key="fu_ghost")
        auto_close = st.number_input("Close as “no response” after (days, 0 = never)", 0, 180, settings["auto_close_after_days"], key="fu_auto_close",
                                     help="Applications with no answer at all (no reply, no interview) are closed locally and in Reactive Resume "
                                          "with the reason No response. Runs with the Reactive Resume sync.")
        if st.button("Save", key="fu_settings_save", type="primary"):
            _fu.save_settings(weekly_goal=int(weekly), use_learned_timing=learned, ghost_after_days=int(ghost), auto_close_after_days=int(auto_close))
            st.rerun()
        st.caption(f"Fixed waiting time and max follow-ups ({preferences['follow_up_days']} days · {preferences['max_follow_ups']}) live in Rank & shortlist preferences.")

    profile = load_application_profile(database_path().parent)
    sender = str(profile.get("full_name") or " ".join(part for part in (profile.get("first_name"), profile.get("last_name")) if part) or "")
    todo_tab, interview_tab, dashboard_tab, all_tab = st.tabs([
        f"📬 To do · {len(thanks) + len(prepare) + len(due)}", f"🎤 Interviews · {sum(row['open'] for row in interviews)} open · {len(interviews)} total", "📊 Dashboard", "📋 All applications"])

    with todo_tab:
        if not (thanks or prepare or due or ghosted):
            st.success("Nothing is due. Applications appear here once they have been silent long enough.")
        for row in prepare:
            job = jobs_by_id.get(row["job_id"], {"id": row["job_id"]})
            interview = row.get("interview") or {}
            with st.container(border=True):
                marker = star_marker(job, marks)
                if marker:
                    st.markdown(marker, unsafe_allow_html=True)
                st.markdown(f"#### 🎤 {ui.esc(row['title'])} · {ui.esc(row['company'])}")
                st.markdown(ui.pill(row["state"], row["tone"]) + ui.pill(interview.get("stage") or "Interview", "grey") + ui.pill(interview.get("format") or "", "grey")
                            + (ui.pill("with " + interview["with"], "grey") if interview.get("with") else ""), unsafe_allow_html=True)
                if interview.get("note"):
                    st.caption(interview["note"])
                cols = st.columns(3)
                cols[0].button("Open Interview prep", key=f"fu_prep_{row['job_id']}", on_click=ctx.navigate, args=("Interview prep",), width="stretch", type="primary")
                if row.get("url"):
                    cols[1].link_button("Re-read the posting", row["url"], width="stretch")
                with cols[2]:
                    role_marks_bar(ctx, job, "fu_prep", marks)
        for row in thanks + due:
            _followup_card(ctx, row, jobs_by_id, marks, sender)
        if ghosted:
            with st.expander(f"👻 Likely ghosted · {len(ghosted)} application(s) without any reply"):
                st.caption(f"No reply {settings['ghost_after_days']}+ days after applying"
                           + " and all follow-ups sent. Closing them keeps your pipeline honest; a late reply can still be recorded."
                           + (f" Hirondesk closes them by itself on day {settings['auto_close_after_days']} (also in Reactive Resume)."
                              if settings["auto_close_after_days"] else ""))
                for row in ghosted:
                    text, close = st.columns([0.75, 0.25], vertical_alignment="center")
                    text.markdown(f"**{ui.esc(row['title'])}** · {ui.esc(row['company'])} <small style='color:#627d98'>applied {row['applied_on']} · "
                                  f"{row['silent_days']} days silent · {row['follow_ups_sent']} follow-up(s)</small>", unsafe_allow_html=True)
                    if close.button("Close · no response", key=f"fu_ghost_{row['job_id']}", width="stretch"):
                        _fu.record_reply(row["job_id"], "no_response", date.today())
                        ctx.move_jobs_to([jobs_by_id[row["job_id"]]], "closed")
                        st.toast("Closed. It stays in your history.")
                        st.rerun()
        humanizer_tool("followups")

    with interview_tab:
        _interview_calendar(ctx, jobs, interviews, log, marks)

    with dashboard_tab:
        _followup_dashboard(jobs, log, stats, rows, interviews)

    with all_tab:
        ordered = sorted(rows, key=lambda row: (not row["starred"], -score_of(ctx, jobs_by_id.get(row["job_id"], {"id": row["job_id"]}))))
        if ordered:
            st.dataframe([{
                "⭐": "⭐" if row["starred"] else "", "Role": row["title"], "Company": row["company"], "Stage": ctx.status_labels.get(row["status"], row["status"]),
                "Applied": row["applied_on"], "Last contact": row["last_contact"], "Silent days": row["silent_days"],
                "Follow-ups": row["follow_ups_sent"], "Replies": row["replies"], "Interview": _role_marks.interview_state(row["interview"])[0] if row.get("interview") else "",
                "State": row["state"] + (" · likely ghosted" if row.get("ghosted") else ""),
            } for row in ordered], hide_index=True, width="stretch")
        else:
            st.caption("No submitted or in-process applications yet.")
        _go_button(ctx, "Change follow-up timing in ranking preferences", "Rank & shortlist", key="fu_prefs_link")


def _record_reply_popover(ctx, job: dict, key: str) -> None:
    from application_autopilot import followups as _fu

    job_id = int(job["id"])
    with st.popover("📥 Record a reply", width="stretch", help="What did the employer answer? This teaches the follow-up timing and the dashboard."):
        outcome = st.selectbox("Reply", [kind for kind in _fu.REPLY_KINDS if kind != "no_response"], format_func=_fu.REPLY_KINDS.get, key=f"reply_kind_{key}")
        received = st.date_input("Received on", value=date.today(), max_value=date.today(), key=f"reply_date_{key}")
        note = st.text_input("Note (optional)", key=f"reply_note_{key}")
        if st.button("Save reply", type="primary", key=f"reply_save_{key}", width="stretch"):
            _fu.record_reply(job_id, outcome, received, note)
            if outcome == "interview_invite":
                _role_marks.add_interview(job_id, note=note or "Invitation received", stage="Recruiter screen", company=str(job.get("company") or ""))
                ctx.move_jobs_to([job], "interview")
                st.toast("Saved. An interview marker (date to be confirmed) was added; set the date on the role card.")
            elif outcome == "recruiter_call":
                ctx.move_jobs_to([job], "screening")
                st.toast("Saved and moved to Screening.")
            elif outcome == "rejection":
                st.toast("Saved. Use “Mark rejected” on the role card so Reactive Resume is updated too.")
            else:
                st.toast("Saved.")
            st.rerun()


def _followup_card(ctx, row: dict, jobs_by_id: dict, marks: dict, sender: str) -> None:
    from urllib.parse import quote

    from application_autopilot import followups as _fu
    from application_autopilot.ai_provider import provider_label, provider_status

    kind = row["action"]
    job = jobs_by_id.get(row["job_id"], {"id": row["job_id"], "title": row["title"], "company": row["company"]})
    interview = row.get("interview") or next(iter(_role_marks.interviews_for(row["job_id"], marks)[-1:]), {})
    with st.container(border=True):
        marker = star_marker(job, marks)
        if marker:
            st.markdown(marker, unsafe_allow_html=True)
        head, meta = st.columns([0.7, 0.3])
        head.markdown(f"#### {ui.esc(row['title'])} · {ui.esc(row['company'])}")
        head.markdown(
            ui.pill(row["state"], row["tone"]) + ui.pill(f"Applied {row['applied_on'] or 'date unknown'}", "grey")
            + ui.pill(f"{row['silent_days']} day(s) silent" if row["silent_days"] is not None else "silence unknown", "grey")
            + ui.pill(f"{row['follow_ups_sent']} follow-up(s) sent", "grey"),
            unsafe_allow_html=True,
        )
        key = f"{row['job_id']}_{kind}"
        language = meta.radio("Language", ["English", "German"], horizontal=True, key=f"fu_lang_{key}",
                              index=1 if detect_job_language(job).get("language") == "German" else 0)
        recipient = meta.text_input("Recipient name (optional)", value=str(interview.get("with") or "") if kind == "thank_you" else "", key=f"fu_to_{key}")
        draft = st.session_state.get(f"fu_ai_{key}_{language}") or _fu.draft_message(row, kind=kind, language=language, sender_name=sender,
                                                                                      attempt=row["follow_ups_sent"] + 1, recipient=recipient)
        subject = st.text_input("Subject", draft["subject"], key=f"fu_subject_{key}_{language}_{hash(draft['subject']) % 10_000}")
        body = st.text_area("Message (edit freely)", draft["body"], height=210, key=f"fu_body_{key}_{language}_{hash(draft['body']) % 10_000}")
        body_check = _humanizer.scan(body, kind="message", language=language)
        if body_check["verdict"] != "clean":
            st.markdown(_writing_chip(body_check), unsafe_allow_html=True)
            _findings_list(body_check, limit=5)
        ai_name = provider_label()
        ai_ready, ai_reason = provider_status()
        with st.expander(f"✨ Make it specific with {ai_name}"):
            notes = st.text_area("What should it mention? (your own notes: a topic from the interview, a project they described…)", height=80, key=f"fu_notes_{key}")
            consent = st.checkbox(f"Send this draft, my notes and the cleaned job posting to {ai_name}.", key=f"fu_consent_{key}")
            if not ai_ready:
                ai_unavailable(ctx, ai_reason, f"fu_{key}")
            if st.button("✨ Personalise draft", key=f"fu_ai_btn_{key}", disabled=not (consent and ai_ready)):
                with st.spinner(f"{ai_name} is rewriting the draft…"):
                    try:
                        st.session_state[f"fu_ai_{key}_{language}"] = _fu.personalize_message(
                            {"subject": subject, "body": body}, kind=kind, language=language,
                            job=None if integrity_for(job)["verdict"] == "suspicious" else job, notes=notes, recipient=recipient)
                        st.rerun()
                    except _fu.PersonalizeError as exc:
                        st.error(str(exc))
        st.code(f"Subject: {subject}\n\n{body}", language=None)
        actions = st.columns([1, 1, 1.1, 0.9, 1.1])
        actions[0].link_button("Open in mail app", f"mailto:?subject={quote(subject)}&body={quote(body)}", width="stretch")
        if row["url"]:
            actions[1].link_button("Open posting", row["url"], width="stretch")
        sent_on = actions[2].date_input("Sent on", value=date.today(), key=f"fu_date_{key}", label_visibility="collapsed")
        if actions[3].button("I sent it", key=f"fu_sent_{key}", type="primary", width="stretch"):
            record_followup(row["job_id"], kind, sent_on)
            st.session_state.pop(f"fu_ai_{key}_{language}", None)
            st.toast("Recorded. The next reminder will be based on this date.")
            st.rerun()
        with actions[4]:
            _record_reply_popover(ctx, job, key)
        role_marks_bar(ctx, job, f"fu_{kind}", marks)


def _interview_history(ctx, jobs: list[dict], marks: dict) -> None:
    """How many interviews, with how many companies, with whom, and what came of them (rejections after interviews included)."""
    history = _role_marks.interview_history(jobs, marks)
    stats = _role_marks.interview_stats(history)
    st.markdown("#### 📒 Interview history")
    ui.stat_row([
        ("Interviews had", stats["done"], f"{stats['upcoming']} still coming", "🎤", "violet"),
        ("Companies", stats["companies"], f"{stats['roles']} role(s)", "🏢", "blue"),
        ("Rounds per company", stats["average_rounds"], "on average", "🔁", "teal"),
        ("Rejected after interview", stats["rejected_after_interview"], "learn from these", "💔", "red" if stats["rejected_after_interview"] else "grey"),
        ("Offers", stats["offers"], "after interviews", "🏆", "green" if stats["offers"] else "grey"),
    ])
    if not history:
        st.caption("No interviews logged yet. Use 🎤 Interview on any role card, or “Log interviews that already happened” for past ones, also for roles that rejected you.")
        return
    st.dataframe([{
        "⭐": "⭐" if row["starred"] else "", "Company": row["company"], "Role(s)": "; ".join(dict.fromkeys(row["roles"])),
        "Interviews": row["done"], "Coming": row["upcoming"], "Dates": ", ".join(row["dates"][-6:]) or "not recorded",
        "With": ", ".join(row["people"][:6]), "Result": row["status"],
    } for row in history], hide_index=True, width="stretch",
        column_config={"Interviews": st.column_config.NumberColumn(format="%d"), "Coming": st.column_config.NumberColumn(format="%d")})
    names = {index: f"{row['company']} · {row['done']} interview(s)" + (f" · last {row['last_date']}" if row["last_date"] else "") for index, row in enumerate(history)}
    pick = st.selectbox("See every interview with one company", list(names), format_func=names.get, key="iv_company_pick")
    row = history[pick]
    for item in _role_marks.company_history(row["company"], jobs, marks):
        label, tone = _role_marks.interview_state(item)
        st.markdown(f"- **{ui.esc(item.get('date') or 'date unknown')}**" + (f" {ui.esc(item['time'])}" if item.get("time") else "")
                    + f" · {ui.esc(item['title'])} · {ui.esc(item.get('stage') or '')}" + (f" · with {ui.esc(item['with'])}" if item.get("with") else "")
                    + " " + ui.pill(label, tone) + (f" · {'★' * int(item['rating'])}" if item.get("rating") else ""), unsafe_allow_html=True)
        details = [f"Notes: {item['note']}" if item.get("note") else "", f"They asked: {item['questions'][:400]}" if item.get("questions") else "",
                   f"Feedback: {item['feedback']}" if item.get("feedback") else ""]
        for detail in filter(None, details):
            st.caption(detail)
    st.divider()


def _interview_calendar(ctx, jobs: list[dict], interviews: list[dict], log: dict, marks: dict) -> None:
    _interview_history(ctx, jobs, marks)
    jobs_by_id = {int(job["id"]): job for job in jobs}
    open_rows = [row for row in interviews if row["open"]]
    st.caption("Every interview marked on a role card (⭐/🎤 buttons on Application desk, Apply now, Command center, Follow-ups…). The date can stay empty until it is known.")
    left, right = st.columns([0.7, 0.3], vertical_alignment="center")
    dated = [row for row in open_rows if row.get("date")]
    right.download_button("📅 Add to my calendar (.ics)", _role_marks.ics_calendar(interviews), file_name="interviews.ics", mime="text/calendar",
                          width="stretch", disabled=not dated, help="Imports every dated, open interview into Apple Calendar, Google Calendar or Outlook, with a reminder 1 hour before.")
    left.markdown(f"**{len(open_rows)} open interview(s)** · {len(dated)} with a date · {len(open_rows) - len(dated)} date to be confirmed")
    thank = _role_marks.needs_thank_you(interviews, log)
    if thank:
        st.warning("🙏 Thank-you note not recorded yet for: " + "; ".join(f"{row['company']} ({row['date']})" for row in thank) + ". The draft is in the To do tab.")
    if not interviews:
        st.info("No interviews recorded yet. Press 🎤 Interview on any role card, even when the date is not known.")
        return
    for row in interviews:
        job = jobs_by_id.get(row["job_id"])
        if job is None:
            continue
        with st.container(border=True):
            marker = star_marker(job, marks)
            if marker:
                st.markdown(marker, unsafe_allow_html=True)
            body, action = st.columns([0.72, 0.28], vertical_alignment="center")
            body.markdown(f"**{ui.esc(row['title'])}** · {ui.esc(row['company'])}  " + ui.pill(row["state"], row["tone"], "🎤")
                          + ui.pill(row.get("stage") or "", "grey") + ui.pill(row.get("format") or "", "grey")
                          + (ui.pill("with " + row["with"], "grey") if row.get("with") else ""), unsafe_allow_html=True)
            if row.get("note"):
                body.caption(row["note"])
            with action.popover("Edit / outcome", width="stretch"):
                interview_editor(ctx, job, key=f"cal_{row['id']}")


def _followup_dashboard(jobs: list[dict], log: dict, stats: dict, rows: list[dict], interviews: list[dict]) -> None:
    from application_autopilot import followups as _fu

    metrics = report_metrics(jobs)
    ui.stat_row([
        ("Response rate", f"{stats['response_rate']}%", f"{stats['responded']} of {stats['applied']} applications", "📥", "teal"),
        ("Median reply time", f"{stats['median_days']:g} d" if stats["median_days"] is not None else "–",
         f"90% within {stats['p90_days']:g} d" if stats["p90_days"] is not None else "needs replies", "⏱️", "blue"),
        ("Follow-up reply rate", f"{stats['follow_up_reply_rate']}%" if stats["follow_up_reply_rate"] is not None else "–",
         f"reply ≤ 21 d after {stats['follow_ups_judged']} follow-up(s)", "📨", "violet"),
        ("Interviews", metrics["interviews"], f"{len([row for row in interviews if row['open']])} open", "🎤", "green"),
        ("Offers", metrics["offers"], "so far", "🏆", "yellow"),
    ])
    weekly = _fu.weekly_activity(jobs, log)
    left, right = st.columns(2, gap="large")
    with left:
        with st.container(border=True):
            st.markdown("#### Weekly activity · last 12 weeks")
            st.line_chart({"Week": [item["week"] for item in weekly], "Applications": [item["applications"] for item in weekly],
                           "Responses": [item["responses"] for item in weekly], "Follow-ups": [item["follow_ups"] for item in weekly]},
                          x="Week", y=["Applications", "Responses", "Follow-ups"], height=260)
    with right:
        with st.container(border=True):
            st.markdown("#### How long employers take to reply")
            buckets = [("0–3 d", 0, 3), ("4–7 d", 4, 7), ("8–14 d", 8, 14), ("15–21 d", 15, 21), ("22–30 d", 22, 30), ("31+ d", 31, 10_000)]
            days = stats["response_days"]
            st.bar_chart({"Reply time": [label for label, _, _ in buckets], "Replies": [sum(low <= value <= high for value in days) for _, low, high in buckets]},
                         x="Reply time", y="Replies", height=260, color="#16877f")
            if not days:
                st.caption("Record replies (📥 on each follow-up card) or move roles to Screening/Interview/Rejected to fill this chart.")
    left, right = st.columns(2, gap="large")
    with left:
        with st.container(border=True):
            st.markdown("#### What came back")
            kinds = stats["kinds"]
            labels = {**_fu.REPLY_KINDS, "screening": "Screening (stage)", "interview": "Interview (stage)", "offer": "Offer (stage)", "rejected": "Rejected (stage)"}
            if kinds:
                st.dataframe([{"First response": labels.get(kind, kind), "Count": count} for kind, count in sorted(kinds.items(), key=lambda item: -item[1])],
                             hide_index=True, width="stretch")
            else:
                st.caption("No responses recorded yet.")
    with right:
        with st.container(border=True):
            st.markdown("#### Response rate by channel")
            connection = connect()
            try:
                channels = job_channels(connection)
            finally:
                connection.close()
            per: dict[str, list[int]] = {}
            for job in jobs:
                applied = _fu._applied_day(job)
                if not applied:
                    continue
                channel = channels.get(int(job["id"]), "Other")
                per.setdefault(channel, [0, 0])
                per[channel][0] += 1
                per[channel][1] += bool(_fu.first_response(job, log.get(str(job["id"]), []))[0])
            if per:
                st.dataframe([{"Channel": channel, "Applied": applied, "Replied": replied, "Rate": f"{round(100 * replied / applied)}%"}
                              for channel, (applied, replied) in sorted(per.items(), key=lambda item: -item[1][0])], hide_index=True, width="stretch")
                st.caption("Put more effort into the channels that answer.")
            else:
                st.caption("No applications yet.")
    starred = [row for row in rows if row["starred"]]
    if starred:
        with st.container(border=True):
            st.markdown("#### ⭐ Starred applications")
            st.dataframe([{"Role": row["title"], "Company": row["company"], "State": row["state"], "Silent days": row["silent_days"],
                           "Interview": _role_marks.interview_state(row["interview"])[0] if row.get("interview") else ""} for row in starred],
                         hide_index=True, width="stretch")


# ---------------------------------------------------------------- Interview prep
def interview_prep_page(ctx, jobs: list[dict]) -> None:
    stories = load_story_bank()
    verified = sum(story["verified"] for story in stories)
    interviewing = [job for job in jobs if job.get("status") in {"screening", "interview", "offer", "submitted_verified", "submission_unknown", "shortlisted", "preparing", "ready_for_review", "rxresume_saved"}]
    ui.hero(
        "Apply · interview prep",
        "Walk in with stories, not guesses",
        "Keep a private bank of STAR stories, map them to the questions a posting is likely to raise, and generate a prep pack for mock interviews with any AI assistant. Only stories you mark as verified are used as evidence.",
        stats=[(str(len(stories)), "stories"), (str(verified), "verified"), (str(sum(job.get('status') == 'interview' for job in jobs)), "in interview stage")],
    )
    questions_tab, bank_tab, pack_tab = st.tabs(["❓ Question bank · my answers", "📚 STAR story bank", "🎤 Prep pack & mock interview"])
    with questions_tab:
        question_bank_tab(ctx, jobs, stories)
    with bank_tab:
        st.caption("One row per story. Tag skills with commas (they drive question matching). Tick Verified only when every fact is true and checkable.")
        editor_rows = [{
            "Verified": story["verified"], "Title": story["title"], "Situation": story.get("situation", ""), "Task": story.get("task", ""),
            "Action": story.get("action", ""), "Result": story.get("result", ""), "Skills": ", ".join(story.get("skills", [])), "id": story["id"],
        } for story in stories] or [{"Verified": False, "Title": "", "Situation": "", "Task": "", "Action": "", "Result": "", "Skills": "", "id": ""}]
        edited = st.data_editor(
            editor_rows,
            num_rows="dynamic",
            hide_index=True,
            width="stretch",
            key="story_bank_editor",
            column_config={
                "Verified": st.column_config.CheckboxColumn(width="small"),
                "Title": st.column_config.TextColumn(width="medium", required=True),
                "Action": st.column_config.TextColumn(width="large"),
                "id": None,
            },
        )
        if st.button("Save story bank", type="primary", key="story_bank_save"):
            records = edited.to_dict("records") if hasattr(edited, "to_dict") else list(edited)
            save_story_bank([{
                "id": record.get("id") or "", "title": record.get("Title") or "", "situation": record.get("Situation") or "",
                "task": record.get("Task") or "", "action": record.get("Action") or "", "result": record.get("Result") or "",
                "skills": record.get("Skills") or "", "verified": bool(record.get("Verified")),
            } for record in records])
            st.toast("Story bank saved privately.")
            st.rerun()
    with pack_tab:
        if not interviewing:
            st.info("Roles appear here once they are shortlisted or further along.")
            return
        interviewing = sort_by_score(ctx, interviewing)
        options = {int(job["id"]): f"{job.get('title')} · {job.get('company')} ({_status(ctx, job)})" for job in interviewing}
        picks = st.columns([2, 1, 1])
        job_id = picks[0].selectbox("Role", list(options), format_func=options.get, key="prep_job")
        job = next(job for job in interviewing if int(job["id"]) == job_id)
        stage = picks[1].selectbox("Interview stage", STAGES, index=1, key="prep_stage")
        detected = str(detect_job_language(job).get("language") or "English")
        language = picks[2].selectbox("Answer language", ["English", "German"], index=1 if detected == "German" else 0, key="prep_language")
        resolved_angle = angle_for(job)
        st.markdown("Positioning for this interview: " + angle_pill(resolved_angle) + f"<small style='color:#627d98'> {ui.esc(resolved_angle['profile']['interview_pitch_guidance'])}</small>", unsafe_allow_html=True)
        match = rank_for(ctx, job)["match"]
        mapping = question_story_map(likely_questions(match, stage), stories)
        covered = sum(row["covered"] for row in mapping)
        st.progress(covered / len(mapping) if mapping else 0.0, text=f"{covered}/{len(mapping)} likely questions have a verified story or need none")
        st.dataframe([{
            "Question": row["question"], "Why": row["source"],
            "Story to use": ", ".join(story["title"] for story in row["stories"]) or ("—" if not row.get("tags") else "GAP · prepare an honest bridge"),
        } for row in mapping], hide_index=True, width="stretch")
        if st.button("Generate prep pack", type="primary", key="prep_generate"):
            from application_autopilot import interview_bank as _bank

            markdown, path = build_prep_pack(job, match, stories, stage, language, angle=angle_for(job)["profile"],
                                             bank=_bank.bank_for_stage(_bank.load_bank(), stage))
            st.session_state["prep_pack_markdown"] = markdown
            st.session_state["prep_pack_path"] = str(path)
        markdown = st.session_state.get("prep_pack_markdown")
        if markdown:
            st.success(f"Saved privately: {st.session_state.get('prep_pack_path')}")
            cols = st.columns(2)
            cols[0].download_button("Download prep pack (.md)", markdown, file_name=f"interview-prep-job-{job_id}.md", mime="text/markdown", width="stretch")
            cols[1].caption("For a mock interview, upload this file to the AI service you choose, or open it with an AI tool on your computer. The prep pack contains role and candidate details, so review the destination's privacy terms first.")
            with st.expander("Preview the pack"):
                st.markdown(markdown)


def _coach_facts(ctx) -> dict:
    from application_autopilot.answer_drafting import candidate_facts

    if "coach_facts" not in st.session_state:
        inputs = _brief_inputs(ctx)
        st.session_state["coach_facts"] = candidate_facts(inputs["evidence"] if inputs["evidence"].get("available", True) else {}, inputs["master"])
    return st.session_state["coach_facts"]


def _feedback_view(feedback: dict, key: str, on_use) -> None:
    """Score, verdict, strengths, issues, open questions, improved and alternative versions with "use" buttons."""
    score = int(feedback.get("score") or 0)
    tone = "green" if score >= 8 else "yellow" if score >= 6 else "red"
    st.markdown(ui.pill(f"{score}/10", tone, "🧐") + f" {ui.esc(feedback.get('verdict', ''))}", unsafe_allow_html=True)
    cols = st.columns(2)
    if feedback.get("strengths"):
        cols[0].markdown("**What works**\n" + "\n".join(f"- {ui.esc(item)}" for item in feedback["strengths"]))
    if feedback.get("issues"):
        cols[1].markdown("**What to fix**\n" + "\n".join(f"- {ui.esc(item)}" for item in feedback["issues"]))
    if feedback.get("unsupported"):
        st.warning("Claims that need evidence from your CV or stories: " + "; ".join(feedback["unsupported"]))
    if feedback.get("ask_me"):
        st.info("Make it more specific: " + " · ".join(feedback["ask_me"]))
    for note in feedback.get("notes", []):
        st.caption("⚠️ " + note)
    for label, field in (("Improved", "improved"), ("Rephrased · shorter", "alternative")):
        text = feedback.get(field)
        if not text:
            continue
        st.markdown(f"**{label}**")
        view_key = f"{key}_{field}_view_{abs(hash(text)) % 100_000}"
        st.text_area(label, text, height=150, key=view_key, label_visibility="collapsed")
        if st.button(f"Use the {label.split(' ·')[0].lower()} version", key=f"{key}_{field}_use"):
            on_use(st.session_state.get(view_key) or text)


def question_bank_tab(ctx, jobs: list[dict], stories: list[dict]) -> None:
    from application_autopilot import answer_coach as coach
    from application_autopilot import interview_bank as bank
    from application_autopilot.ai_provider import provider_label, provider_status

    items = bank.load_bank()
    stats = bank.progress(items)
    ui.stat_row([
        ("Questions", stats["total"], f"{stats['from_interviews']} from real interviews", "❓", "blue"),
        ("Answered", stats["answered"], "by you", "✍️", "teal"),
        ("AI reviewed", stats["reviewed"], f"avg {stats['average_score']}/10" if stats["average_score"] else "no reviews yet", "🧐", "violet"),
        ("To answer", stats["total"] - stats["answered"], "open", "⏳", "yellow" if stats["total"] - stats["answered"] else "grey"),
    ])
    with st.expander("➕ Add questions · paste a list from your interviews, or one at a time", expanded=not items):
        st.caption("Paste as you collected them: numbered headings (\"1. Background…\") set the category, every other line is a question. "
                   "Near-identical questions are merged and kept as alternative wordings, so nothing is listed twice.")
        with st.form("bank_import", clear_on_submit=True):
            text = st.text_area("Questions", height=160, placeholder="1. Background\nWalk me through your most recent role.\n…")
            cols = st.columns(3)
            source = cols[0].text_input("Where from", value="Asked in a past interview")
            company = cols[1].text_input("Company (optional)")
            asked = cols[2].date_input("Interview date (optional)", value=None, format="YYYY-MM-DD")
            if st.form_submit_button("Import questions", type="primary"):
                result = bank.import_text(text, source=source.strip() + (f" · {company.strip()}" if company.strip() else "") + (f" · {asked.isoformat()}" if asked else ""))
                st.success(f"Added {result['added']} new question(s); {result['merged']} were duplicates and merged. {result['total']} in your bank.")
                st.rerun()
        with st.form("bank_add_one", clear_on_submit=True):
            cols = st.columns([2, 1])
            question = cols[0].text_input("One question")
            category = cols[1].selectbox("Category", bank.CATEGORIES)
            answer = st.text_area("My answer (optional)", height=90)
            if st.form_submit_button("Add question") and question.strip():
                entry, created = bank.add_question(question, category=category, source="Added by you", answer=answer)
                st.toast("Added." if created else f"Already in your bank as “{entry['question'][:80]}”; merged.")
                st.rerun()
        if st.button("Add Hirondesk's common interview questions (deduplicated)", key="bank_seed"):
            st.toast(f"Added {bank.seed_common_questions()} question(s).")
            st.rerun()
    if not items:
        return

    ai_name = provider_label()
    ready, reason = provider_status()
    top = st.columns([1.3, 1, 1, 1.2])
    consent = top[0].checkbox(f"Allow {ai_name} coaching", key="bank_consent",
                              help=f"Sends the question, your answer and notes, a factual CV summary (no contact details) and your verified STAR stories to {ai_name}.")
    language = top[1].radio("Answer language", ["English", "German"], horizontal=True, key="bank_language")
    status = top[2].selectbox("Show", ["All", "Unanswered", "Answered", "Needs work (< 7/10)", "Starred", "From real interviews"], key="bank_status")
    query = top[3].text_input("Search", key="bank_query", placeholder="e.g. stakeholder, dbt")
    categories = st.multiselect("Categories", [category for category in bank.CATEGORIES if any(item.get("category") == category for item in items)], key="bank_categories")
    if not ready:
        ai_unavailable(ctx, reason, "bank")
    ai_ok = consent and ready

    with st.expander("Share generic interview questions with the Hirondesk community", expanded=False):
        st.caption("Select reusable question wording, choose its language, review the export, and remove employer names or private details. Your answers, company names, interview dates, alternative wording, and notes are excluded. Custom category labels are generalized to Other.")
        contribution_labels = {
            str(item.get("id")): f"{item.get('question', '')[:130]} · {item.get('category', 'Other')}"
            for item in items if str(item.get("question") or "").strip()
        }
        selected_ids = st.multiselect(
            "Interview questions to prepare",
            list(contribution_labels),
            format_func=contribution_labels.get,
            key="community_interview_question_selection",
        )
        contribution_language = st.selectbox("Question language", ["English", "German"], key="community_interview_question_language")
        interview_review_signature = tuple(sorted(
            (str(item.get("id")), str(item.get("question") or ""), str(item.get("category") or "Other"), contribution_language)
            for item in items if str(item.get("id")) in set(selected_ids)
        ))
        if st.session_state.get("community_interview_question_review_signature") != interview_review_signature:
            st.session_state["community_interview_question_review_signature"] = interview_review_signature
            st.session_state["community_interview_question_reviewed"] = False
        reviewed = st.checkbox(
            "I reviewed every question and removed employer names, personal details, and confidential wording.",
            key="community_interview_question_reviewed",
        )
        selected = [{**item, "language": contribution_language} for item in items if str(item.get("id")) in set(selected_ids)]
        contribution_text = ""
        try:
            from application_autopilot.community_contributions import CommunityContributionError, question_contribution_json

            if selected:
                contribution_text = question_contribution_json(selected)
                st.json(json.loads(contribution_text))
        except CommunityContributionError as exc:
            st.error(str(exc))
        st.caption("The app only downloads this file. For one question, use GitHub's New reusable question issue form. For several, open a pull request adding reviewed entries to data/questions/public_seed.json using data/questions/schema.json. A GitHub account is needed for submission; Hirondesk never pushes or uploads it.")
        if contribution_text:
            st.download_button(
                "Download question-only contribution JSON",
                data=contribution_text,
                file_name="hirondesk-community-interview-questions.json",
                mime="application/json",
                disabled=not reviewed,
                key="community_interview_question_download",
            )

    def keep(item: dict) -> bool:
        answered = bool(str(item.get("my_answer") or "").strip())
        score = int((item.get("feedback") or {}).get("score") or 0)
        rules = {"Unanswered": not answered, "Answered": answered, "Needs work (< 7/10)": answered and 0 < score < 7, "Starred": bool(item.get("starred")),
                 "From real interviews": any("interview" in source.casefold() for source in item.get("sources", []))}
        if status != "All" and not rules[status]:
            return False
        if categories and item.get("category") not in categories:
            return False
        haystack = " ".join([item["question"], *item.get("aliases", []), item.get("my_answer", "")]).casefold()
        return not query.strip() or query.casefold().strip() in haystack

    shown = sorted([item for item in items if keep(item)], key=lambda item: (not item.get("starred"), bank.CATEGORIES.index(item.get("category")) if item.get("category") in bank.CATEGORIES else 99))
    practice_col, count_col = st.columns([0.35, 0.65], vertical_alignment="center")
    if practice_col.button("🎲 Practise a random question", key="bank_practice", disabled=not shown, width="stretch"):
        import random

        st.session_state["bank_practice_id"] = random.choice(shown)["id"]
    count_col.caption(f"{len(shown)} of {len(items)} question(s) shown · starred first, then by category")
    practice = next((item for item in items if item["id"] == st.session_state.get("bank_practice_id")), None)
    if practice:
        with st.container(border=True):
            st.markdown(f"### 🎤 {ui.esc(practice['question'])}")
            st.caption("Answer out loud first (about 1 to 2 minutes), then reveal what you prepared.")
            cols = st.columns(3)
            if cols[0].button("Reveal my answer", key="bank_reveal"):
                st.session_state["bank_revealed"] = practice["id"]
            if cols[1].button("✓ Practised", key="bank_practised"):
                bank.update_entry(practice["id"], practiced=int(practice.get("practiced") or 0) + 1)
                st.session_state.pop("bank_practice_id", None)
                st.rerun()
            if cols[2].button("Close", key="bank_practice_close"):
                st.session_state.pop("bank_practice_id", None)
                st.rerun()
            if st.session_state.get("bank_revealed") == practice["id"]:
                st.markdown(practice.get("my_answer") or "_No answer written yet._")

    page_size = 15
    pages = max(1, (len(shown) + page_size - 1) // page_size)
    page = st.number_input("Page", 1, pages, 1, key="bank_page") if pages > 1 else 1
    facts = None
    for item in shown[(page - 1) * page_size: page * page_size]:
        feedback = item.get("feedback") or {}
        score = f" · {feedback['score']}/10" if feedback.get("score") else ""
        title = ("⭐ " if item.get("starred") else "") + ("✅ " if item.get("my_answer") else "⬜ ") + item["question"][:140] + f"  ·  {item.get('category')}{score}"
        with st.expander(title):
            key = f"bank_{item['id']}"
            chips = [ui.pill(source, "blue", "📍") for source in item.get("sources", [])[:3]]
            if item.get("practiced"):
                chips.append(ui.pill(f"practised {item['practiced']}×", "green", "🎯"))
            st.markdown("".join(chips), unsafe_allow_html=True)
            if item.get("aliases"):
                st.caption("Also asked as: " + " · ".join(item["aliases"][:4]))
            answer = st.text_area("My answer", item.get("my_answer", ""), height=170, key=f"{key}_answer")
            notes = st.text_area("Details to add · your contribution (a project, tool, number, result…). Used by “Refine with my notes”.",
                                 item.get("notes", ""), height=70, key=f"{key}_notes")
            buttons = st.columns(6)
            if buttons[0].button("💾 Save", key=f"{key}_save", type="primary", width="stretch"):
                bank.update_entry(item["id"], my_answer=answer, notes=notes)
                st.toast("Saved.")
                st.rerun()
            if buttons[1].button("🧐 AI feedback", key=f"{key}_review", disabled=not ai_ok or not answer.strip(), width="stretch",
                                 help="Score, what works, what to fix, claims that need evidence, plus an improved and a shorter version."):
                facts = facts or _coach_facts(ctx)
                with st.spinner(f"{ai_name} is reviewing your answer…"):
                    try:
                        result = coach.review_answer(item["question"], answer, facts=facts, language=language, kind="interview", stories=stories)
                        bank.update_entry(item["id"], my_answer=answer, notes=notes, feedback={**result, "at": datetime.now().isoformat(timespec="minutes")})
                        st.rerun()
                    except coach.CoachError as exc:
                        st.error(str(exc))
            if buttons[2].button("✨ AI draft", key=f"{key}_draft", disabled=not ai_ok, width="stretch",
                                 help="A first-person draft from your CV and verified STAR stories. Unknown details are left as [add: …] for you to fill."):
                facts = facts or _coach_facts(ctx)
                with st.spinner(f"{ai_name} is drafting from your experience…"):
                    try:
                        st.session_state[f"{key}_ai"] = coach.draft_interview_answer(item["question"], facts=facts, stories=stories, language=language)
                    except coach.CoachError as exc:
                        st.error(str(exc))
            if buttons[3].button("🔁 Refine with my notes", key=f"{key}_refine", disabled=not ai_ok or not (notes.strip() or answer.strip()), width="stretch",
                                 help=f"{ai_name} keeps what is good in your answer and works in the details you added."):
                facts = facts or _coach_facts(ctx)
                with st.spinner(f"{ai_name} is refining your answer…"):
                    try:
                        st.session_state[f"{key}_ai"] = coach.draft_interview_answer(item["question"], facts=facts, stories=stories, language=language,
                                                                                      current=answer, my_notes=notes)
                    except coach.CoachError as exc:
                        st.error(str(exc))
            if buttons[4].button("☆ Star" if not item.get("starred") else "⭐ Unstar", key=f"{key}_star", width="stretch"):
                bank.update_entry(item["id"], starred=not item.get("starred"))
                st.rerun()
            with buttons[5].popover("⋯", width="stretch"):
                new_category = st.selectbox("Category", bank.CATEGORIES, index=bank.CATEGORIES.index(item["category"]) if item.get("category") in bank.CATEGORIES else 0, key=f"{key}_cat")
                if st.button("Save category", key=f"{key}_cat_save"):
                    bank.update_entry(item["id"], category=new_category)
                    st.rerun()
                if st.button("🗑 Delete question", key=f"{key}_delete"):
                    bank.delete_entry(item["id"])
                    st.rerun()
            draft = st.session_state.get(f"{key}_ai")
            if draft:
                with st.container(border=True):
                    st.markdown(f"**✨ {ai_name}'s draft** · check every sentence, fill the [add: …] gaps, then use it")
                    for note in draft.get("notes", []):
                        st.caption("⚠️ " + note)
                    edited = st.text_area("Draft", draft.get("answer", ""), height=190, key=f"{key}_ai_text", label_visibility="collapsed")
                    if draft.get("basis"):
                        st.caption("Based on: " + draft["basis"])
                    if draft.get("ask_me"):
                        st.info("Answer these to make it more specific (add them under “Details to add”): " + " · ".join(draft["ask_me"]))
                    use, drop = st.columns(2)
                    if use.button("Use as my answer", key=f"{key}_ai_use", type="primary", width="stretch", disabled=not edited.strip()):
                        bank.update_entry(item["id"], my_answer=edited, notes=notes)
                        st.session_state.pop(f"{key}_ai", None)
                        st.session_state.pop(f"{key}_answer", None)
                        st.rerun()
                    if drop.button("Discard draft", key=f"{key}_ai_drop", width="stretch"):
                        st.session_state.pop(f"{key}_ai", None)
                        st.rerun()
            if feedback:
                with st.container(border=True):
                    st.caption(f"Latest AI feedback · {feedback.get('at', '')}")

                    def use(text: str, entry_id: str = item["id"], widget: str = f"{key}_answer") -> None:
                        bank.update_entry(entry_id, my_answer=text)
                        st.session_state.pop(widget, None)
                        st.rerun()

                    _feedback_view(feedback, key, use)
            if item.get("versions"):
                with st.popover(f"🕘 Earlier versions · {len(item['versions'])}"):
                    for version in reversed(item["versions"]):
                        st.caption(str(version.get("at", ""))[:16].replace("T", " ") + (f" · merged from “{version['merged_from']}”" if version.get("merged_from") else ""))
                        st.text(version.get("text", "")[:1500])
    with st.expander("🧹 Merge questions that mean the same"):
        pairs = bank.likely_duplicates(items)
        if pairs:
            st.caption("Possible duplicates by wording:")
            for score, left, right in pairs[:10]:
                st.markdown(f"- {score:.2f} · {ui.esc(left['question'][:90])} ⟷ {ui.esc(right['question'][:90])}")
        labels = {item["id"]: f"{item['question'][:100]} ({item.get('category')})" for item in items}
        cols = st.columns(2)
        keep_id = cols[0].selectbox("Keep", list(labels), format_func=labels.get, key="bank_merge_keep")
        drop_id = cols[1].selectbox("Merge into it (becomes an alternative wording)", list(labels), format_func=labels.get, key="bank_merge_drop")
        if st.button("Merge", key="bank_merge", disabled=keep_id == drop_id):
            bank.merge_entries(keep_id, drop_id)
            st.toast("Merged.")
            st.rerun()


def _choice_widget(entry: dict, key: str, current: str) -> str:
    """Radio / multiselect for a tick-box or choice question; returns the answer text ("A", "A | B", "Yes"/"No")."""
    from application_autopilot.form_prefill import CHOICE_SEPARATOR, choice_values

    choices = list(entry.get("choices") or [])
    kind = entry.get("choice_type")
    if kind == "multi":
        picked = st.multiselect("Tick these", choices, default=[value for value in choice_values(current) if value in choices], key=key)
        return CHOICE_SEPARATOR.join(picked)
    options = ["Yes", "No"] if kind == "toggle" else choices
    labels = {"Yes": "Yes · tick it", "No": "No · leave it unticked"} if kind == "toggle" else {}
    index = options.index(current) if current in options else None
    picked = st.radio("Choose", options, index=index, key=key, horizontal=len(options) <= 4, format_func=lambda value: labels.get(value, value))
    return picked or ""


def choice_questions_section(entries: list[dict]) -> None:
    """Answer library: every tick-box / choice question met on employer forms, to preselect once; autofill then ticks it."""
    from application_autopilot.application_answers import CHOICE_TYPES, LEAVE_BLANK, is_leave_blank, set_answer

    pending = [item for item in entries if item.get("choices") and not item.get("approved_for_reuse")]
    approved = [item for item in entries if item.get("choices") and item.get("approved_for_reuse")]
    if not pending and not approved:
        return
    with st.container(border=True):
        st.markdown(f"### ☑️ Tick-box & choice questions · {len(pending)} to preselect")
        st.caption("Questions with choice buttons or tick boxes that Hirondesk met on employer forms, with the options it saw. Pick your answer and "
                   "approve it: the next form that asks the same question gets it ticked automatically (consent, terms and privacy boxes are never ticked "
                   "for you). A single tick box: Yes means tick it, No means leave it unticked.")
        if not pending:
            st.caption(f"All {len(approved)} are answered and approved. Change them in the tables below.")
            return
        with st.form("choice_questions_form", border=False):
            picks: dict[str, tuple[str, bool]] = {}
            for entry in pending[:30]:
                st.markdown(f"**{ui.esc(entry['question'])}** <small style='color:#627d98'>· {ui.esc(CHOICE_TYPES.get(entry.get('choice_type'), ''))}"
                            f" · {ui.esc(entry.get('language') or '')}</small>", unsafe_allow_html=True)
                current = "" if is_leave_blank(entry.get("answer")) else str(entry.get("answer") or "")
                value = _choice_widget(entry, f"choice_pick_{entry['id']}", current)
                skip = st.checkbox("Leave it to me each time (don't tick anything)", value=is_leave_blank(entry.get("answer")), key=f"choice_blank_{entry['id']}")
                picks[entry["id"]] = (LEAVE_BLANK if skip else value, skip)
                st.divider()
            approve = st.checkbox("I confirm these choices are accurate and approve them for automatic ticking", value=True)
            if st.form_submit_button("💾 Save choices", type="primary"):
                saved = 0
                for entry_id, (value, skip) in picks.items():
                    if not value:
                        continue
                    set_answer(entry_id, "" if skip else value, approve=approve, leave_blank=skip, data_dir=_data())
                    saved += 1
                st.toast(f"Saved {saved} choice(s)" + (" and approved them." if approve else "."))
                st.rerun()
        if len(pending) > 30:
            st.caption(f"{len(pending) - 30} more after you save these.")


def answer_writer_section(ctx, entries: list[dict], jobs: list[dict]) -> None:
    """Answer library: write your own answer to one question, let AI improve it if you want, or mark it "leave blank"."""
    from application_autopilot import answer_coach as coach
    from application_autopilot.ai_provider import provider_label, provider_status
    from application_autopilot.application_answers import LEAVE_BLANK, is_leave_blank, set_answer

    if not entries:
        return
    with st.container(border=True):
        st.markdown("### ✍️ Write your answer · AI can polish it")
        ai_name = provider_label()
        st.caption(f"Pick a question and answer it in your own words. If you want, {ai_name} improves the wording (it keeps your facts and never invents new ones) "
                   "and you choose which version to keep. When the right answer is to leave the field empty, such as a middle name you don't have, "
                   "tick “Leave this field blank”: once approved, autofill skips that field instead of asking you again.")
        order = sorted(entries, key=lambda item: (bool(item.get("approved_for_reuse")), bool(item.get("answer")), item.get("category", ""), item["question"]))
        status = lambda item: "✓ approved" if item.get("approved_for_reuse") else ("• to review" if item.get("answer") else "○ needs your answer")  # noqa: E731
        labels = {item["id"]: f"{status(item)} · {item['question'][:110]} ({item.get('language', '')})" for item in order}
        entry_id = st.selectbox("Question", list(labels), format_func=labels.get, key="writer_pick")
        entry = next(item for item in order if item["id"] == entry_id)
        if entry.get("aliases"):
            st.caption("Also asked as: " + " · ".join(entry["aliases"][:4]))
        text_key, blank_key = f"writer_text_{entry_id}", f"writer_blank_{entry_id}"
        pending = st.session_state.pop(f"writer_pending_{entry_id}", None)
        if pending is not None:  # an AI version you chose (widgets can only be changed before they are drawn)
            st.session_state[text_key] = pending
            st.session_state[f"writer_approve_{entry_id}"] = False
        if text_key not in st.session_state:
            st.session_state[text_key] = "" if is_leave_blank(entry.get("answer")) else str(entry.get("answer") or "")
        if blank_key not in st.session_state:
            st.session_state[blank_key] = is_leave_blank(entry.get("answer"))
        leave_blank = st.checkbox("Leave this field blank (e.g. no middle name, no second address line)", key=blank_key)
        is_choice = bool(entry.get("choices"))
        if is_choice and not leave_blank:
            st.caption("Options seen on the form: " + " / ".join(entry["choices"]))
            text = _choice_widget(entry, f"writer_choice_{entry_id}", st.session_state.get(text_key, ""))
        else:
            text = st.text_area("Your answer", key=text_key, height=140, disabled=leave_blank, placeholder="Write it the way you would say it. Only what is true for you.")
        if f"writer_approve_{entry_id}" not in st.session_state:
            st.session_state[f"writer_approve_{entry_id}"] = bool(entry.get("approved_for_reuse"))
        approve = st.checkbox("I confirm this answer is accurate and approve exact-match reuse", key=f"writer_approve_{entry_id}")
        save_col, ai_col = st.columns([1, 1.4])
        if save_col.button("💾 Save answer", type="primary", key=f"writer_save_{entry_id}", width="stretch", disabled=not (leave_blank or text.strip())):
            try:
                set_answer(entry_id, text, approve=approve, leave_blank=leave_blank, data_dir=_data())
                for stale in (f"writer_ai_{entry_id}", text_key, blank_key, f"writer_approve_{entry_id}"):
                    st.session_state.pop(stale, None)
                st.toast("Saved" + (" and approved." if approve else ". Approve it when it is final."))
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
        with ai_col.popover("✨ Improve with AI", width="stretch", disabled=leave_blank or is_choice):
            st.caption(f"Sends this question, your answer and a factual CV summary (no contact details) to {ai_name}. "
                       "Short factual answers (dates, numbers, yes/no) rarely need it.")
            ready, reason = provider_status()
            if not ready:
                ai_unavailable(ctx, reason, f"writer_{entry_id}")
            elif not text.strip():
                st.info("Write a first version of your answer above, then AI can polish it.")
            if st.button("Improve my answer", key=f"writer_ai_go_{entry_id}", disabled=not (ready and text.strip()), type="primary"):
                with st.spinner(f"{ai_name} is improving your answer…"):
                    try:
                        st.session_state[f"writer_ai_{entry_id}"] = coach.review_answer(
                            entry["question"], text, facts=_coach_facts(ctx), language=str(entry.get("language") or "English"),
                            kind="application", stories=load_story_bank())
                    except coach.CoachError as exc:
                        st.error(str(exc))
        result = st.session_state.get(f"writer_ai_{entry_id}")
        if result and not leave_blank:
            def use(new_text: str) -> None:
                st.session_state[f"writer_pending_{entry_id}"] = new_text
                st.session_state.pop(f"writer_ai_{entry_id}", None)
                st.toast("Copied into your answer. Check it, then save.")
                st.rerun()

            with st.container(border=True):
                st.caption(f"{ai_name}'s suggestions · nothing is saved until you press Save answer")
                _feedback_view(result, f"writer_fb_{entry_id}", use)
        if is_leave_blank(entry.get("answer")):
            st.caption(f"Saved as: leave this field blank ({LEAVE_BLANK}).")


def answer_ai_review_section(ctx, entries: list[dict], jobs: list[dict]) -> None:
    """Answer library: the selected AI reviews one answer and suggests improved versions."""
    from application_autopilot import answer_coach as coach
    from application_autopilot.ai_provider import provider_label, provider_status
    from application_autopilot.application_answers import replace_answer_text

    answered = [item for item in entries if str(item.get("answer") or "").strip()]
    with st.container(border=True):
        st.markdown("### 🧐 Review & improve an answer with AI")
        ai_name = provider_label()
        st.caption(f"{ai_name} reads one of your answers like a hiring manager: a score, what works, what to fix, claims your CV does not back up, "
                   "questions that would make it more specific, an improved version and a shorter rephrasing. Choosing a new version sends the answer back to review; approval stays yours.")
        if not answered:
            st.caption("Write or draft an answer first.")
            return
        order = sorted(answered, key=lambda item: (item.get("approved_for_reuse"), item.get("category", ""), item["question"]))
        labels = {item["id"]: ("✓ " if item.get("approved_for_reuse") else "• ") + f"{item['question'][:110]} ({item.get('language', '')})" for item in order}
        entry_id = st.selectbox("Answer", list(labels), format_func=labels.get, key="answer_review_pick")
        entry = next(item for item in order if item["id"] == entry_id)
        st.text_area("Current answer", entry["answer"], height=120, disabled=True, key=f"answer_review_current_{entry_id}")
        options = {0: "No specific job"} | {int(job["id"]): f"{job.get('title')} · {job.get('company')}" for job in jobs
                                              if job.get("status") in {"shortlisted", "preparing", "ready_for_review", "rxresume_saved"}}
        job_id = st.selectbox("Judge it for a job (optional)", list(options), format_func=options.get, key="answer_review_job")
        job = next((item for item in jobs if int(item["id"]) == job_id), None) if job_id else None
        if job and integrity_for(job)["verdict"] == "suspicious":
            job = None
        consent = st.checkbox("Send this question and answer, a factual CV summary (no contact details)" + (" and the cleaned posting" if job else "")
                              + f" to {ai_name}.", key="answer_review_consent")
        ready, reason = provider_status()
        if not ready:
            ai_unavailable(ctx, reason, "answer_review")
        elif not consent:
            st.caption("Tick the box above to allow sending; the button then switches on.")
        if st.button("🧐 Review & improve", type="primary", key="answer_review_run", disabled=not (consent and ready)):
            with st.spinner(f"{ai_name} is reviewing the answer…"):
                try:
                    st.session_state[f"answer_review_{entry_id}"] = coach.review_answer(
                        entry["question"], entry["answer"], facts=_coach_facts(ctx), language=str(entry.get("language") or "English"),
                        kind="application", job=job, stories=load_story_bank())
                except coach.CoachError as exc:
                    st.error(str(exc))
        result = st.session_state.get(f"answer_review_{entry_id}")
        if result:
            def use(text: str) -> None:
                replace_answer_text(entry_id, text, note="Improved with AI review; check it before approving.", data_dir=_data())
                st.session_state.pop(f"answer_review_{entry_id}", None)
                st.toast("Saved. It is back in the Review queue for your approval.")
                st.rerun()

            _feedback_view(result, f"answer_review_{entry_id}", use)


# ---------------------------------------------------------------- Reports & salary
def reports_and_salary(ctx, jobs: list[dict]) -> None:
    ui.hero(
        "Grow · reports & salary",
        "Numbers you can share and negotiate with",
        "Export an offline HTML dashboard of your search, and benchmark salaries with data you are allowed to use. Nothing here leaves your computer unless you share the file.",
    )
    report_tab, agency_tab, csv_tab, salary_tab = st.tabs(["📊 Offline HTML report", "🏛️ Report for the Agentur für Arbeit", "📤 CSV export", "💶 Salary benchmarks"])
    with agency_tab:
        agency_report_section(ctx, jobs)
    with csv_tab:
        csv_export_section(ctx, jobs)
    with report_tab:
        metrics = report_metrics(jobs)
        interview_data = interview_activity(jobs)
        ui.stat_row([
            ("Roles tracked", metrics["total"], f"{metrics['active']} active", "🗂️", "blue"),
            ("Applied", metrics["applied"], "incl. unconfirmed", "📨", "teal"),
            ("Response rate", f"{metrics['response_rate']}%", "replies incl. rejections", "💬", "violet"),
            ("Interviews had", interview_data["overall"]["interviews_held"],
             f"{interview_data['overall']['interviews']} role(s) · {metrics['offers']} offer(s)", "🎤", "green"),
        ])
        interviews_per_month_panel(interview_data)
        left, right = st.columns([1, 1], gap="large")
        with left:
            with st.container(border=True):
                st.markdown("#### Funnel")
                st.markdown(ui.funnel_html(funnel_counts(jobs)), unsafe_allow_html=True)
        with right:
            with st.container(border=True):
                st.markdown("#### What the report contains")
                st.markdown("- KPIs, stage funnel and monthly applications\n- Status mix, channels and top companies\n- Follow-up queue\n- Searchable, sortable table of every role\n- Light and dark theme toggle")
                st.caption("Self-contained: no scripts, fonts or images load from the internet.")
                report = _report_html(ctx, jobs, followup_rows(jobs))
                st.download_button("Download HTML report", report, file_name=f"autopilot-report-{date.today().isoformat()}.html", mime="text/html", type="primary", width="stretch", key="report_download")
                if st.button("Also save a copy in the private data folder", key="report_save_local", width="stretch"):
                    from application_autopilot.private_store import save_text
                    path = save_text(database_path().parent / "reports" / f"report-{datetime.now().strftime('%Y%m%dT%H%M%S')}.html", report)
                    st.success(f"Saved: {path}")
    with salary_tab:
        rows = load_salary_rows()
        st.caption("Bring your own data: union tables, an export you are allowed to use, or your own notes. Needs a title/role column and median/salary or min/max. Separators , ; or tab work; 48k and 55.000 are understood.")
        upload_col, stats_col = st.columns([1, 1.3], gap="large")
        with upload_col:
            with st.container(border=True):
                st.markdown(f"#### Data · {len(rows)} row(s) saved")
                uploaded = st.file_uploader("Import CSV", type=["csv", "txt"], key="salary_upload")
                source = st.text_input("Source label", value="", placeholder="e.g. IG Metall table 2026", key="salary_source")
                mode = st.radio("When importing", ["Add to saved rows", "Replace saved rows"], horizontal=True, key="salary_mode")
                if uploaded is not None and st.button("Import", type="primary", key="salary_import"):
                    try:
                        parsed = parse_salary_csv(uploaded.getvalue().decode("utf-8-sig", errors="replace"), source.strip() or uploaded.name)
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        save_salary_rows(parsed if mode.startswith("Replace") else rows + parsed)
                        st.toast(f"Imported {len(parsed)} row(s).")
                        st.rerun()
        with stats_col:
            with st.container(border=True):
                st.markdown("#### Look up a role")
                job_options = {0: "Type a title instead"} | {int(job["id"]): f"{job.get('title')} · {job.get('company')}" for job in jobs if job.get("status") not in OUTCOMES}
                chosen = st.selectbox("Saved role", list(job_options), format_func=job_options.get, key="salary_job")
                chosen_job = next((job for job in jobs if int(job["id"]) == chosen), None)
                title = st.text_input("Title", value=str(chosen_job.get("title") or "") if chosen_job else "", key=f"salary_title_{chosen}")
                city = st.text_input("City filter (optional)", key=f"salary_city_{chosen}")
                if not rows:
                    st.info("Import a CSV to enable lookups.")
                elif title.strip():
                    result = lookup_salary(rows, title, city)
                    if not result["count"]:
                        st.warning("No comparable titles found. Try a shorter title or remove the city filter.")
                    elif "median" in result:
                        currency = result.get("currency", "EUR")
                        fmt = lambda value: f"{value:,.0f} {currency}".replace(",", ".")  # noqa: E731
                        ui.stat_row([
                            ("Low", fmt(result["low"]), "", "", "grey"),
                            ("P25", fmt(result["p25"]), "", "", "blue"),
                            ("Median", fmt(result["median"]), f"{result['count']} comparable row(s)", "", "teal"),
                            ("P75", fmt(result["p75"]), "", "", "blue"),
                            ("High", fmt(result["high"]), "", "", "grey"),
                        ])
                        st.dataframe([{k: row.get(k) for k in ("title", "city", "company", "min", "median", "max", "currency", "year", "source", "similarity")} for row in result["matches"]], hide_index=True, width="stretch")
                    st.caption("Benchmarks inform your own decision; salary answers still require your explicit approval in the Answer library.")


# ---------------------------------------------------------------- Agentur für Arbeit report and CSV export
def _report_sources() -> tuple[dict[int, str], list[dict]]:
    """Channels (first source of each role) and the dated status history."""
    from application_autopilot.db import list_status_events

    connection = connect()
    try:
        return job_channels(connection), [dict(row) for row in list_status_events(connection)]
    finally:
        connection.close()


def _interview_rounds() -> dict[int, list[dict]]:
    """Interview rounds recorded on the role cards, by job id."""
    return {int(key): value.get("interviews", []) for key, value in _role_marks.load_marks().items() if value.get("interviews")}


def interview_activity(jobs: list[dict]) -> dict:
    from application_autopilot import agency_report as agency

    channels, events = _report_sources()
    return agency.activity(jobs, events, [], channels=channels, language="en", rounds=_interview_rounds())


def interviews_per_month_panel(data: dict) -> None:
    """Interviews over time on the Reports page: every round you had, per month."""
    months = data["trend"]["interviews"]
    overall = data["overall"]
    with st.container(border=True):
        st.markdown("#### Interviews per month")
        if not months:
            st.caption("No interviews recorded yet. Set how many interviews you had on a role card (🎤 Interview) to see them here.")
            return
        busiest = max(months, key=lambda item: item[1])
        st.caption(f"{overall['interviews_held']} interview(s) for {overall['interviews']} role(s). Busiest month: {busiest[0]} ({busiest[1]}). "
                   "Interviews without a date count in the total but not per month.")
        chart = {"Month": [label for label, _count in months], "Interviews": [count for _label, count in months]}
        try:
            st.bar_chart(chart, x="Month", y="Interviews", color="#257de0", height=220, sort=False)  # keep months in order
        except TypeError:  # Streamlit without the sort option
            st.bar_chart(chart, x="Month", y="Interviews", color="#257de0", height=220)


def csv_export_section(ctx, jobs: list[dict]) -> None:
    from application_autopilot import agency_report as agency

    st.markdown("#### Export every record as CSV")
    st.caption("Opens in Excel, Numbers or Google Sheets. The files are only downloaded: nothing is sent anywhere.")
    delimiter_label = st.radio("Separator", ["Semicolon ; (Excel in German)", "Comma , (international)"], horizontal=True, key="csv_export_delimiter")
    delimiter = ";" if delimiter_label.startswith("Semicolon") else ","
    channels, _events = _report_sources()
    applications = len(agency.unique_applications(jobs))
    stamp = date.today().isoformat()
    with st.container(border=True):
        st.markdown("**Positions only**")
        st.caption("A short table of the positions and their key facts: title, employer, location, workplace and employment type, "
                   "status, last application date and link. No descriptions or internal fields.")
        applied_only = st.toggle("Only positions I applied to", value=True, key="csv_export_positions_applied")
        positions = agency.positions_csv(jobs, status_labels=ctx.status_labels, applied_only=applied_only, delimiter=delimiter)
        count = positions.decode("utf-8-sig").count("\n") - 1
        st.download_button(f"Download positions (CSV) · {count} row(s)", positions, file_name=f"hirondesk-positions-{stamp}.csv",
                           mime="text/csv", type="primary", width="stretch", key="csv_export_positions")
    left, right = st.columns(2, gap="large")
    with left:
        with st.container(border=True):
            st.markdown(f"**All roles · {len(jobs)} row(s)**")
            st.caption("One row per saved role with every field: status, dates, source, application dates, link and description.")
            st.download_button("Download all roles (CSV)", agency.jobs_csv(jobs, channels=channels, status_labels=ctx.status_labels, delimiter=delimiter),
                               file_name=f"hirondesk-roles-{stamp}.csv", mime="text/csv", width="stretch", key="csv_export_roles")
    with right:
        with st.container(border=True):
            st.markdown(f"**All applications · {applications} row(s)**")
            st.caption("One row per application, with the date, employer, role, current status and evidence. "
                       "An application recorded twice (imported and marked by hand) or listed under a role saved twice counts once.")
            st.download_button("Download all applications (CSV)", agency.applications_csv(jobs, status_labels=ctx.status_labels, delimiter=delimiter),
                               file_name=f"hirondesk-applications-{stamp}.csv", mime="text/csv", width="stretch", key="csv_export_applications")


AGENCY_SETTINGS = "agency_report_settings.json"


def _agency_editor(rows: list[dict], key: str, label: str) -> list[dict]:
    """Review rows before they go into the report: untick to leave one out, or correct any text."""
    from application_autopilot import agency_report as agency

    if not rows:
        st.caption(f"{label}: none in this period.")
        return []
    marks = {"recent": "🔵 Last 30 days", "rejected": "🔴 Rejected", "ghosted": "👻 No reply for 30+ days"}
    base = [{"include": True, "mark": marks.get(str(row.get("mark") or ""), ""), **{column: row.get(column, "") for column in agency.COLUMNS}}
            for row in rows]
    edited = st.data_editor(
        base, key=key, hide_index=True, width="stretch", num_rows="dynamic", disabled=["mark"],
        column_config={"include": st.column_config.CheckboxColumn("Include", default=True), "mark": st.column_config.TextColumn("Mark"),
                       "date": "Date", "company": "Employer", "title": "Position", "location": "Location",
                       "channel": "Application type", "result": "Status / result", "link": st.column_config.TextColumn("Link")},
    )
    records = edited.to_dict("records") if hasattr(edited, "to_dict") else list(edited)
    kinds = {label: kind for kind, label in marks.items()}
    return [{**{column: str(record.get(column) or "") for column in agency.COLUMNS}, "include": record.get("include") is not False,
             "mark": kinds.get(str(record.get("mark") or ""), "")}
            for record in records if any(str(record.get(column) or "").strip() for column in agency.COLUMNS)]


def agency_report_section(ctx, jobs: list[dict]) -> None:
    from application_autopilot import agency_report as agency
    from application_autopilot.private_store import load_json, save_json

    st.markdown("#### Report your job search to the Agentur für Arbeit")
    st.caption("A proof of your own efforts (Nachweis der Eigenbemühungen): it starts with the overall picture of all your applications, "
               "then lists the applications, rejections and interviews of the period you choose. Review and adjust everything, then "
               "download it as PDF or Word. Nothing is sent: you hand in or upload the file yourself.")
    data_dir = database_path().parent
    saved = dict(load_json(AGENCY_SETTINGS, {}, data_dir) or {})
    profile = load_application_profile(data_dir)
    default_name = saved.get("name") or str(profile.get("full_name") or " ".join(filter(None, [profile.get("first_name"), profile.get("last_name")])) or "")

    with st.container(border=True):
        st.markdown("**1 · Period**")
        language = st.radio("Report language", ["de", "en"], format_func={"de": "Deutsch", "en": "English"}.get, horizontal=True,
                            index=0 if saved.get("language", "de") == "de" else 1, key="agency_language")
        mode = st.radio("Which time", ["days", "months", "dates"], horizontal=True, key="agency_mode",
                        format_func={"days": "Last days", "months": "Whole months", "dates": "From / to"}.get)
        today = date.today()
        if mode == "days":
            days = int(st.number_input("Number of days", min_value=1, max_value=730, value=int(saved.get("days") or 30), step=1, key="agency_days"))
            ranges = [agency.last_days(days, today)]
            label = agency.period_label(ranges, language, days=days)
        elif mode == "months":
            month_keys = []
            year, month = today.year, today.month
            for _ in range(24):
                month_keys.append(f"{year:04d}-{month:02d}")
                year, month = (year, month - 1) if month > 1 else (year - 1, 12)
            names = agency.TEXT[language]["months"]
            months = st.multiselect("Months to include", month_keys, default=month_keys[:1], key="agency_months",
                                    format_func=lambda key: f"{names[int(key[5:7]) - 1]} {key[:4]}")
            ranges = [agency.month_range(key) for key in sorted(months)]
            label = agency.period_label(ranges, language, months=months)
        else:
            picked = st.date_input("From and to", value=(today - timedelta(days=29), today), max_value=today, key="agency_dates", format="DD.MM.YYYY")
            start, end = (picked if isinstance(picked, (tuple, list)) and len(picked) == 2 else (picked[0], picked[0]) if isinstance(picked, (tuple, list)) and picked else (today, today))
            ranges = [(start, end)]
            label = agency.period_label(ranges, language)
        if not ranges:
            st.info("Choose at least one month.")
            return
        st.caption(f"Period: {label}")

    with st.container(border=True):
        st.markdown("**2 · Your details and layout**")
        detail_cols = st.columns(3)
        name = detail_cols[0].text_input("Name", value=default_name, key="agency_name")
        customer_number = detail_cols[1].text_input("Customer number (Kundennummer / BG-Nummer)", value=saved.get("customer_number", ""), key="agency_customer")
        office = detail_cols[2].text_input("Recipient", value=saved.get("office", "Agentur für Arbeit"), key="agency_office",
                                           help="For example Agentur für Arbeit Berlin Mitte, Jobcenter, or the name of your advisor.")
        title = st.text_input("Report title", value=saved.get("title") or agency.TEXT[language]["title"], key=f"agency_title_{language}")
        section_labels = {"overall": "Overall picture (all applications so far)", "figures": "Key figures (rates, per week, ghosted, days to a reply)",
                          "charts": "Charts (per month, outcomes, per week, sources, time to a reply)", "summary": "Summary of the period",
                          "applications": "Applications", "rejections": "Rejections", "interviews": "Interviews"}
        known = saved.get("known_sections") or ["overall", "summary", "applications", "rejections", "interviews"]
        chosen = saved.get("sections", agency.SECTIONS)
        if list(chosen) == ["overall", "figures", "charts", "summary", "applications", "rejections", "interviews"]:
            chosen = list(agency.SECTIONS)  # the earlier default order: figures and charts now follow the summary
        new = [item for item in agency.SECTIONS if item not in known and item not in chosen]
        default_sections = ([item for item in agency.SECTIONS if item in chosen or item in new] if new  # new sections join in their place
                            else [item for item in chosen if item in agency.SECTIONS])
        sections = st.multiselect("Sections, in this order", list(agency.SECTIONS), default=default_sections,
                                  format_func=section_labels.get, key="agency_sections",
                                  help="Sections you add later appear here by default; remove any you do not want.")
        column_labels = {"date": "Date", "company": "Employer", "title": "Position", "location": "Location",
                         "channel": "Application type", "result": "Status / result", "link": "Link to the posting"}
        columns = st.multiselect("Columns in the tables", list(agency.COLUMNS), default=[item for item in saved.get("columns", agency.DEFAULT_COLUMNS) if item in agency.COLUMNS],
                                 format_func=column_labels.get, key="agency_columns")
        note = st.text_area("Notes at the end (optional)", value=saved.get("note", ""), key="agency_note",
                            placeholder="For example: job fair visit, course, applications by post that are not in Hirondesk")
        signature = st.checkbox("Add a line for place, date and signature", value=bool(saved.get("signature", True)), key="agency_signature")

    channels, events = _report_sources()
    data = agency.activity(jobs, events, ranges, channels=channels, language=language, rounds=_interview_rounds())
    overall = data["overall"]
    ui.stat_row([
        ("Applications (all time)", overall["applications"], f"{overall['companies']} employer(s)", "📨", "blue"),
        ("Applications in period", len(data["applications"]), label, "🗓️", "teal"),
        ("Rejections in period", len(data["rejections"]), "", "✉️", "violet"),
        ("Interviews in period", len(data["interviews"]), "incl. phone interviews", "🎤", "green"),
    ])

    with st.container(border=True):
        st.markdown("**3 · Review the entries**")
        st.caption("Untick a row to leave it out, correct any text, or add a row at the bottom (for example an application sent by post).")
        period_key = f"{language}-{'|'.join(f'{start}:{end}' for start, end in ranges)}"
        digest = zlib.crc32(period_key.encode())
        review = {}
        for key, heading in (("applications", "Applications"), ("rejections", "Rejections"), ("interviews", "Interviews")):
            if key in sections:
                st.markdown(f"**{heading} · {len(data[key])}**")
                review[key] = _agency_editor(data[key], f"agency_rows_{key}_{digest}", heading)
            else:
                review[key] = []
        st.caption("Rejections and interviews show the date they were recorded in Hirondesk; correct it here if the real date differs.")

    options = {"language": language, "name": name.strip(), "customer_number": customer_number.strip(), "office": office.strip(),
               "period_label": label, "title": title.strip(), "sections": sections, "columns": columns or list(agency.DEFAULT_COLUMNS),
               "note": note, "signature": signature}
    content = agency.build_content({**data, **review}, options)
    drawn = [chart for section in content["sections"] for chart in section.get("charts") or []]
    figures = next((section["figures"] for section in content["sections"] if section.get("figures")), [])
    if drawn or figures:
        with st.expander("Preview the key figures and charts", expanded=False):
            if figures:
                for start in range(0, len(figures), 3):
                    ui.stat_row([(label, value, note, "", "blue") for label, value, note in figures[start:start + 3]])
            for chart in drawn:
                st.markdown(f"**{chart['title']}**")
                st.image(chart["png"], width="stretch")
    to_save = {"language": language, "name": options["name"], "customer_number": options["customer_number"], "office": options["office"],
               "title": options["title"] if options["title"] != agency.TEXT[language]["title"] else "", "sections": sections,
               "columns": options["columns"], "note": note, "signature": signature, "days": st.session_state.get("agency_days", saved.get("days", 30)),
               "known_sections": list(agency.SECTIONS)}
    if to_save != {key: saved.get(key) for key in to_save}:
        save_json(AGENCY_SETTINGS, to_save, data_dir)  # remembered for the next report
    stamp = date.today().isoformat()
    base_name = ("nachweis-eigenbemuehungen" if language == "de" else "job-search-report") + f"-{stamp}"
    pdf_col, docx_col, csv_col = st.columns(3)
    csv_col.download_button("Download positions (CSV)", agency.rows_csv(review.get("applications") or [], options["columns"], language=language),
                            file_name=f"{base_name}-positions.csv", mime="text/csv", width="stretch", key="agency_positions_csv",
                            help="The applications of the period as a table, with the columns chosen above and the rows you kept.")
    pdf_col.download_button("Download PDF", agency.to_pdf(content), file_name=f"{base_name}.pdf", mime="application/pdf",
                            type="primary", width="stretch", key="agency_pdf")
    docx_col.download_button("Download Word (.docx)", agency.to_docx(content), file_name=f"{base_name}.docx",
                             mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document", width="stretch", key="agency_docx")
    st.caption("The Word file can be edited further before you hand it in. Your name, customer number and layout are remembered on this computer.")


# ---------------------------------------------------------------- Application desk add-ons
def desk_integrity_and_rank(ctx, job: dict) -> None:
    result = rank_for(ctx, job)
    integrity = integrity_for(job)
    with st.container(border=True):
        score_col, body_col = st.columns([0.1, 0.9], vertical_alignment="center")
        score_col.markdown(ui.score_badge(result["score"], result["band"], result["tone"]), unsafe_allow_html=True)
        tone = {"clean": "green", "caution": "yellow", "suspicious": "red"}.get(integrity["verdict"], "blue")
        body_col.markdown(
            "**Before you prepare** " + ui.pill(f"Integrity: {integrity['verdict']}", tone, "🛡️") + ui.pill(result["band"], result["tone"])
            + "".join(ui.pill(flag, "yellow", "⚠") for flag in (result["vetoes"] + result["flags"])[:4]),
            unsafe_allow_html=True,
        )
        body_col.caption(integrity["summary"] + " The posting text is untrusted data; the selected AI provider is told not to follow instructions inside it.")
        if integrity["verdict"] == "suspicious":
            st.error("This posting contains hidden or instruction-like text. Read the original page and decide whether to continue before creating an AI brief.")
            for finding in integrity["findings"][:5]:
                st.markdown(f"- **{ui.esc(finding['kind'])}** · {ui.esc(finding['detail'])}")


def desk_ats_check(ctx, job: dict, uploads: dict[str, object], saved_paths: dict[str, str]) -> None:
    with st.expander("🤖 ATS check · how an applicant-tracking system will read your PDFs", expanded=False):
        st.caption("Extracts the PDF text layer, checks contact details are machine-readable, and measures coverage of skills named in this posting. Missing skills without CV evidence are gaps to be honest about, never text to add.")
        match = rank_for(ctx, job)["match"]
        profile = load_application_profile(database_path().parent)
        any_document = False
        for kind, label in (("resume", "Resume"), ("letter", "Motivation letter")):
            content = None
            upload = uploads.get(kind)
            if upload is not None:
                content = upload.getvalue()
            elif saved_paths.get(kind):
                try:
                    from pathlib import Path
                    content = Path(saved_paths[kind]).read_bytes()
                except OSError:
                    content = None
            if not content:
                continue
            any_document = True
            st.markdown(f"#### {label}")
            try:
                text, pages, method = extract_pdf_text(content)
            except ValueError as exc:
                st.warning(str(exc))
                continue
            report = ats_report(text, page_count=pages, match_result=match, contact=profile, kind=kind)
            cols = st.columns(3)
            cols[0].markdown(ui.stat_card("Checks passed", f"{report['checks_passed']}/{report['checks_total']}", f"read with {method}", "✅", "teal"), unsafe_allow_html=True)
            cols[1].markdown(ui.stat_card("Skill coverage", f"{report['coverage_percent']}%" if report["coverage_percent"] is not None else "—", "skills named in posting", "🎯", "blue"), unsafe_allow_html=True)
            cols[2].markdown(ui.stat_card("Words", report["word_count"], f"{pages or '?'} page(s)", "📄", "grey"), unsafe_allow_html=True)
            st.dataframe([{"Check": item["check"], "Result": "✓" if item["ok"] else "✗", "Detail": item["detail"]} for item in report["checks"]], hide_index=True, width="stretch")
            st.markdown(
                "**Covered** " + ("".join(ui.pill(item, "green", "✓") for item in report["covered"]) or "—")
                + "<br>**In your CV evidence but not in this PDF** " + ("".join(ui.pill(item, "yellow", "+") for item in report["supported_but_missing"]) or "—")
                + "<br>**Gaps · no CV evidence (do not add)** " + ("".join(ui.pill(item, "red", "△") for item in report["gaps"]) or "—"),
                unsafe_allow_html=True,
            )
        if not any_document:
            st.info("Upload a reviewed PDF above (or save one) to run the check.")


# ---------------------------------------------------------------- Application angles
def desk_angle_selector(ctx, job: dict, language: str) -> dict:
    """Angle picker for Application desk. Returns the resolved angle plus brief inputs."""
    positioning = load_positioning()
    detected = angle_for(job, positioning, {})
    resolved = angle_for(job, positioning)
    job_id = int(job["id"])
    st.markdown("### Application angle")
    options = ["automatic", *ANGLE_IDS]
    current = resolved["angle"] if resolved["source"] == "manual" else "automatic"
    labels = {
        "automatic": f"Automatic · {positioning[detected['angle']]['icon']} {positioning[detected['angle']]['label']}",
        **{angle_id: f"{positioning[angle_id]['icon']} {positioning[angle_id]['label']}" for angle_id in ANGLE_IDS},
    }
    choice = st.radio("Sell yourself as", options, index=options.index(current), format_func=labels.get, horizontal=True, key=f"desk_angle_{job_id}",
                      help="Automatic reads the posting title and description. A manual choice is remembered for this role.")
    if choice != current:
        set_job_angle(job_id, None if choice == "automatic" else choice)
        st.rerun()
    profile = resolved["profile"]
    headline = profile["headline_de"] if language == "German" and profile.get("headline_de") else profile["headline_en"]
    with st.container(border=True):
        top, side = st.columns([0.68, 0.32])
        top.markdown(f"#### {profile['icon']} {ui.esc(profile['label'])}")
        top.markdown(f"**CV headline:** {ui.esc(headline)}")
        top.caption(f"{'Your manual choice' if resolved['source'] == 'manual' else 'Detected'} · {resolved['reason']} · confidence {resolved['confidence']}")
        top.markdown("".join(ui.pill(skill, "teal") for skill in profile["lead_skills"]), unsafe_allow_html=True)
        side.markdown("**CV order**")
        side.caption(" → ".join(profile["cv_section_order"]))
        base = resolve_base_resume(profile, ctx.project_root)
        side.markdown("**Base CV**")
        side.caption(str(base.name) if base else "Selected master CV (default)")
        if profile.get("base_resume_id"):
            side.caption(f"RxResume resume ID for this angle: `{profile['base_resume_id']}`")
        with st.expander("CV and letter instructions the AI brief will include for this angle"):
            st.markdown(brief_section(resolved, language))
        _go_button(ctx, "Edit both angles on the Positioning page", "Positioning", key=f"desk_angle_edit_{job_id}")
    return {
        "resolved": resolved,
        "section": brief_section(resolved, language),
        "angle_id": resolved["angle"],
        "base_resume": base,
        "resume_id": profile.get("base_resume_id", ""),
        "letter_id": profile.get("base_letter_id", ""),
    }


def positioning_page(ctx, jobs: list[dict]) -> None:
    st.info(
        "**What is Positioning?** It decides how you present yourself for each role. Your **🔹 primary career profile** is for roles close "
        "to what you already do. If you are also aiming at a neighbouring field, switch on the **🔸 adjacent-career profile**: it gets its own "
        "job titles, headline, pitch and base CV. Hirondesk then picks the right angle for every role, and your CV, letter and answers follow it.",
        icon="🧭",
    )
    enabled_before = angles_enabled()
    enabled_now = st.toggle(
        "Use two application angles for career transitions",
        value=enabled_before,
        key="positioning_two_angles_enabled",
        help="When off, every job uses the primary profile. When on, Python compares each posting with your configured titles and signal terms.",
    )
    if enabled_now != enabled_before:
        set_angles_enabled(enabled_now)
        st.cache_data.clear()
        st.rerun()
    if not enabled_now:
        st.info("Two-angle mode is off. Configure the primary profile below, or turn the option on to define an adjacent-career profile.")
    positioning = load_positioning()
    overrides = load_job_angles()
    active = [job for job in jobs if job.get("status") not in OUTCOMES]
    resolved = [(job, angle_for(job, positioning, overrides)) for job in active]
    counts = Counter(item["angle"] for _, item in resolved)
    ui.hero(
        "Setup · positioning",
        "Configure application angles",
        "Optionally use two profiles for a career transition. Python can detect the closer fit from the posting using your configured role titles and signal terms; you can override each role or keep one profile. Angles change framing and ordering, never facts.",
        stats=[(str(counts["primary"]), positioning["primary"]["short_label"] + " roles"), (str(counts["adjacent"]), positioning["adjacent"]["short_label"] + " roles"), (str(len(overrides)), "manual choices")],
    )
    columns = st.columns(2, gap="large")
    for column, angle_id in zip(columns, ANGLE_IDS):
        angle = positioning[angle_id]
        with column:
            with st.container(border=True):
                st.markdown(f"### {angle['icon']} {ui.esc(angle['label'])}")
                st.caption(f"For: {angle['for_roles']}")
                st.markdown(f"**EN headline** · {ui.esc(angle['headline_en'])}  \n**DE headline** · {ui.esc(angle['headline_de'])}")
                st.markdown("".join(ui.pill(skill, "violet" if angle_id == "adjacent" else "blue") for skill in angle["lead_skills"]), unsafe_allow_html=True)
                st.caption("CV order: " + " → ".join(angle["cv_section_order"]))
                st.metric("Active roles using this angle", counts[angle_id])

    tab_jobs, tab_edit = st.tabs(["🧭 Angle per role", "✏️ Edit the two angles"])
    with tab_jobs:
        st.caption("Change the Angle column to override a role. Choose ‘automatic’ to go back to detection. Only active roles are listed.")
        if not resolved:
            st.info("No active roles yet.")
        else:
            rows = [{
                "ID": int(job["id"]), "Role": str(job.get("title") or ""), "Company": str(job.get("company") or ""),
                "Detected": positioning[item["detected_angle"]]["short_label"], "Why": item["reason"], "Confidence": item["confidence"],
                "Angle": overrides.get(str(job["id"]), "automatic"),
            } for job, item in resolved]
            edited = st.data_editor(
                rows, hide_index=True, width="stretch", key="positioning_job_editor",
                disabled=["ID", "Role", "Company", "Detected", "Why", "Confidence"],
                column_config={"Angle": st.column_config.SelectboxColumn("Angle", options=["automatic", *ANGLE_IDS], required=True)},
            )
            records = edited.to_dict("records") if hasattr(edited, "to_dict") else list(edited)
            if st.button("Save angle choices", type="primary", key="positioning_save_jobs"):
                changes = {int(record["ID"]): (None if record["Angle"] == "automatic" else record["Angle"]) for record in records}
                changed = set_job_angles(changes)
                st.cache_data.clear()
                st.toast(f"Saved {changed} change(s).")
                st.rerun()
    with tab_edit:
        st.caption("Write in your own words. Headlines and pitches appear in briefs; lists are one item per line. Never add a skill or claim you cannot evidence. Pitches are left empty by default so that only your wording is used.")
        archive_options = archived_resume_options(ctx.project_root)
        edited_angles: dict[str, dict] = {}
        edit_columns = st.columns(2, gap="large")
        for column, angle_id in zip(edit_columns, ANGLE_IDS):
            angle = positioning[angle_id]
            with column:
                st.markdown(f"#### {angle['icon']} {ui.esc(angle['label'])}")
                values = {}
                values["label"] = st.text_input("Name", angle["label"], key=f"pos_{angle_id}_label")
                values["short_label"] = st.text_input("Short label (chips and tables)", angle["short_label"], key=f"pos_{angle_id}_short")
                values["icon"] = angle["icon"]
                values["for_roles"] = st.text_input("Roles this angle is for", angle["for_roles"], key=f"pos_{angle_id}_for")
                values["headline_en"] = st.text_input("CV headline · English", angle["headline_en"], key=f"pos_{angle_id}_hen")
                values["headline_de"] = st.text_input("CV headline · German", angle["headline_de"], key=f"pos_{angle_id}_hde")
                values["pitch_en"] = st.text_area("Your pitch · English (optional, 2–3 sentences)", angle["pitch_en"], height=90, key=f"pos_{angle_id}_pen")
                values["pitch_de"] = st.text_area("Your pitch · German (optional)", angle["pitch_de"], height=90, key=f"pos_{angle_id}_pde")
                values["interview_pitch_guidance"] = st.text_area("How to present yourself in interviews", angle["interview_pitch_guidance"], height=70, key=f"pos_{angle_id}_int")
                for field, label in (
                    ("lead_skills", "Lead skills, in order"), ("cv_section_order", "CV section order"), ("cv_guidance", "CV emphasis rules"),
                    ("letter_guidance", "Motivation letter storyline"), ("keywords_to_mirror", "Phrases worth mirroring"),
                    ("target_titles", "Job titles that mean this angle"), ("signal_terms", "Description words that point to this angle"),
                ):
                    values[field] = st.text_area(label, "\n".join(angle[field]), height=130, key=f"pos_{angle_id}_{field}")
                base_options = ["", *archive_options]
                current_base = angle.get("base_resume_path", "")
                if current_base and current_base not in base_options:
                    base_options.append(current_base)
                values["base_resume_path"] = st.selectbox(
                    "Base CV JSON for this angle", base_options, index=base_options.index(current_base),
                    format_func=lambda value: value or "Selected master CV (default)", key=f"pos_{angle_id}_base",
                    help="Archive a second Reactive Resume CV with `application-autopilot rx archive-resume RESUME_ID --format json` to make it selectable here.",
                )
                id_cols = st.columns(2)
                values["base_resume_id"] = id_cols[0].text_input("RxResume resume ID (optional)", angle.get("base_resume_id", ""), key=f"pos_{angle_id}_rid")
                values["base_letter_id"] = id_cols[1].text_input("RxResume letter ID (optional)", angle.get("base_letter_id", ""), key=f"pos_{angle_id}_lid")
                edited_angles[angle_id] = values
        buttons = st.columns([1, 1, 3])
        if buttons[0].button("Save angles", type="primary", key="positioning_save", width="stretch"):
            for angle_id in ANGLE_IDS:
                for field in LIST_FIELDS:
                    edited_angles[angle_id][field] = [line.strip() for line in str(edited_angles[angle_id][field]).splitlines() if line.strip()]
            save_positioning(edited_angles)
            st.cache_data.clear()
            st.toast("Both angles saved privately.")
            st.rerun()
        if buttons[1].button("Restore defaults", key="positioning_reset", width="stretch"):
            reset_positioning()
            for key in [key for key in st.session_state if str(key).startswith("pos_")]:
                st.session_state.pop(key, None)
            st.cache_data.clear()
            st.rerun()


# ================================================================ shared: data folder, readiness, commands
import sys as _sys  # noqa: E402
import time as _time  # noqa: E402
from pathlib import Path as _Path  # noqa: E402
from urllib.parse import urlsplit as _urlsplit  # noqa: E402

from application_autopilot import humanizer as _humanizer  # noqa: E402

from application_autopilot import apply_queue as _apply_queue  # noqa: E402
from application_autopilot import draft_queue as _drafts  # noqa: E402
from application_autopilot.application_answers import load_answer_catalog  # noqa: E402
from application_autopilot.application_preparation import build_application_brief, draft_output_names, save_prepared_pdf  # noqa: E402
from application_autopilot.claude_usage import install_statusline, bridge_command, statusline_state, usage_summary  # noqa: E402
from application_autopilot.command_runner import CommandError, background_tasks, clear_finished_tasks, run_in_background, run_in_terminal, stop_task, tail  # noqa: E402
from application_autopilot.document_render import RenderError, available_engine, render_markdown_pdf  # noqa: E402

READINESS_STATUSES = {"shortlisted", "preparing", "ready_for_review", "rxresume_saved"}


def _data() -> _Path:
    return database_path().parent


@st.cache_data(show_spinner=False, ttl=4)
def _queue_snapshot(data_dir: str) -> dict:
    return _drafts.load_queue(data_dir)


def readiness_for(job: dict) -> dict:
    data_dir = str(_data())
    return _drafts.document_state(int(job["id"]), data_dir, _queue_snapshot(data_dir))


def readiness_pill(state: dict) -> str:
    return ui.pill(state["label"], state["tone"], state["icon"])


def doc_states(jobs: list[dict]) -> dict[int, dict]:
    data_dir = str(_data())
    queue = _drafts.load_queue(data_dir)
    return {int(job["id"]): _drafts.document_state(int(job["id"]), data_dir, queue) for job in jobs}


def command_block(ctx, command: str, key: str, *, interactive: bool = True, background: bool | None = None, title: str = "",
                  runnable: bool = True, compact: bool = False) -> None:
    """Show a command with buttons that run it in Terminal or in the background.

    ``compact=True`` stacks the buttons at full width for narrow cards.
    """
    st.code(command, language="bash")
    background = (not interactive) if background is None else background
    with st.container(key=f"cmdbar_{key}"):
        if compact:
            terminal_slot, background_slot = st.container(), st.container()
        else:
            terminal_slot, background_slot, _ = st.columns([1, 1, 1.6] if background else [1, 2.6, 0.01], gap="small")
        terminal_clicked = terminal_slot.button(
            "▶ Run in Terminal", key=f"cmd_terminal_{key}", disabled=not runnable, width="stretch",
            help="Opens a Terminal window in the project folder with the virtual environment active and runs exactly this command. Prompts such as APPLY or SUBMIT appear there.",
        )
        background_clicked = background and background_slot.button(
            "⚙ Run in background", key=f"cmd_background_{key}", disabled=not runnable, width="stretch",
            help="Runs without a window. Follow its progress in the background panel at the top of every page.",
        )
    if terminal_clicked:
        try:
            launcher = run_in_terminal(command, project_root=_Path(ctx.project_root), data_dir=_data(), title=title or "Hirondesk")
            st.toast("Opened in Terminal.")
            st.caption(f"Launcher: {launcher}")
        except (CommandError, ValueError) as exc:
            st.error(str(exc))
    if background_clicked:
        try:
            task = run_in_background(command, project_root=_Path(ctx.project_root), data_dir=_data(), label=title)
            st.toast(f"Started in the background: {task['label']}")
        except (CommandError, ValueError) as exc:
            st.error(str(exc))


# ================================================================ Claude usage header (every page)
def _tokens(value: int | float | None) -> str:
    value = float(value or 0)
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.0f}k"
    return f"{value:.0f}"


def _reset_text(timestamp: float | None) -> str:
    if not timestamp:
        return ""
    reset = datetime.fromtimestamp(float(timestamp))
    remaining = max(0, int(float(timestamp) - _time.time()))
    hours, minutes = divmod(remaining // 60, 60)
    when = reset.strftime("%H:%M") if remaining < 20 * 3600 else reset.strftime("%a %H:%M")
    if hours >= 24:
        return f"{when} (in {hours // 24} d {hours % 24} h)"
    return f"{when} (in {hours} h {minutes:02d} min)" if hours else f"{when} (in {minutes} min)"


def _today_meaning(today: dict) -> str:
    if today.get("percent_basis") == "even_daily_share":
        return "of an even daily share of your weekly limit"
    if today.get("percent_basis") == "busiest_day":
        return "of your busiest day this week (estimate)"
    return ""


def _today_segment(today: dict) -> str:
    percent = today.get("percent")
    tooltip = (
        "100% = an even daily share of your weekly Claude limit (one seventh of the week). Measured from Claude Code's own weekly percentage."
        if today.get("percent_basis") == "even_daily_share"
        else "100% = your busiest day of the past week. An estimate from local logs; connect exact limits in Connections for a measure based on Claude's weekly limit."
    )
    if percent is None:
        return ('<span class="ap-usage-seg" title="A percentage appears once there is at least one earlier day to compare with, or once exact limits are connected.">'
                '<span class="ap-usage-label">Today</span><b>tracking started</b> · % appears from tomorrow</span>')
    return (f'<span class="ap-usage-seg" title="{ui.esc(tooltip)}"><span class="ap-usage-label">Today</span>{ui.usage_bar(percent)}'
            f'<b>{percent}%</b> {ui.esc(_today_meaning(today))}</span>')


def _four_week_segment(four: dict) -> str:
    percent = four.get("percent")
    if percent is None:
        return ""
    if four.get("basis") == "weekly_limits":
        meaning = "of 4 weeks of limits"
        tooltip = "Share of four weekly Claude limits used over the last 28 days, from Claude Code's own weekly readings."
    else:
        meaning = "vs. your busiest-day pace"
        tooltip = "Last 28 days compared with using Claude at your busiest day's pace every day. An estimate from local logs."
    return (f'<span class="ap-usage-seg" title="{ui.esc(tooltip)} {four.get("active_days", 0)} active day(s).">'
            f'<span class="ap-usage-label">4 weeks</span>{ui.usage_bar(percent)}<b>{percent}%</b> {ui.esc(meaning)}</span>')


def _usage_explainer(summary: dict) -> None:
    today = summary["today"]
    st.markdown("**Today's bar**")
    if today.get("percent_basis") == "even_daily_share":
        st.write(f"You have used {today['weekly_points']:.1f} percentage points of your weekly Claude limit today. "
                 f"Spread evenly, a week allows about 14.3 points per day, so today is at {today['percent']}% of that daily share. Above 100% is fine occasionally; it just means you are using tomorrow's share.")
    elif today.get("percent_basis") == "busiest_day":
        st.write(f"Today's work is {today['percent']}% of your busiest day in the past week ({today['days_of_history']} earlier day(s) recorded). "
                 "It shows how heavy today is compared with your own pattern; it is not Claude's official limit. Connect exact limits in Connections to measure against your plan's weekly limit instead.")
    else:
        st.write("Tracking has just started. The percentage appears once there is an earlier day to compare with, or as soon as exact limits are connected in Connections.")
    four = summary.get("four_weeks") or {}
    st.markdown("**4-week bar**")
    if four.get("basis") == "weekly_limits":
        st.write(f"Over the last 28 days you used {four.get('points', 0):.0f} percentage points of weekly limits, i.e. {four.get('percent')}% of four full weeks of limits. {four.get('active_days', 0)} active day(s).")
    elif four.get("percent") is not None:
        st.write(f"The last 28 days are {four['percent']}% of what you would use at your busiest day's pace every day ({four.get('active_days', 0)} active day(s), {four.get('requests', 0)} requests). An estimate from local logs.")
    else:
        st.write("Appears once there is usage history to compare with.")
    st.markdown("**Current session and week**")
    st.write("Claude Pro/Max limits work in rolling 5-hour sessions plus a weekly cap. The session bar shows how much of the current 5-hour session is used and when it resets; the week bar does the same for the weekly cap.")
    st.markdown("**What are tokens?**")
    st.write("Tokens are small pieces of text (about ¾ of a word) that Claude reads or writes. Most of the raw count is Claude re-reading context it has already seen (cache reads), which costs very little. That is why the bars weight writing and new reading much more than re-reading, and why the raw number is only shown here.")
    st.dataframe([
        {"Kind": "Written by Claude (output)", "Tokens today": f"{today.get('output_tokens', 0):,}", "Weight": "×5"},
        {"Kind": "New text read (input)", "Tokens today": f"{today.get('input_tokens', 0):,}", "Weight": "×1"},
        {"Kind": "Context saved for reuse (cache write)", "Tokens today": f"{today.get('cache_creation_input_tokens', 0):,}", "Weight": "×1.25"},
        {"Kind": "Context re-read (cache read)", "Tokens today": f"{today.get('cache_read_input_tokens', 0):,}", "Weight": "×0.1"},
    ], hide_index=True, width="stretch")
    st.caption(f"{today.get('requests', 0)} request(s) today, {today.get('autopilot_calls', 0)} of them by Hirondesk (drafts, translations, extraction).")


@st.cache_data(show_spinner=False, ttl=40)
def _usage(data_dir: str, minute_bucket: int) -> dict:
    return usage_summary(directory=data_dir)


@st.fragment(run_every=60)
def usage_header(ctx) -> None:
    data_dir = str(_data())
    try:
        summary = _usage(data_dir, int(_time.time() // 60))
    except Exception as exc:  # never break a page because of the tracker
        st.caption(f"Claude usage unavailable: {exc}")
        return
    today, session, weekly = summary["today"], summary["session"], summary["weekly"]
    segments = [_today_segment(today), _four_week_segment(summary.get("four_weeks") or {}), '<span class="ap-usage-sep"></span>']
    if session.get("source") == "claude_code":
        percent = session.get("used_percentage")
        segments.append(
            f'<span class="ap-usage-seg" title="Exact, from Claude Code: share of your plan&#39;s 5-hour session limit used so far.">'
            f'<span class="ap-usage-label">Current session</span>{ui.usage_bar(percent)}<b>{round(float(percent or 0))}%</b>'
            f' · resets {ui.esc(_reset_text(session.get("resets_at")))}</span>'
        )
    elif session.get("source") == "estimate":
        percent = session.get("used_percentage")
        started = datetime.fromtimestamp(float(session["start"])).strftime("%H:%M") if session.get("start") else ""
        detail = f"~{percent}% of your busiest session" if percent is not None else f"active since {started}"
        segments.append(
            f'<span class="ap-usage-seg" title="Estimate from local logs, compared with your busiest 5-hour session of the past week. Connect exact limits in Connections for Claude&#39;s own percentage.">'
            f'<span class="ap-usage-label">Current session</span>{ui.usage_bar(min(100, percent)) if percent is not None else ""}'
            f'<b>{ui.esc(detail)}</b> · resets ≈ {ui.esc(_reset_text(session.get("resets_at")))}</span>'
        )
    else:
        segments.append('<span class="ap-usage-seg"><span class="ap-usage-label">Current session</span>no requests in the last 5 h · a new session starts with your next request</span>')
    if weekly:
        segments += ['<span class="ap-usage-sep"></span>', f'<span class="ap-usage-seg"><span class="ap-usage-label">Week</span>{ui.usage_bar(weekly.get("used_percentage"))}<b>{round(float(weekly.get("used_percentage") or 0))}%</b> · resets {ui.esc(_reset_text(weekly.get("resets_at")))}</span>']
    if summary.get("limit_hit"):
        hit = summary["limit_hit"]
        segments.append(ui.pill("Limit reached" + (f" · resets {hit['resets_text']}" if hit.get("resets_text") else ""), "red", "⛔"))
    queue = _drafts.load_queue(data_dir)
    counts = Counter(item["status"] for item in queue["items"])
    counts["running"] += counts["reviewing"] + counts["cancel_requested"]
    waiting = counts["queued"] + counts["running"]
    to_review = sum(1 for item in queue["items"] if item["status"] == "drafted" and not item.get("approved_at"))
    if waiting or to_review or queue.get("paused"):
        segments += ['<span class="ap-usage-sep"></span>', f'<span class="ap-usage-seg"><span class="ap-usage-label">Draft queue</span>'
                     + (f'<b>{counts["running"]}</b> drafting · <b>{counts["queued"]}</b> waiting · ' if waiting else "")
                     + f'<b>{to_review}</b> to review' + (" · ⏸ paused" if queue.get("paused") else "") + "</span>"]
    try:
        from application_autopilot.apply_session import read_session

        live = read_session(data_dir)
        if live.get("alive"):
            waiting = live.get("status") == "waiting"
            segments += ['<span class="ap-usage-sep"></span>', ui.pill(
                ("Application session: waiting for you" if waiting else "Application session running") + (f" · {live.get('current_title')}" if live.get("current_title") else ""),
                "yellow" if waiting else "violet", "🚀")]
    except Exception:
        pass
    if session.get("source") == "claude_code" and session.get("as_of"):
        note = f"exact limits from Claude Code · as of {datetime.fromtimestamp(float(session['as_of'])).strftime('%H:%M')}"
    elif summary.get("bridge_connected"):
        note = "exact limits appear after your next interactive Claude Code message"
    else:
        note = "session is an estimate from local logs"
    segments.append(f'<span class="ap-usage-note">{ui.esc(note)}</span>')
    st.markdown('<div class="ap-usage">' + "".join(segments) + "</div>", unsafe_allow_html=True)
    with st.popover("ⓘ What do these numbers mean?"):
        _usage_explainer(summary)

    tasks = background_tasks(_data())
    recent = [task for task in tasks if task["state"] == "running" or _time.time() - float(task.get("started") or 0) < 1800]
    if recent:
        running = sum(task["state"] == "running" for task in recent)
        with st.expander(f"⚙ Background commands · {running} running · {len(recent) - running} recent", expanded=False):
            for task in recent:
                tone = {"running": "blue", "done": "green", "failed": "red"}.get(task["state"], "grey")
                st.markdown(ui.pill(task["state"], tone) + f" **{ui.esc(task['label'])}** <small style='color:#627d98'>{datetime.fromtimestamp(task['started']).strftime('%H:%M:%S')}</small>", unsafe_allow_html=True)
                st.code(tail(task["log"], 15) or "(no output yet)", language=None)
                if task["state"] == "running" and st.button("Stop", key=f"task_stop_{task['id']}"):
                    stop_task(_data(), task["id"])
                    st.rerun()
            if st.button("Clear finished", key="tasks_clear"):
                clear_finished_tasks(_data())
                st.rerun()


def setup_check_panel(ctx) -> None:
    """Connections page: run `application-autopilot doctor` (secrets are never printed)."""
    st.markdown("### Setup check")
    st.caption("Checks Python and browser setup plus any Reactive Resume, cloud, or AI integrations you configured. Reactive Resume and cloud sync are optional; secrets are never printed. Output appears in the background panel at the top of the page.")
    job_id = st.number_input("Also check one job (optional)", min_value=0, value=0, step=1, key="doctor_job_id", help="0 = skip the job check")
    command = "application-autopilot doctor" + (f" --job {int(job_id)}" if job_id else "")
    command_block(ctx, command, key="doctor_run", interactive=False, title="Setup check")


def claude_usage_panel(ctx) -> None:
    """Connections page: usage details and the opt-in status-line bridge."""
    st.markdown("### Claude usage tracker")
    summary = usage_summary(directory=str(_data()))
    session = summary["session"]
    ui.stat_row([
        ("Today", f"{summary['today']['percent']}%" if summary["today"].get("percent") is not None else "—", _today_meaning(summary["today"]) or "tracking started", "🤖", "blue"),
        ("Current session", f"{round(float(session['used_percentage']))}%" if session.get("used_percentage") is not None else "—",
         "exact" if session.get("source") == "claude_code" else ("estimate" if session.get("source") == "estimate" else "no active session"), "⏱", "teal"),
        ("Resets", _reset_text(session.get("resets_at")).split(" (")[0] or "—", "5-hour window", "↻", "violet"),
        ("Hirondesk today", summary["today"]["autopilot_calls"], f"${summary['today']['autopilot_cost_usd']:.2f} list-price equivalent", "⚙️", "grey"),
    ])
    st.caption("Today and the session estimate come from Claude Code's local transcripts and Hirondesk's own call log. Nothing is sent anywhere.")
    with st.expander("ⓘ What do these numbers mean?"):
        _usage_explainer(summary)
    state = statusline_state()
    with st.container(border=True):
        st.markdown("**Exact session % and reset time**")
        st.caption("Claude Code shares your plan's 5-hour and weekly usage (percent and reset time) with its status line. Connecting Hirondesk's tiny status-line bridge saves only those numbers to your private data folder. They update whenever you use Claude Code interactively.")
        python = _sys.executable
        if state["ours"]:
            st.success("Connected. " + ("Exact numbers are available." if summary.get("bridge_connected") else "Send one message in an interactive Claude Code session to fill them in."))
        elif not state["readable"]:
            st.error(f"{state['path']} could not be read. Fix it before connecting.")
        else:
            agree = st.checkbox(f"Allow Hirondesk to add its status line to {state['path']} (a backup is written first)", key="usage_bridge_consent")
            if state["command"]:
                st.info(f"You already have a status line: `{state['command'][:120]}`. Hirondesk can wrap it so it keeps showing exactly as before.")
            label = "Connect and keep my status line" if state["command"] else "Connect status line"
            if st.button(label, type="primary", disabled=not agree, key="usage_bridge_connect"):
                try:
                    st.success(install_statusline(python, _data(), keep_existing=bool(state["command"])))
                except (OSError, ValueError) as exc:
                    st.error(str(exc))
        with st.expander("Set it up by hand instead"):
            st.code(json.dumps({"statusLine": {"type": "command", "command": bridge_command(python, _data()), "padding": 0}}, indent=2), language="json")


# ================================================================ Application desk: batch drafting queue
def _brief_inputs(ctx) -> dict:
    root = _Path(ctx.project_root)
    data_root = database_path().parent.resolve()
    master = None
    try:
        candidate = json.loads((data_root / "candidate_profile.json").read_text(encoding="utf-8"))
        reference = candidate.get("sources", {}).get("master_resume", {}).get("path")
        if reference:
            reference_path = _Path(str(reference)).expanduser()
            candidates = ([reference_path] if reference_path.is_absolute()
                          else [data_root / reference_path, root / reference_path])
            master = next(
                path.resolve() for path in candidates
                if path.is_file() and any(
                    path.resolve() == base or base in path.resolve().parents
                    for base in (data_root, root.resolve())
                )
            )
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        master = None
    return {
        "evidence": load_candidate_evidence(root),
        "answers": load_answer_catalog(_data())["answers"],
        "master": master,
        "german": _data() / "candidate_profile_de.json",
    }


def queue_drafts(ctx, jobs: list[dict]) -> tuple[list[dict], list[str]]:
    """Build queue-mode briefs and enqueue them. Returns (added items, skipped messages)."""
    inputs = _brief_inputs(ctx)
    entries, skipped = [], []
    for job in jobs:
        if integrity_for(job)["verdict"] == "suspicious":
            skipped.append(f"{job.get('title')} @ {job.get('company')}: posting flagged as suspicious; prepare it in detail mode after checking it.")
            continue
        language = str(detect_job_language(job).get("language") or "English")
        resolved = angle_for(job)
        base = resolve_base_resume(resolved["profile"], ctx.project_root)
        try:
            brief = build_application_brief(
                job, inputs["evidence"], inputs["answers"], language=language, data_dir=_data(),
                master_resume_path=base or inputs["master"] or "", german_profile_path=inputs["german"],
                positioning_section=brief_section(resolved, language), angle_id=resolved["angle"], output_mode="markdown",
            )
        except (OSError, ValueError) as exc:
            skipped.append(f"{job.get('title')} @ {job.get('company')}: {exc}")
            continue
        resume_name, letter_name = draft_output_names(language, resolved["angle"])
        entries.append({"job_id": int(job["id"]), "title": job.get("title"), "company": job.get("company"), "workspace": str(brief.parent),
                        "language": language, "angle": resolved["angle"], "resume_name": resume_name, "letter_name": letter_name})
    added = _drafts.enqueue(entries, _data())
    if added:
        _drafts.set_paused(False, directory=_data())
        _drafts.start_worker(_data())
    _queue_snapshot.clear()
    return added, skipped


def desk_batch(ctx, jobs: list[dict]) -> None:
    from application_autopilot.ai_provider import claude_subscription_status

    eligible = sort_by_score(ctx, [job for job in jobs if job.get("status") in READINESS_STATUSES and str(job.get("url") or "").strip()])
    states = doc_states(eligible)
    st.markdown("### 1 · Choose the roles to draft")
    st.caption("Claude drafts a tailored CV and motivation letter for each selected role, one after another, in the background. You can keep working or leave this page; marks on every job card show the progress.")
    if not eligible:
        st.info("Shortlist roles first (Rank & shortlist). They appear here.")
        return
    only_missing = st.toggle("Only roles without ready documents", value=True, key="batch_only_missing")
    rows_source = [job for job in eligible if not only_missing or states[int(job["id"])]["state"] in {"none", "failed", "partial"}]
    positioning = load_positioning()
    overrides = load_job_angles()
    rows = [{
        "Draft": False,
        "ID": int(job["id"]),
        "Role": str(job.get("title") or ""),
        "Company": str(job.get("company") or ""),
        "Angle": positioning[angle_for(job, positioning, overrides)["angle"]]["short_label"],
        "Language": str(detect_job_language(job).get("language") or ""),
        "Score": rank_for(ctx, job)["score"],
        "Documents": f"{states[int(job['id'])]['icon']} {states[int(job['id'])]['label']}",
        "Integrity": integrity_for(job)["verdict"],
    } for job in rows_source]
    if not rows:
        st.success("Every eligible role already has drafts or documents. Switch the filter off to re-draft one.")
    else:
        everything, version = select_all_table_box("batch_select_all_box", f"Select all {len(rows)} roles")
        for row in rows:
            row["Draft"] = everything
        edited = st.data_editor(
            rows, hide_index=True, width="stretch", key=f"batch_editor_{only_missing}_{version}",
            disabled=[key for key in rows[0] if key != "Draft"],
            column_config={"Draft": st.column_config.CheckboxColumn("Draft", width="small"), "Score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100, format="%d")},
        )
        records = edited.to_dict("records") if hasattr(edited, "to_dict") else list(edited)
        chosen_ids = [int(record["ID"]) for record in records if record.get("Draft")]
        chosen = [job for job in eligible if int(job["id"]) in chosen_ids]
        ready, reason = claude_subscription_status()
        if not ready:
            st.warning(reason)
            _go_button(ctx, "Open Connections to sign in to Claude Code", "Connections", key="batch_connections")
        consent = st.checkbox(
            "Allow Claude Code to read each selected role's private brief and write draft files only inside that role's workspace "
            "(file tools only: no shell, web, MCP or saved session). Drafts stay unapproved until I review them.",
            key="batch_consent",
        )
        if st.button(f"✍️ Queue Claude drafts for {len(chosen)} role(s)", type="primary", disabled=not (chosen and consent and ready), key="batch_queue_button"):
            added, skipped = queue_drafts(ctx, chosen)
            if added:
                st.success(f"Queued {len(added)} role(s). Claude works through them one after another in the background.")
            for message in skipped:
                st.warning(message)
            if not added and not skipped:
                st.info("Those roles are already in the queue.")
    writing_settings_box()
    rewrite_approved_section(ctx, jobs)
    draft_queue_monitor(ctx)
    drafts_review(ctx, eligible)
    humanizer_tool("desk")


@st.fragment(run_every=6)
def draft_queue_monitor(ctx) -> None:
    data_dir = _data()
    queue = _drafts.load_queue(data_dir)
    items = queue["items"]
    st.markdown("### 2 · Draft queue")
    running = _drafts.worker_running(data_dir)
    waiting = [item for item in items if item["status"] == "queued"]
    status_line = "🟢 Claude is drafting in the background" if running else ("⏸ Paused · " + queue.get("pause_reason", "") if queue.get("paused") else ("⏳ Waiting to start" if waiting else "⚪ Idle"))
    head, actions = st.columns([0.6, 0.4])
    head.markdown(f"**{status_line}** · {len(waiting)} waiting")
    buttons = actions.columns(3)
    if buttons[0].button("▶ Start / resume", key="queue_start", disabled=running or not (waiting or queue.get("paused")), width="stretch"):
        _drafts.set_paused(False, directory=data_dir)
        _drafts.start_worker(data_dir)
        st.rerun()
    if buttons[1].button("⏸ Pause", key="queue_pause", disabled=queue.get("paused"), width="stretch", help="The current draft finishes; the next one waits."):
        _drafts.set_paused(True, "Paused by you", data_dir)
        st.rerun()
    if buttons[2].button("🧹 Clear done", key="queue_clear", width="stretch"):
        _drafts.clear_finished(data_dir)
        st.rerun()
    if not items:
        st.caption("Nothing queued yet.")
        return
    tones = {"queued": "blue", "running": "violet", "reviewing": "violet", "cancel_requested": "yellow", "drafted": "teal", "failed": "red", "cancelled": "grey", "paused_limit": "yellow"}
    labels = {"queued": "Waiting", "running": "Drafting…", "reviewing": "Reviewing & humanizing…", "cancel_requested": "Stopping…", "drafted": "Drafted", "failed": "Failed", "cancelled": "Cancelled", "paused_limit": "Paused · limit"}
    queued_ids = [item["id"] for item in waiting]
    for item in items[-25:]:
        with st.container(border=True):
            left, right = st.columns([0.72, 0.28], vertical_alignment="center")
            order = f"#{queued_ids.index(item['id']) + 1} " if item["id"] in queued_ids else ""
            left.markdown(ui.pill(labels.get(item["status"], item["status"]), tones.get(item["status"], "grey")) + (ui.pill("Humanizer rewrite", "violet", "✍️") if item.get("mode") == "rewrite" else "") + f" **{order}{ui.esc(item['title'])}** · {ui.esc(item['company'])} "
                          + f"<small style='color:#627d98'>{ui.esc(item['language'])} · {ui.esc(item['angle'])}" + (" · approved" if item.get("approved_at") else "") + "</small>", unsafe_allow_html=True)
            if item.get("error"):
                left.caption(item["error"][:300])
            if item.get("review_summary"):
                left.caption("🔎 " + item["review_summary"][:300])
            controls = right.columns(3)
            if item["status"] == "queued":
                if controls[0].button("↑", key=f"q_up_{item['id']}", width="stretch"):
                    _drafts.move_item(item["id"], -1, data_dir)
                    st.rerun()
                if controls[1].button("↓", key=f"q_down_{item['id']}", width="stretch"):
                    _drafts.move_item(item["id"], 1, data_dir)
                    st.rerun()
            if item["status"] in {"queued", "running"} and controls[2].button("✕", key=f"q_cancel_{item['id']}", help="Cancel", width="stretch"):
                _drafts.cancel_item(item["id"], data_dir)
                st.rerun()
            if item["status"] in {"failed", "cancelled", "paused_limit"} and controls[2].button("↻", key=f"q_retry_{item['id']}", help="Retry", width="stretch"):
                _drafts.retry_item(item["id"], data_dir)
                _drafts.start_worker(data_dir)
                st.rerun()
    with st.expander("Prefer to watch it live? Run the queue in Terminal"):
        command_block(ctx, "application-autopilot drafts run", key="drafts_run", interactive=True, background=False, title="Claude draft queue")


def _writing_chip(check: dict) -> str:
    return ui.pill(f"{check['label']} · {check['strong']} strong / {check['weak']} weak", check["tone"], "✍️")


def _findings_list(check: dict, limit: int = 25) -> None:
    for item in check["findings"][:limit]:
        st.markdown(f"{'🔴' if item['strong'] else '🟡'} **§{item['section']} {ui.esc(item['name'])}** <small style='color:#627d98'>line {item['line']}</small><br>"
                    f"<small>{ui.esc(item['excerpt'])}</small><br><small style='color:#486581'>→ {ui.esc(item['hint'])}</small>", unsafe_allow_html=True)


def review_and_writing_panel(job: dict, drafts: dict, texts: dict, language: str) -> None:
    """Reviewer findings and the live writing check for one role's drafts, with Humanize buttons."""
    from application_autopilot import application_review as review
    from application_autopilot.ai_provider import provider_label, provider_status

    quality = review.load_quality(drafts.get("workspace"))
    job_id = int(job["id"])
    part = quality.get("review") or {}
    if part:
        st.markdown(f"**Hiring-manager review:** {ui.esc(part.get('verdict') or '')}", unsafe_allow_html=True)
        requirements = part.get("requirements") or []
        if requirements:
            status_icon = {"covered": "✅ covered", "bridged": "🌉 bridged", "gap": "⛔ gap", "missing_have_it": "➕ you have it, not mentioned"}
            st.dataframe([{"Requirement": item.get("requirement"), "Priority": item.get("priority"), "Status": status_icon.get(item.get("status"), item.get("status")),
                           "Where": item.get("where")} for item in requirements], hide_index=True, width="stretch")
        if part.get("applied"):
            with st.expander(f"Edits the reviewer applied · {len(part['applied'])}"):
                for item in part["applied"]:
                    st.markdown(f"- **{item['file']} · {item['reason']}**: {ui.esc(item['why'])}<br><small>“{ui.esc(item['old'][:140])}” → “{ui.esc(item['new'][:140])}”</small>", unsafe_allow_html=True)
        if part.get("skipped"):
            with st.expander(f"Edits not applied · {len(part['skipped'])}"):
                for item in part["skipped"]:
                    st.markdown(f"- **{item['file']} · {item['reason']}** ({ui.esc(item.get('skipped', ''))}): {ui.esc(item['why'])}<br><small>“{ui.esc(item['new'][:200])}”</small>", unsafe_allow_html=True)
        if part.get("stretches"):
            st.warning("**Stretches · keep, soften or drop?**\n\n" + "\n".join(f"- {item['claim']}: {item['why']}" for item in part["stretches"]))
        if part.get("grounding_flags"):
            st.error("**Facts to check**\n\n" + "\n".join(f"- {item['claim']}: {item['problem']}" for item in part["grounding_flags"]))
        notes = {key: value for key, value in (part.get("notes") or {}).items() if value and str(value).strip().casefold() not in {"no issues", "none"}}
        if notes:
            with st.expander("Reviewer notes"):
                for key, value in notes.items():
                    st.markdown(f"**{key.replace('_', ' ').capitalize()}:** {ui.esc(value)}", unsafe_allow_html=True)
    elif quality:
        st.caption("The reviewer pass did not run for these drafts. " + " ".join(quality.get("problems", [])))
    else:
        st.caption("These drafts were made before the reviewer existed (or by hand). Run it with the button below.")
    for problem in quality.get("problems", []):
        st.caption("ℹ️ " + problem)
    sources = review.sources_text(drafts["workspace"]) if drafts.get("workspace") else ""
    ai_ready, ai_reason = provider_status()
    st.caption(f"AI review sends the job posting, CV and letter drafts, and selected source text to {provider_label()}. Humanize sends the selected draft text and any supplied tone preferences to that provider.")
    if not ai_ready:
        st.info(ai_reason)
    columns = st.columns(2)
    for column, kind, label in ((columns[0], "resume_md", "CV"), (columns[1], "letter_md", "Motivation letter")):
        with column:
            text = texts.get(kind, "")
            if not text:
                continue
            check = _humanizer.scan(text, kind="resume" if kind == "resume_md" else "letter", language=language)
            st.markdown(f"**{label}** " + _writing_chip(check), unsafe_allow_html=True)
            if kind == "letter_md":
                body = review._body_words(text)
                st.caption(f"Letter body: {body} words" + (" · aim for 250 to 350 so it fits one page" if body > 360 or body < 180 else ""))
            flags = review.grounding_audit(text, sources, kind="resume" if kind == "resume_md" else "letter") if sources else []
            for flag in flags[:8]:
                st.error(f"Line {flag['line']}: {flag['problem']}")
            with st.expander(f"Writing findings · {len(check['findings'])}", expanded=check["verdict"] == "rewrite"):
                _findings_list(check)
                if not check["findings"]:
                    st.caption("Nothing found.")
            if st.button(f"✍️ Humanize the {label.lower()} with AI", key=f"humanize_{kind}_{job_id}", width="stretch",
                         disabled=not drafts.get(kind) or not ai_ready, help="Rewrites AI-sounding passages with the selected provider. Keeps every fact, number and heading; a rewrite that loses or adds a fact is rejected. Your current edits are saved first."):
                drafts[kind].write_text(text, encoding="utf-8")
                with st.spinner("AI is rewriting with the Humanizer…"):
                    try:
                        result = review.humanize_file(drafts[kind], kind="resume" if kind == "resume_md" else "letter", language=language,
                                                      context=str(job.get("company") or ""), directory=_data())
                    except _humanizer.HumanizeError as exc:
                        st.error(str(exc))
                        result = None
                if result:
                    st.session_state.pop(f"review_{kind}_{job_id}_{drafts['workspace'].name}", None)
                    st.toast(f"Humanized: {result['before']['strong']} → {result['after']['strong']} strong tell(s)." if result["changed"] else "Nothing needed changing.")
                    st.rerun()
    if st.button("🔎 Run the reviewer and humanizer again", key=f"rereview_{job_id}",
                 disabled=not ai_ready,
                 help="Hiring-manager review (requirement coverage, keyword and grounding edits), then the Humanizer on anything still AI-sounding. Uses your selected AI provider; saves your current edits first."):
        for kind in ("resume_md", "letter_md"):
            if drafts.get(kind) and texts.get(kind):
                drafts[kind].write_text(texts[kind], encoding="utf-8")
        from application_autopilot.posting_integrity import clean_posting_text

        with st.spinner("Reviewing and humanizing… (about a minute)"):
            result = review.finish_drafts(drafts["workspace"], resume_md=drafts["resume_md"], letter_md=drafts["letter_md"],
                                          language=language or "English", posting=clean_posting_text(job), directory=_data())
        for kind in ("resume_md", "letter_md"):
            st.session_state.pop(f"review_{kind}_{job_id}_{drafts['workspace'].name}", None)
        st.toast("; ".join(result.get("steps", []) + result.get("problems", []))[:300] or "Done.")
        st.rerun()


def tone_settings_box() -> None:
    """CV + letter tone: appeal to the hiring manager, optional light humor in the candidate's own voice."""
    from application_autopilot import tone as _tone

    tone = _tone.load_tone(_data())
    state = ("humor on · " + tone["level"]) if tone["humor"] else "humor off"
    with st.expander(f"😄 Tone of CV and letter · {state}", expanded=False):
        st.caption("Every CV and motivation letter is written to win over the hiring manager or recruiter: the strongest evidence first, plain and human. "
                   "With humor on, the letter opens with a short, self-aware line in the spirit of your own line below (adapted to the role, subtler in German "
                   "and for conservative employers), and the CV gets at most a light half-sentence in the profile. Facts and numbers never change for a joke. "
                   "The reviewer and the Humanizer keep the humor instead of editing it out. Applies to new drafts and Humanizer rewrites.")
        humor = st.toggle("Include light humor", value=tone["humor"], key="tone_humor")
        level = st.radio("How much", list(_tone.LEVELS), format_func=lambda value: {"subtle": "Subtle · one light touch", "warm": "Warm · one or two touches"}[value],
                         index=list(_tone.LEVELS).index(tone["level"]), horizontal=True, key="tone_level", disabled=not humor)
        in_resume = st.checkbox("Also a light touch in the CV profile (otherwise the CV stays strictly factual)", value=tone["in_resume"], key="tone_in_resume", disabled=not humor)
        sample = st.text_area("Your line (the voice the AI follows)", value=tone["sample"], height=130, key="tone_sample", disabled=not humor)
        if st.button("Save tone", key="tone_save", type="primary"):
            _tone.save_tone(_data(), humor=humor, level=level, in_resume=in_resume, sample=sample)
            st.toast("Saved. New drafts and rewrites use this tone.")
            st.rerun()


def writing_settings_box() -> None:
    from application_autopilot import application_review as review
    from application_autopilot.ai_provider import provider_label

    tone_settings_box()
    settings = review.load_settings(_data())
    with st.expander("✍️ Review & Humanizer · Humanizer always on" + (" · reviewer on" if settings["review"] else " · reviewer off"), expanded=False):
        st.caption("Every CV, motivation letter and answer the selected AI provider writes goes through the Humanizer, so it reads like you wrote it. "
                   "A rewrite that loses or adds any fact, number or heading is thrown away and the draft kept. Before that, a second AI pass "
                   "reviews each new draft like a hiring manager: every posting requirement covered or honestly bridged, missed keywords you truly "
                   f"have, and a fact check against your master CV. These steps send the draft text and selected supporting facts to {provider_label()}; "
                   "the review makes an additional AI request. You can switch the review off.")
        review_on = st.toggle("Hiring-manager review of new drafts", value=settings["review"], key="ws_review")
        if review_on != settings["review"]:
            review.save_settings({"review": review_on}, _data())
            st.toast("Saved.")


def rewrite_approved_section(ctx, jobs: list[dict]) -> None:
    """Approved roles: queue a Humanizer rewrite; the new drafts come back for review and approval."""
    from application_autopilot.ai_provider import provider_label, provider_status

    ai_ready, ai_reason = provider_status()
    states = doc_states(jobs)
    approved = sort_by_score(ctx, [job for job in jobs if states[int(job["id"])]["state"] == "ready"])
    if not approved:
        return
    with st.expander(f"✍️ Rewrite approved documents with the Humanizer · {len(approved)} role(s)"):
        st.caption(f"For CVs and letters you approved before the Humanizer was always on. {provider_label()} rewrites the latest approved text so it reads "
                   "like you; facts, numbers and headings stay. The result comes back under 3 · Review and approve as newer drafts. "
                   "Your current PDFs stay in Apply now until you approve the new version. Each selected document and its job context are sent to the selected provider.")
        if not ai_ready:
            st.info(ai_reason)
        rows = [{"Rewrite": False, "Role": job.get("title"), "Company": job.get("company"),
                 "Writing": _humanizer.scan(states[int(job["id"])]["drafts"]["letter_md"].read_text(encoding="utf-8", errors="replace"), kind="letter")["label"]
                 if states[int(job["id"])]["drafts"].get("letter_md") else "no Markdown draft",
                 "id": int(job["id"])} for job in approved]
        everything, version = select_all_table_box("rewrite_select_all_box", f"Select all {len(rows)} roles")
        for row in rows:
            row["Rewrite"] = everything
        edited = st.data_editor(rows, hide_index=True, width="stretch", key=f"rewrite_approved_editor_{version}",
                                disabled=["Role", "Company", "Writing"], column_config={"Rewrite": st.column_config.CheckboxColumn("Rewrite", width="small"), "id": None})
        records = edited.to_dict("records") if hasattr(edited, "to_dict") else list(edited)
        chosen = [job for job in approved if int(job["id"]) in {int(record["id"]) for record in records if record.get("Rewrite")}]
        left, right = st.columns(2)
        run_selected = left.button(f"✍️ Rewrite {len(chosen)} selected", key="rewrite_selected", type="primary", disabled=not chosen or not ai_ready, width="stretch")
        run_all = right.button(f"✍️ Rewrite all {len(approved)}", key="rewrite_all", disabled=not ai_ready, width="stretch")
        if run_selected or run_all:
            _queue_rewrite(chosen if run_selected else approved)


def _queue_rewrite(jobs: list[dict]) -> None:
    added, skipped = _drafts.enqueue_rewrite(jobs, _data())
    if added:
        _drafts.set_paused(False, directory=_data())
        _drafts.start_worker(_data())
        st.toast(f"Rewriting {len(added)} role(s) in the background. They appear under Review and approve when done.")
    for message in skipped:
        st.warning(message)
    _queue_snapshot.clear()
    if added:
        st.rerun()


def answer_writing_check(entries: list[dict]) -> None:
    """Writing check for answers waiting for review, with a Humanize button per flagged answer."""
    from application_autopilot.application_answers import replace_answer_text
    from application_autopilot.ai_provider import provider_label, provider_status

    ai_ready, ai_reason = provider_status()

    waiting = [item for item in entries if not item.get("approved_for_reuse") and str(item.get("answer") or "").strip()]
    checks = [(item, _humanizer.scan(str(item["answer"]), kind="answer", language=str(item.get("language") or ""))) for item in waiting]
    flagged = [(item, check) for item, check in checks if check["verdict"] != "clean"]
    note = st.session_state.pop("answers_humanized_note", "")
    if note:
        st.success(note)
    if not flagged:
        if waiting:
            st.caption(f"✍️ Writing check: all {len(waiting)} answer(s) waiting for review read human.")
        return
    with st.expander(f"✍️ Writing check · {len(flagged)} answer(s) still sound AI-written", expanded=False):
        st.caption(f"Humanize sends the selected answer to {provider_label()} and rewrites it without changing facts or numbers; it stays unapproved until you tick approval.")
        if not ai_ready:
            st.info(ai_reason)
        for item, check in flagged[:20]:
            st.markdown(f"**{ui.esc(item['question'])}** " + _writing_chip(check), unsafe_allow_html=True)
            st.caption(str(item["answer"])[:400])
            _findings_list(check, limit=6)
            if st.button("✍️ Humanize this answer", key=f"humanize_answer_{item['id']}", disabled=not ai_ready):
                with st.spinner("Rewriting…"):
                    try:
                        result = _humanizer.humanize(str(item["answer"]), kind="answer", language=str(item.get("language") or ""), operation="humanize answer")
                        if result["changed"]:
                            replace_answer_text(item["id"], result["text"], note="Rewritten by the Humanizer; check it before approving.", data_dir=_data())
                        st.toast("Rewritten." if result["changed"] else "Nothing needed changing.")
                        st.rerun()
                    except (_humanizer.HumanizeError, ValueError) as exc:
                        st.error(str(exc))
            st.divider()


def humanizer_tool(key: str = "tool") -> None:
    """Paste any text (e-mail, LinkedIn message, answer, post) and make it read like you wrote it."""
    from application_autopilot.ai_provider import provider_label, provider_status

    ai_ready, ai_reason = provider_status()

    with st.expander("✍️ Humanize any text · e-mails, LinkedIn messages, answers"):
        kinds = {"message": "Message or e-mail", "answer": "Application answer", "letter": "Letter", "text": "Other text"}
        top = st.columns([1, 1])
        kind = top[0].selectbox("Kind of text", list(kinds), format_func=kinds.get, key=f"ht_kind_{key}")
        sample = top[1].text_input("Optional: a sentence or two you wrote yourself (to match your voice)", key=f"ht_sample_{key}")
        text = st.text_area("Text", height=180, key=f"ht_text_{key}", placeholder="Paste the text here…")
        st.caption(f"Choosing Rewrite sends the pasted text and optional writing sample to {provider_label()}.")
        if not ai_ready:
            st.info(ai_reason)
        if text.strip():
            check = _humanizer.scan(text, kind=kind)
            st.markdown(_writing_chip(check) + f" <small>{check['words']} words · {check['characters']} characters</small>", unsafe_allow_html=True)
            _findings_list(check, limit=12)
        if st.button("Rewrite with the Humanizer", key=f"ht_go_{key}", disabled=not text.strip() or not ai_ready, type="primary"):
            with st.spinner("The selected AI provider is rewriting…"):
                try:
                    st.session_state[f"ht_result_{key}"] = _humanizer.humanize(text, kind=kind, sample=sample)
                except _humanizer.HumanizeError as exc:
                    st.error(str(exc))
        result = st.session_state.get(f"ht_result_{key}")
        if result:
            st.markdown("**Rewritten** " + _writing_chip(result["after"]), unsafe_allow_html=True)
            st.code(result["text"], language=None, wrap_lines=True)
            if result.get("remaining"):
                st.caption("AI note on what may still sound off: " + "; ".join(result["remaining"]))


def _drafted_at(drafts: dict) -> datetime | None:
    """When Claude wrote these drafts: the newest draft file, else the workspace's timestamp name."""
    stamps = []
    for key in ("resume_md", "letter_md"):
        path = drafts.get(key)
        try:
            if path:
                stamps.append(datetime.fromtimestamp(Path(path).stat().st_mtime, timezone.utc))
        except OSError:
            pass
    if stamps:
        return max(stamps)
    try:
        return datetime.strptime(Path(drafts["workspace"]).name[:16], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError, TypeError):
        return None


def _age_label(moment: datetime | None) -> tuple[str, str]:
    """("3 h ago", tone) for a draft's age: green < 1 day, blue < 3 days, yellow < 7 days, red after."""
    if moment is None:
        return "age unknown", "grey"
    seconds = max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))
    if seconds < 3600:
        text = f"{max(1, seconds // 60)} min ago"
    elif seconds < 86_400:
        text = f"{seconds // 3600} h ago"
    else:
        days = seconds // 86_400
        text = f"{days} day{'s' if days != 1 else ''} ago"
    tone = "green" if seconds < 86_400 else "blue" if seconds < 3 * 86_400 else "yellow" if seconds < 7 * 86_400 else "red"
    return text, tone


def drafts_review(ctx, jobs: list[dict]) -> None:
    st.markdown("### 3 · Review and approve drafts")
    states = doc_states(jobs)
    to_review = [job for job in jobs if states[int(job["id"])]["state"] == "drafted" or (states[int(job["id"])]["state"] == "ready" and "newer" in states[int(job["id"])]["label"])]
    if not to_review:
        st.caption("Drafts appear here as soon as Claude finishes a role.")
        return
    engine = available_engine()
    if not engine:
        st.warning("No PDF engine found. Install Google Chrome (or Chromium/Edge/Brave), or run `pip install fpdf2`. Approved drafts are still saved as print-ready HTML.")
    preferences = _effective_preferences()
    ranks = {int(job["id"]): rank_for(ctx, job, preferences) for job in to_review}
    drafted = {int(job["id"]): _drafted_at(states[int(job["id"])]["drafts"]) for job in to_review}
    marks = _role_marks.load_marks()
    starred = _role_marks.starred_ids(marks=marks)
    sort_labels = {"newest": "🕒 Newest drafts first", "oldest": "⏳ Waiting longest first", "score": "🎯 Score · high to low", "alpha": "🔤 Role A–Z", "company": "🏢 Company A–Z"}
    sort_col, info_col = st.columns([1.6, 1], vertical_alignment="center")
    order = sort_col.radio("Sort", list(sort_labels), format_func=sort_labels.get, horizontal=True, key="review_sort", label_visibility="collapsed")
    never = datetime.min.replace(tzinfo=timezone.utc)
    keys = {
        "newest": lambda job: -(drafted[int(job["id"])] or never).timestamp() if drafted[int(job["id"])] else float("inf"),
        "oldest": lambda job: (drafted[int(job["id"])] or never).timestamp(),
        "score": lambda job: -ranks[int(job["id"])]["score"],
        "alpha": lambda job: str(job.get("title") or "").casefold(),
        "company": lambda job: (str(job.get("company") or "").casefold(), str(job.get("title") or "").casefold()),
    }
    to_review = sorted(to_review, key=lambda job: (int(job["id"]) not in starred, keys[order](job)))
    waiting_week = sum(1 for moment in drafted.values() if moment and (datetime.now(timezone.utc) - moment).days >= 7)
    info_col.caption(f"{len(to_review)} role(s) waiting · ⭐ starred stay on top" + (f" · {waiting_week} waiting a week or more" if waiting_week else ""))
    for job in to_review:
        state = states[int(job["id"])]
        drafts = state["drafts"]
        job_id = int(job["id"])
        rank = ranks[job_id]
        age, age_tone = _age_label(drafted[job_id])
        with st.container(border=True):
            marker = star_marker(job, marks)
            if marker:
                st.markdown(marker, unsafe_allow_html=True)
            title_col, score_col, age_col = st.columns([0.52, 0.3, 0.18], vertical_alignment="center")
            title_col.markdown(f"**{ui.esc(job.get('title') or 'Untitled role')}** · {ui.esc(job.get('company') or '')} "
                               f"<small style='color:#627d98'>· job #{job_id}</small>", unsafe_allow_html=True)
            score_col.progress(min(1.0, max(0.0, rank["score"] / 100)), text=f"🎯 {rank['score']} · {rank['band']}")
            age_col.markdown(ui.pill(f"Drafted {age}", age_tone, "⏱"), unsafe_allow_html=True)
            review_box = st.expander("Open the drafts · CV, letter, review, preview", expanded=len(to_review) == 1)
        with review_box:
            if drafts.get("unanswered"):
                st.warning(f"Claude found {drafts['unanswered']} application question(s) without an approved answer. Add them in Answer library (Application desk → one role in detail) before applying.")
            tabs = st.tabs(["CV", "Motivation letter", "🔎 Review & writing", "Claims audit", "Preview"])
            texts = {}
            for tab, kind in zip(tabs[:2], ("resume_md", "letter_md")):
                with tab:
                    path = drafts.get(kind)
                    current = path.read_text(encoding="utf-8", errors="replace") if path else ""
                    texts[kind] = st.text_area(path.name if path else kind, current, height=420, key=f"review_{kind}_{job_id}_{drafts['workspace'].name}")
            with tabs[2]:
                review_and_writing_panel(job, drafts, texts, str((state.get("item") or {}).get("language") or ""))
            with tabs[3]:
                st.markdown(drafts["claims"].read_text(encoding="utf-8", errors="replace") if drafts.get("claims") else "No claims audit was written.")
            with tabs[4]:
                st.markdown(texts.get("resume_md", ""))
                st.divider()
                st.markdown(texts.get("letter_md", ""))
            actions = st.columns([1, 1.6, 1])
            if actions[0].button("💾 Save edits", key=f"review_save_{job_id}", width="stretch"):
                for kind in ("resume_md", "letter_md"):
                    if drafts.get(kind):
                        drafts[kind].write_text(texts[kind], encoding="utf-8")
                st.toast("Edits saved.")
            live_checks = {kind: _humanizer.scan(texts.get(kind, ""), kind="resume" if kind == "resume_md" else "letter") for kind in ("resume_md", "letter_md") if texts.get(kind)}
            if any(check["verdict"] == "rewrite" for check in live_checks.values()):
                actions[1].caption("⚠️ The writing check still finds AI-sounding passages; see 🔎 Review & writing.")
            checked = actions[1].checkbox("I checked every claim against my CV and the claims audit", key=f"review_checked_{job_id}")
            if actions[2].button("✅ Approve & create PDFs", type="primary", disabled=not checked, key=f"review_approve_{job_id}", width="stretch"):
                try:
                    approved_dir = drafts["workspace"] / "drafts" / "approved"
                    for kind, document in (("resume_md", "resume"), ("letter_md", "letter")):
                        if not drafts.get(kind):
                            continue
                        drafts[kind].write_text(texts[kind], encoding="utf-8")
                        pdf, _, used = render_markdown_pdf(texts[kind], approved_dir / f"{drafts[kind].stem}.pdf", kind=document, title=drafts[kind].stem)
                        save_prepared_pdf(_data(), job_id, document, pdf.read_bytes(), job=job, language=str((state.get("item") or {}).get("language") or ""))
                    connection = connect()
                    try:
                        if str(job.get("status")) in {"shortlisted", "preparing"}:
                            with connection:
                                from application_autopilot.db import update_status
                                update_status(connection, job_id, "ready_for_review")
                    finally:
                        connection.close()
                    item = state.get("item")
                    if item:
                        _drafts.update_item(item["id"], _data(), approved_at=datetime.now().isoformat(timespec="seconds"))
                    _queue_snapshot.clear()
                    st.success(f"PDFs created with {used} and saved as this role's reviewed documents. It now appears in Apply now.")
                    st.rerun()
                except (RenderError, OSError, ValueError) as exc:
                    st.error(str(exc))
            if st.button("🔁 Re-draft this role", key=f"review_redraft_{job_id}"):
                added, skipped = queue_drafts(ctx, [job])
                st.toast("Queued again." if added else (skipped[0] if skipped else "Already queued."))
                st.rerun()


# ================================================================ Apply now
def _select_all(ids: list[int], value: bool) -> None:
    for job_id in ids:
        st.session_state[f"apply_select_{job_id}"] = value


def _progress_pill(entry: dict | None) -> str:
    from application_autopilot.apply_session import STATE_LABELS

    if not entry:
        return ""
    label, tone = STATE_LABELS.get(entry.get("state", ""), (entry.get("state", ""), "grey"))
    return ui.pill(label, tone, "●")


def _start(ctx, job_ids: list[int]) -> None:
    from application_autopilot.apply_session import start_session

    if start_session(job_ids, _data(), project_root=_Path(ctx.project_root)):
        st.toast(f"Starting {len(job_ids)} application(s). A browser window opens; answer the questions here.")
    else:
        st.warning("An application session is already running. Finish or stop it first.")


@st.fragment(run_every=2)
def live_session_panel(ctx) -> None:
    from application_autopilot import apply_session as sessions

    data_dir = _data()
    session = sessions.read_session(data_dir)
    if not session:
        return
    alive = session.get("alive")
    status = session.get("status")
    if not alive and status not in {"finished", "stopped"}:
        status = "ended"
    with st.container(border=True):
        tone = {"waiting": "yellow", "running": "violet", "starting": "blue", "finished": "green", "stopped": "grey", "ended": "red"}.get(status, "grey")
        label = {"waiting": "Waiting for you", "running": "Working in the browser", "starting": "Starting", "finished": "Session finished",
                 "stopped": "Session stopped", "ended": "Session ended unexpectedly"}.get(status, status)
        head, stop = st.columns([0.86, 0.14], vertical_alignment="center")
        position = f" · {session.get('position')} of {session.get('total')}" if session.get("position") else ""
        head.markdown(f"### 🚀 Live application session {ui.pill(label, tone)}", unsafe_allow_html=True)
        if session.get("current_title"):
            head.caption(f"{session.get('current_title')}{position}")
        fill, check, next_col, submit_col, applied_col = st.columns(5, vertical_alignment="center")
        if alive and fill.button("✨ Autofill this page now", key="session_autofill", type="primary", width="stretch",
                                 help="Fills the form that is open in the browser right now: your details, approved answers and the CV/letter uploads. Use it whenever you reached the right page."):
            sessions.request_autofill(data_dir)
            st.toast("Filling the open page…")
        if alive and check.button("🤖 AI check & complete", key="session_ai_check", width="stretch",
                                  help="Next step after autofill: your selected AI provider checks prefilled answers (flags, never overwrites) and fills empty questions it can answer truthfully from your CV and approved answers. Salary, dates, authorisation and consent stay with you. Every new question goes to the Answer library."):
            sessions.request_autofill(data_dir, mode="ai_check")
            st.toast("AI is checking the open form…")
        if alive and next_col.button("⏭ Next page", key="session_next", width="stretch",
                                     help="Presses the one Next / Continue / Weiter button of the open form, then autofills the new page. "
                                          "It never presses Submit; when there are several different next buttons it asks you to click."):
            sessions.request_next_page(data_dir)
            st.toast("Going to the next page…")
        current_id = int(session.get("current_job") or 0)
        current_state = str((sessions.load_progress(data_dir).get(str(current_id)) or {}).get("state") or "") if current_id else ""
        if alive and current_id and current_state != "applied":
            _session_submit_popover(session, current_id, submit_col, data_dir)
        if current_id and current_state != "applied":
            current_job = _job_by_id(current_id)
            if current_job is not None:
                def _close_in_session(job_id: int, live: bool = bool(alive)) -> None:
                    if live:
                        sessions.request_mark_applied(job_id, data_dir)

                _mark_applied_form(ctx, current_job, "✓ Mark as applied", key_prefix="session_mark", container=applied_col,
                                   confirm="I submitted this application myself (in the browser, by e-mail or on the employer's site).",
                                   on_done=_close_in_session)
        if alive and stop.button("⏹ Stop", key="session_stop", width="stretch",
                                 help="Closes the browser without submitting. Roles not yet started stay in the queue."):
            sessions.request_stop(data_dir)
            st.toast("Stopping after the current step…")
        last_fill = session.get("autofill") or {}
        if alive and last_fill:
            label = {"ai_check": "AI check", "next": "Next page", "submit": "Submit"}.get(last_fill.get("mode"), "Autofill")
            (st.success if last_fill.get("ok") else st.warning)(label + " " + str(last_fill.get("at", ""))[11:16] + " · " + "  \n".join(last_fill.get("lines") or []))
        request = session.get("request") if alive else None
        if request:
            st.markdown(f"**{ui.esc(request.get('prompt', ''))}**")
            if request.get("context"):
                st.caption(request["context"])
            options = request.get("options") or []
            danger = any(option.get("tone") == "danger" for option in options)
            reviewed = True
            if danger:
                reviewed = st.checkbox("I reviewed the whole form in the browser (company, role, answers, attached PDFs) and want it submitted now.",
                                       key=f"session_reviewed_{request['id']}")
            remember = st.checkbox("Remember this choice for this website", key=f"session_remember_{request['id']}") if request.get("allow_remember") else False
            if options:
                columns = st.columns(min(4, len(options)))
                for index, option in enumerate(options):
                    is_danger = option.get("tone") == "danger"
                    if columns[index % len(columns)].button(
                        ("⚠️ " if is_danger else "") + option["label"], key=f"session_answer_{request['id']}_{index}",
                        type="primary" if option.get("tone") in {"primary", "danger"} else "secondary",
                        disabled=is_danger and not reviewed, width="stretch",
                    ):
                        sessions.answer(request["id"], option["key"], remember, data_dir)
                        st.rerun()
            with st.expander("Type a different answer"):
                typed = st.text_input("Answer", key=f"session_typed_{request['id']}", label_visibility="collapsed")
                if st.button("Send", key=f"session_send_{request['id']}"):
                    sessions.answer(request["id"], typed, remember, data_dir)
                    st.rerun()
        elif alive:
            st.caption("Hirondesk is working in the browser window…")
        results = session.get("results") or {}
        if results:
            st.markdown("".join(_progress_pill({"state": state}) + f"<small style='color:#627d98'>job {job_id}</small> " for job_id, state in results.items()), unsafe_allow_html=True)
        log_col, shot_col = st.columns([1.1, 1])
        with log_col:
            st.caption("Session log")
            st.code(sessions.log_tail(28, data_dir) or "(no output yet)", language=None)
        screen = sessions.session_dir(data_dir) / "screen.png"
        with shot_col:
            if screen.is_file() and alive:
                st.caption("Browser view (latest)")
                st.image(screen.read_bytes(), width="stretch")


def _session_submit_popover(session: dict, job_id: int, container, data_dir) -> None:
    """Form helper · Submit for the role open in the live session. Your tick + click is the approval for this one application."""
    from application_autopilot import apply_session as sessions

    ready = bool(session.get("submit_ready")) and session.get("status") == "waiting"
    with container.popover("📨 Submit", width="stretch",
                           help="Submit the form open in the browser, after you reviewed it."):
        st.caption(f"Presses the Submit button of the form open for **{session.get('current_title') or f'job {job_id}'}**. "
                   "Hirondesk first checks that no required field is empty and that the page has exactly one Submit button, "
                   "saves the answers you typed, then records the result (Applied when the employer confirms it).")
        if not ready:
            st.info("Available when Hirondesk is waiting for you on the form (not while it works or asks you something else).")
        reviewed = st.checkbox("I reviewed the whole form in the browser (company, role, answers, attached PDFs) and want it submitted now.",
                               key=f"session_submit_ok_{job_id}")
        if st.button(f"📨 Submit application · job {job_id}", type="primary", key=f"session_submit_go_{job_id}",
                     disabled=not (ready and reviewed), width="stretch"):
            sessions.request_submit(job_id, data_dir)
            st.session_state.pop(f"session_submit_ok_{job_id}", None)
            st.toast("Submitting…")


def _job_by_id(job_id: int) -> dict | None:
    connection = connect()
    try:
        row = connection.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
    finally:
        connection.close()
    return dict(row) if row else None


def _mark_applied_form(ctx, job: dict, label: str = "✓ Mark as applied", *, key_prefix: str = "mark", confirm: str = "", on_done=None,
                       container=None, button_type: str = "secondary") -> None:
    """Record an application (locally + Reactive Resume). ``confirm`` adds a required tick box; ``on_done(job_id)`` runs after success."""
    from application_autopilot.tracking import mark_applied

    job_id = int(job["id"])
    with (container or st).popover(label, width="stretch"):
        st.caption("Records the application locally and in Reactive Resume: moves it to Applied, attaches the tailored CV and motivation letter if the entry has no files yet, and adds a dated note.")
        applied_on = st.date_input("Applied on", value=date.today(), max_value=date.today(), key=f"{key_prefix}_date_{job_id}")
        reference = st.text_input("Confirmation (optional)", placeholder="e.g. confirmation e-mail, reference number", key=f"{key_prefix}_ref_{job_id}")
        notes = st.text_area("Notes (optional)", placeholder="Anything worth remembering about this application", key=f"{key_prefix}_notes_{job_id}", height=80)
        answers_sent = st.checkbox("I entered the answers saved in Reactive Resume for this role (if any)", key=f"{key_prefix}_answers_{job_id}")
        confirmed = st.checkbox(confirm, key=f"{key_prefix}_confirm_{job_id}") if confirm else True
        if st.button("Record as applied", type="primary", key=f"{key_prefix}_go_{job_id}", width="stretch", disabled=not confirmed):
            resolved = angle_for(job)
            try:
                with st.spinner("Updating local history and Reactive Resume…"):
                    result = mark_applied(job_id, reference=reference, notes=notes, applied_on=applied_on.isoformat(), data_dir=_data(),
                                          answers_sent=answers_sent, angle=resolved["profile"]["label"],
                                          language=str(detect_job_language(job).get("language") or ""))
            except Exception as exc:  # show every failure in the UI
                st.error(str(exc))
                return
            from application_autopilot.apply_session import set_progress

            set_progress(job_id, "applied", "Marked as applied by you. " + "; ".join(result["steps"]), _data())
            st.success("Done: " + "; ".join(result["steps"]))
            for warning in result["warnings"]:
                st.warning(warning)
            if on_done is not None:
                on_done(job_id)


def _chrome_bar(location: str) -> None:
    """Status of the Hirondesk Chrome window plus a button to open it for signing in."""
    from application_autopilot import autopilot_chrome as chrome

    data_dir = _data()
    if chrome.browser_mode(data_dir) != "chrome":
        st.caption("Applications open in the built-in test browser (change under Website handling).")
        return
    executable = chrome.chrome_executable()
    endpoint = chrome.running_endpoint(data_dir)
    with st.container(border=True):
        text, button = st.columns([0.72, 0.28], vertical_alignment="center")
        if not executable:
            text.warning("Google Chrome was not found on this computer. Install it, or choose the built-in test browser under Website handling.")
            return
        state = ui.pill("open", "green", "●") if endpoint else ui.pill("not open", "grey", "○")
        text.markdown(
            f"**Your Google Chrome · Hirondesk profile** {state}<br><small style='color:#627d98'>Applications open as new tabs in your installed Chrome, "
            "in its own Hirondesk profile. First time: open it and sign in only to the job sites you choose. "
            "Keep Chrome sync off and do not save unrelated account credentials in this profile. "
            "Chrome does not allow apps to control your everyday profile, so this separate profile is needed.</small>",
            unsafe_allow_html=True,
        )
        if button.button("🌐 Open Hirondesk Chrome to sign in" if not endpoint else "🌐 Show Hirondesk Chrome", key=f"chrome_open_{location}", width="stretch"):
            try:
                chrome.open_for_sign_in(data_dir)
                st.toast("Hirondesk Chrome is open. Sign in there; it remembers you.")
            except chrome.AutopilotChromeError as exc:
                st.error(str(exc))


def _quick(ctx, action: str, job_id: int, *extra: str) -> dict:
    """Run `apply autofill|learn JOB` against the open Hirondesk Chrome in a short subprocess."""
    import subprocess

    command = [_sys.executable, "-m", "application_autopilot", "--data-dir", str(_data()), "apply", action, str(int(job_id)), "--json", *extra]
    try:
        finished = subprocess.run(command, cwd=str(ctx.project_root), capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"error": "The browser did not answer within 2 minutes."}
    lines = [line for line in finished.stdout.splitlines() if line.strip().startswith("{")]
    if not lines:
        return {"error": (finished.stderr.strip().splitlines() or ["No result."])[-1][:300]}
    try:
        return json.loads(lines[-1])
    except ValueError:
        return {"error": "Unexpected result from the autofill helper."}


def _link_editor(ctx, job: dict, busy: bool) -> None:
    job_id = int(job["id"])
    current = _apply_queue.link_for(job_id, _data())
    with st.popover("🔗 Direct link" + (" ✓" if current else ""), width="stretch",
                    help="The company's own application page. Apply then opens it directly instead of the job-board posting."):
        st.caption("Paste the company's own application page (e.g. its careers site or ATS form). Apply opens this page directly and fills it.")
        value = st.text_input("Application page", value=current, placeholder="https://company.com/careers/apply/…", key=f"link_input_{job_id}")
        save, run = st.columns(2)
        if save.button("Save link", key=f"link_save_{job_id}", width="stretch"):
            try:
                saved = _apply_queue.save_link(job_id, value, _data())
                st.toast("Saved. Apply opens this page." if saved else "Removed. Apply opens the posting again.")
            except ValueError as exc:
                st.error(str(exc))
        if run.button("▶ Apply via this link", key=f"link_run_{job_id}", type="primary", disabled=busy or not value.strip(), width="stretch"):
            try:
                _apply_queue.save_link(job_id, value, _data())
            except ValueError as exc:
                st.error(str(exc))
                return
            _start(ctx, [job_id])
            st.rerun()


def _quick_fill_buttons(ctx, job: dict, busy: bool) -> None:
    from application_autopilot import apply_session as sessions

    job_id = int(job["id"])
    columns = st.columns(3) + st.columns(2)
    if columns[0].button("✨ Autofill open page", key=f"quick_fill_{job_id}", width="stretch",
                         help="You are already on the right form in the Hirondesk Chrome? This fills the tab in front with this role's CV, letter, your details and approved answers. It never submits."):
        if busy:
            sessions.request_autofill(_data())
            st.toast("Asked the running session to fill the open page.")
        else:
            with st.spinner("Filling the page open in the Hirondesk Chrome…"):
                st.session_state[f"quick_result_{job_id}"] = _quick(ctx, "autofill", job_id)
    if columns[1].button("🤖 AI check", key=f"quick_ai_{job_id}", width="stretch",
                         help="Step 2 after Autofill: your selected AI provider checks what is filled (flags problems, never overwrites) and fills empty questions it can answer truthfully. New questions go to the Answer library. It never submits."):
        if busy:
            sessions.request_autofill(_data(), mode="ai_check")
            st.toast("Asked the running session to run the AI check.")
        else:
            with st.spinner("AI is checking the open form…"):
                st.session_state[f"quick_result_{job_id}"] = _quick(ctx, "ai-check", job_id)
    with columns[2].popover("📚 Learn my answers", width="stretch",
                            help="After you typed answers on the open page yourself, save them so the next form fills itself."):
        approve = st.checkbox("Approve them for reuse right away (otherwise review in Answer library)", key=f"learn_approve_{job_id}")
        if st.button("Save answers from the open page", key=f"learn_go_{job_id}", disabled=busy, width="stretch"):
            with st.spinner("Reading the page…"):
                st.session_state[f"quick_result_{job_id}"] = _quick(ctx, "learn", job_id, *(["--approve"] if approve else []))
    if columns[3].button("⏭ Next page", key=f"quick_next_{job_id}", width="stretch",
                         help="Presses the one Next / Continue / Weiter button of the form in front, then autofills the new page. It never presses Submit."):
        if busy:
            sessions.request_next_page(_data())
            st.toast("Asked the running session to go to the next page.")
        else:
            with st.spinner("Going to the next page…"):
                st.session_state[f"quick_result_{job_id}"] = _quick(ctx, "next", job_id)
    with columns[4].popover("📨 Submit", width="stretch", help="Submit the form in front of the Hirondesk Chrome for this role, after you reviewed it."):
        st.caption("Presses the Submit button of the form in front for this role. Hirondesk first checks that no required field is empty and that the page "
                   "has exactly one Submit button, saves the answers you typed (for review), then records the result: Applied when the employer confirms it, "
                   "otherwise “did it go through?”.")
        reviewed = st.checkbox("I reviewed the whole form in the browser (company, role, answers, attached PDFs) and want it submitted now.",
                               key=f"quick_submit_ok_{job_id}")
        answers_sent = st.checkbox("I entered the answers saved in Reactive Resume for this role (if any)", key=f"quick_submit_answers_{job_id}")
        if st.button(f"📨 Submit application · job {job_id}", type="primary", key=f"quick_submit_go_{job_id}", disabled=not reviewed, width="stretch"):
            if busy:
                session = sessions.read_session(_data())
                if int(session.get("current_job") or 0) == job_id:
                    sessions.request_submit(job_id, _data())
                    st.toast("Asked the running session to submit.")
                else:
                    st.warning("A session is running for another role. Use Submit in the live session panel, or wait until it finishes.")
            else:
                with st.spinner("Checking the form and submitting…"):
                    st.session_state[f"quick_result_{job_id}"] = _quick(ctx, "submit", job_id, "--confirm", f"SUBMIT {job_id}",
                                                                         *(["--answers-sent"] if answers_sent else []))
                st.session_state.pop(f"quick_submit_ok_{job_id}", None)
    result = st.session_state.get(f"quick_result_{job_id}")
    if result:
        if result.get("error"):
            st.warning(result["error"])
        elif "saved" in result:
            ai_note = (f" AI answers: {result.get('ai_kept', 0)} kept, {result.get('ai_corrected', 0)} changed by you (learned)." if result.get("ai_kept") or result.get("ai_corrected") else "")
            st.success(f"Saved {len(result['saved'])} answer(s) from {result.get('site')}" + (" and approved them." if result.get("approved") else " for review in Answer library.")
                       + ai_note + "".join(f"\n- {item['question']} → {item['answer']}" for item in result["saved"]))
        elif result.get("mode") in {"ai_check", "next", "submit"}:
            label = {"ai_check": "AI check", "next": "Next page", "submit": "Submit"}[result["mode"]]
            good = result.get("verified", True) and result.get("moved", True)
            (st.success if good else st.warning)(f"{result.get('site')} · {label}  \n" + "  \n".join(result.get("lines") or []))
        else:
            st.success(f"{result.get('site')} · " + (" · ".join(result.get("lines") or []) or "Nothing new to fill."))


def _ai_check_settings() -> None:
    """After-autofill AI check: ask / always / never, plus what Hirondesk learned so far."""
    from application_autopilot import form_ai_check

    data_dir = _data()
    settings = form_ai_check.load_settings(data_dir)
    stats = form_ai_check.memory_stats(data_dir)
    learned = (f"{stats['keep_rate']}% of AI answers kept unchanged ({stats['kept']} kept · {stats['corrected']} corrected by you)"
               if stats["keep_rate"] is not None else "no AI answers reviewed yet")
    with st.expander(f"🤖 AI check after autofill · {ui.esc(settings['after_autofill'])} · learned: {learned}"):
        st.caption("After regular autofill, the selected AI provider reads the whole form: it flags prefilled answers that look wrong (it never overwrites them), "
                   "fills the empty questions it can answer truthfully from your master CV and approved answers, and puts every question into the Answer library. "
                   "Questions about salary, dates, notice, authorisation, relocation, demographics or consent are never sent. "
                   "It learns: answers you change before submitting are saved in your words and shown to the selected AI as corrections next time; "
                   "drafts you approve fill by exact match without AI. It works on English and German forms and answers in the posting language.")
        labels = {"ask": "Ask me each time (recommended)", "always": "Always run it after autofill", "never": "Never (only when I press 🤖)"}
        choice = st.radio("After autofill", list(labels), format_func=labels.get, index=list(labels).index(settings["after_autofill"]),
                          horizontal=True, key="ai_check_mode")
        if choice != settings["after_autofill"]:
            form_ai_check.save_settings(choice, data_dir)
            st.toast("Saved.")
        recent = [item for item in form_ai_check.load_memory(data_dir)["fills"] if item.get("outcome") == "corrected"][-8:]
        if recent:
            st.caption("Latest AI corrections")
            st.dataframe([{"Question": item["question"], "AI typed": item.get("ai_value", "")[:120], "You changed it to": item.get("final_value", "")[:160],
                           "Site": item.get("site", "")} for item in reversed(recent)], hide_index=True, width="stretch")


def _uncertain_section(ctx, jobs: list[dict]) -> None:
    from application_autopilot.tracking import reset_uncertain

    uncertain = [job for job in jobs if job.get("status") == "submission_unknown"]
    if not uncertain:
        return
    with st.container(border=True):
        st.markdown(f"**❔ Did these go through?** · {len(uncertain)} submission(s) without a clear confirmation")
        st.caption("Check the employer page or your e-mail. If it went through, record it; if not, put the role back in Apply now to try again.")
        for job in uncertain:
            job_id = int(job["id"])
            text, yes, no = st.columns([0.5, 0.25, 0.25], vertical_alignment="center")
            text.markdown(f"**{ui.esc(job.get('title') or '')}** · {ui.esc(job.get('company') or '')} <small style='color:#627d98'>job #{job_id}</small>", unsafe_allow_html=True)
            with yes:
                _mark_applied_form(ctx, job, label="✓ It went through")
            if no.button("✗ It did not go through", key=f"reset_uncertain_{job_id}", width="stretch",
                         help="Removes the unconfirmed attempt and puts the role back in Apply now."):
                try:
                    reset_uncertain(job_id, data_dir=_data())
                    st.toast(f"Job {job_id} is back in Apply now.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))


def apply_now_page(ctx, jobs: list[dict]) -> None:
    from application_autopilot import apply_session as sessions

    data_dir = _data()
    candidates = [job for job in jobs if job.get("status") not in OUTCOMES]
    states = doc_states(candidates)
    ready = _apply_queue.ordered_ready(candidates, states, data_dir, scores={int(job["id"]): score_of(ctx, job) for job in candidates})
    for job in ready:
        _drafts.ensure_named_documents(job, data_dir)
    marks = _role_marks.load_marks()
    ready = _role_marks.stars_first(ready, starred=_role_marks.starred_ids(marks=marks))
    states = doc_states(candidates)
    progress = sessions.load_progress(data_dir)
    session = sessions.read_session(data_dir)
    links = _apply_queue.load_links(data_dir)
    attention = [job for job in ready if progress.get(str(job["id"]), {}).get("state") in {"error", "skipped", "paused_questions", "uncertain"}]
    ui.hero(
        "Apply · apply now",
        "Your ready-to-submit applications, in your order",
        "Click Apply (or start several in order). A visible browser opens and every step appears here as buttons: APPLY, opening the form, cookies, sign-in, attaching PDFs and finally SUBMIT. Errors are recorded on the role and the session moves on to the next one.",
        stats=[(str(len(ready)), "ready"), (str(len(attention)), "need attention"), ("live" if session.get("alive") else "idle", "session")],
    )
    live_session_panel(ctx)
    _chrome_bar("apply_now")
    _ai_check_settings()
    _uncertain_section(ctx, jobs)
    if not ready:
        st.info("No role is ready yet. Draft and approve documents in Application desk; approved roles appear here automatically.")
        _go_button(ctx, "Open Application desk", "Application desk", key="apply_now_desk", primary=True)
        _website_handling_settings()
        return
    ids = [int(job["id"]) for job in ready]
    selected_ids = [job_id for job_id in ids if st.session_state.get(f"apply_select_{job_id}")]
    top = st.columns([2, 1.2, 1.5, 2.2], vertical_alignment="center")
    select_all_box([f"apply_select_{job_id}" for job_id in ids], "apply_select_all_box", container=top[0])
    if top[1].button("⤒ Selected to top", key="apply_selected_top", disabled=not selected_ids, width="stretch"):
        _apply_queue.move_to_top(selected_ids, data_dir)
        st.rerun()
    if top[2].button("↧ Re-sort by score", key="apply_sort_score", width="stretch"):
        _apply_queue.sort_by_score({int(job["id"]): score_of(ctx, job) for job in ready}, data_dir)
        st.rerun()
    ordered_selection = [job_id for job_id in ids if job_id in selected_ids]
    if top[3].button(f"🚀 Apply to {len(ordered_selection)} selected, in order", type="primary", key="apply_start_selected",
                     disabled=not ordered_selection or bool(session.get("alive")), width="stretch"):
        _start(ctx, ordered_selection)
        st.rerun()
    for index, job in enumerate(ready):
        job_id = int(job["id"])
        state = states[job_id]
        rank = rank_for(ctx, job)
        entry = progress.get(str(job_id))
        with st.container(border=True):
            check, order, body, actions = st.columns([0.04, 0.05, 0.6, 0.31], vertical_alignment="center")
            check.checkbox("Select", key=f"apply_select_{job_id}", label_visibility="collapsed")
            order.markdown(f'<div class="ap-order">{index + 1}</div>', unsafe_allow_html=True)
            with body:
                marker = star_marker(job, marks)
                if marker:
                    st.markdown(marker, unsafe_allow_html=True)
                st.markdown(f"**{ui.esc(job.get('title') or 'Untitled role')}** · {ui.esc(job.get('company') or '')} <small style='color:#627d98'>· job #{job_id} · {ui.esc(job.get('location') or '')}</small>", unsafe_allow_html=True)
                chips = [_progress_pill(entry), readiness_pill(state), angle_pill(angle_for(job)), ui.pill(f"{rank['score']} · {rank['band']}", rank["tone"], "🎯"), mark_pills(job, marks)]
                direct = links.get(job_id)
                if direct:
                    chips.append(ui.pill("direct link · " + (_urlsplit(direct).hostname or ""), "blue", "🔗"))
                if rank["deadline_days"] is not None and rank["deadline_days"] >= 0:
                    chips.append(ui.deadline_pill(rank["deadline_days"]))
                if state["drafts"].get("unanswered"):
                    chips.append(ui.pill(f"{state['drafts']['unanswered']} question(s) need answers", "red", "❓"))
                st.markdown("".join(chip for chip in chips if chip), unsafe_allow_html=True)
                documents = state["documents"]
                st.caption(f"📄 {documents['resume'].name if documents['resume'] else '—'} · 📄 {documents['letter'].name if documents['letter'] else '—'}")
                if entry and entry.get("state") in {"error", "uncertain", "skipped", "paused_questions"} and entry.get("message"):
                    (st.error if entry["state"] == "error" else st.warning)(f"{entry.get('updated_at', '')[:16].replace('T', ' ')} · {entry['message']}")
            with actions:
                row1 = st.columns(2)
                busy = bool(session.get("alive"))
                again = entry and entry.get("state") in {"error", "skipped", "cancelled", "stopped", "paused_questions", "uncertain"}
                if entry and entry.get("state") == "uncertain":
                    st.caption("Not sure it went through? If the employer sent no confirmation, apply again; if it did, use Mark as applied.")
                if row1[0].button(("↻ Apply again" if again else "▶ Apply") + f" · {job_id}", key=f"apply_one_{job_id}", type="primary",
                                  disabled=busy, width="stretch", help=f"Starts the guided application for job {job_id}; you confirm APPLY {job_id} here."):
                    _start(ctx, [job_id])
                    st.rerun()
                with row1[1]:
                    _mark_applied_form(ctx, job)
                role_marks_bar(ctx, job, "apply", marks)
                _link_editor(ctx, job, busy)
                _quick_fill_buttons(ctx, job, busy)
                if st.button("✍️ Rewrite CV + letter with the Humanizer", key=f"apply_rewrite_{job_id}", width="stretch",
                             help="Your selected AI provider rewrites the approved CV and letter so they read like you (facts stay). Approve the new version in Application desk; until then these PDFs stay in use."):
                    _queue_rewrite([job])
                row2 = st.columns(3)
                if row2[0].button("↑", key=f"apply_up_{job_id}", disabled=index == 0, width="stretch"):
                    _apply_queue.move(job_id, -1, data_dir)
                    st.rerun()
                if row2[1].button("↓", key=f"apply_down_{job_id}", disabled=index == len(ready) - 1, width="stretch"):
                    _apply_queue.move(job_id, 1, data_dir)
                    st.rerun()
                if row2[2].button("⤒", key=f"apply_top_{job_id}", disabled=index == 0, help="Move to top", width="stretch"):
                    _apply_queue.move_to_top([job_id], data_dir)
                    st.rerun()
    finished = [(job_id, entry) for job_id, entry in progress.items() if entry.get("state") in {"applied", "uncertain"} and int(job_id) not in ids]
    if finished:
        with st.expander(f"Finished in recent sessions · {len(finished)}"):
            jobs_by_id = {int(job["id"]): job for job in jobs}
            for job_id, entry in sorted(finished, key=lambda item: item[1].get("updated_at", ""), reverse=True)[:30]:
                job = jobs_by_id.get(int(job_id), {})
                st.markdown(_progress_pill(entry) + f" **{ui.esc(job.get('title') or f'job {job_id}')}** · {ui.esc(job.get('company') or '')} <small style='color:#627d98'>{ui.esc(entry.get('message', ''))}</small>", unsafe_allow_html=True)
    _website_handling_settings()
    with st.expander("Prefer Terminal? Run the same queue there"):
        selected = ordered_selection or ids
        command = _apply_queue.queue_command(selected, data_dir if str(data_dir) != str(_Path(ctx.project_root) / ".application-autopilot") else None)
        command_block(ctx, command, key="apply_queue_run", interactive=True, background=False, title=f"Apply queue · {len(selected)} role(s)")


def _website_handling_settings() -> None:
    from application_autopilot import site_playbooks as books
    from application_autopilot.application_profile import ApplicationProfileError, load_application_profile

    with st.expander("🌐 Website handling · cookies, sign-in, pop-ups and what Hirondesk learned"):
        playbooks = books.load_playbooks()
        defaults = playbooks["defaults"]
        try:
            profile_email = str(load_application_profile(_data()).get("email") or "")
        except ApplicationProfileError:
            profile_email = ""
        st.caption("Hirondesk handles these the same way on every site unless it learned a site-specific choice from you. "
                   "It never solves CAPTCHAs or 'I'm not a robot' checks, never types passwords or one-time codes, and never clicks submit or terms buttons from a rule: those stay with you in the browser window.")
        browser_labels = {"chrome": "My Google Chrome · Hirondesk profile (recommended)", "bundled": "Built-in test browser (Playwright)"}
        browser = st.selectbox("Browser for applications", list(browser_labels), index=list(browser_labels).index(defaults.get("browser", "chrome") if defaults.get("browser") in browser_labels else "chrome"),
                               format_func=browser_labels.get, key="sites_default_browser",
                               help="Your Chrome keeps your sign-ins and does not show the 'controlled by automated software' bar. The test browser uses a separate profile (sign in there separately), shows the automation bar, and is easier for sites and Google to block.")
        columns = st.columns(3)
        cookie_labels = {"reject": "Only necessary cookies (recommended)", "accept": "Accept all cookies", "ask": "Ask me each time"}
        login_labels = {"ask": "Ask me each time", "google": "Sign in with Google", "manual": "I sign in myself"}
        cookies = columns[0].selectbox("Cookie banners", list(cookie_labels), index=list(cookie_labels).index(defaults.get("cookies", "reject")), format_func=cookie_labels.get, key="sites_default_cookies")
        login = columns[1].selectbox("Sign-in / account walls", list(login_labels), index=list(login_labels).index(defaults.get("login", "ask")), format_func=login_labels.get, key="sites_default_login")
        google = columns[2].text_input("Google account for 'Sign in with Google'", value=defaults.get("google_email") or profile_email, key="sites_default_google")
        if st.button("Save defaults", key="sites_defaults_save"):
            books.set_defaults({"cookies": cookies, "login": login, "google_email": google.strip(), "browser": browser})
            st.toast("Saved.")
        sites = playbooks["sites"]
        if sites:
            st.markdown("**Learned websites** · change a choice or tick Forget")
            rows = [{
                "Website": host, "Cookies": rules.get("cookies", "default"), "Sign-in": rules.get("login", "default"),
                "Remembered pop-up answers": len(rules.get("dialogs", [])), "Events": int(rules.get("events") or 0),
                "Seen": ", ".join(rules.get("seen", [])), "Last seen": str(rules.get("last_seen", ""))[:16].replace("T", " "), "Forget": False,
            } for host, rules in sorted(sites.items(), key=lambda item: item[1].get("last_seen", ""), reverse=True)]
            edited = st.data_editor(rows, hide_index=True, width="stretch", key="sites_editor",
                                    disabled=["Website", "Remembered pop-up answers", "Events", "Seen", "Last seen"],
                                    column_config={"Cookies": st.column_config.SelectboxColumn("Cookies", options=["default", "reject", "accept", "ask"]),
                                                   "Sign-in": st.column_config.SelectboxColumn("Sign-in", options=["default", "google", "manual", "ask"]),
                                                   "Forget": st.column_config.CheckboxColumn("Forget")})
            if st.button("Save website choices", key="sites_save"):
                records = edited.to_dict("records") if hasattr(edited, "to_dict") else list(edited)
                current = books.load_playbooks()
                for record in records:
                    host = record["Website"]
                    if record.get("Forget"):
                        current["sites"].pop(host, None)
                        continue
                    site = current["sites"].setdefault(host, {})
                    for column, key in (("Cookies", "cookies"), ("Sign-in", "login")):
                        if record[column] == "default":
                            site.pop(key, None)
                        else:
                            site[key] = record[column]
                books.save_playbooks(current)
                st.toast("Website choices saved.")
                st.rerun()
        events = books.recent_events(40)
        if events:
            st.markdown("**What happened recently** (documented automatically)")
            st.dataframe([{"When": event.get("at", "")[:16].replace("T", " "), "Website": event.get("site"), "Event": event.get("kind"),
                           "Details": event.get("detail"), "Outcome": event.get("outcome")} for event in events], hide_index=True, width="stretch")


# ================================================================ Answer library: Claude-drafted answers
@st.fragment(run_every=4)
def ai_queue_panel(kind: str, project_root: str) -> None:
    """Live status of the background AI queue for one task; refreshes itself and reloads the page when a batch is saved."""
    from application_autopilot import ai_task_queue as _queue

    _queue.ensure_worker(project_root)
    summary = _queue.status()[kind]
    waiting, running, done, failed = summary["pending"], summary["running"], summary["done"], summary["failed"]
    seen_key = f"ai_queue_seen_{kind}"
    if done + failed != st.session_state.get(seen_key, done + failed):
        st.session_state[seen_key] = done + failed
        st.rerun(scope="app")  # new drafts were saved: show them in the tables
    st.session_state[seen_key] = done + failed
    if not (waiting or running or done or failed):
        return
    total = waiting + running + done + failed
    label = (f"Queue: {running} being written now, {waiting} waiting, {done} done" + (f", {failed} failed" if failed else "")
             if waiting or running else f"Queue finished: {done} done" + (f", {failed} failed" if failed else ""))
    st.progress((done + failed) / total if total else 0.0, text=label)
    for error in summary["errors"][:3]:
        st.caption(f"⚠️ {error}")
    left, right = st.columns(2)
    if not (waiting or running) and left.button("Clear the finished queue", key=f"ai_queue_clear_{kind}"):
        _queue.clear(kind)
        st.rerun(scope="app")
    if waiting and right.button(f"Cancel the {waiting} waiting", key=f"ai_queue_cancel_{kind}"):
        _queue.clear(kind, finished_only=False)
        st.rerun(scope="app")


def answer_drafting_section(ctx, entries: list[dict], jobs: list[dict]) -> None:
    from application_autopilot.ai_provider import provider_label, provider_status
    from application_autopilot import ai_task_queue as _queue
    from application_autopilot.answer_drafting import needs_personal_input

    with st.container(border=True):
        ai_name = provider_label()
        st.markdown(f"### ✍️ Draft answers with {ai_name}")
        st.caption(f"Pick as many open questions as you like; they wait in a queue and {ai_name} drafts them ten at a time in the background while you keep working. {ai_name} drafts first-person answers from your master CV and, if you choose a job, connects your experience to that company's mission. Every draft lands in the Review queue below unapproved: edit it until every sentence is true for you, then tick approval.")
        open_entries = [item for item in entries if not item.get("approved_for_reuse")]
        personal = [item for item in open_entries if needs_personal_input(item.get("question", ""), item.get("category", ""))]
        draftable = [item for item in open_entries if item not in personal]
        if personal:
            st.caption(f"{len(personal)} open question(s) about salary, dates, availability, authorisation, relocation, contact or personal details are not offered: only you can answer those.")
        if not draftable:
            st.success(f"No open questions that {ai_name} could draft from your CV.")
            return
        queued = _queue.queued_ids("answer_draft")
        rows = [{
            "Draft": False,
            "Question": item["question"],
            "Category": item.get("category", ""),
            "Language": item.get("language", ""),
            "Status": "In the queue" if item["id"] in queued else ("Draft to review" if item.get("answer") else "Unanswered"),
            "id": item["id"],
        } for item in draftable]
        draft_key = table_select_all("answer_draft_editor", rows, [("Draft", "Select all")])
        edited = st.data_editor(
            rows, hide_index=True, width="stretch", key=draft_key,
            disabled=["Question", "Category", "Language", "Status"],
            column_config={"Draft": st.column_config.CheckboxColumn("Draft", width="small"), "Question": st.column_config.TextColumn(width="large"), "id": None},
        )
        records = edited.to_dict("records") if hasattr(edited, "to_dict") else list(edited)
        chosen_ids = [record["id"] for record in records if record.get("Draft")]
        options = {0: "No specific job · reusable answers"} | {
            int(job["id"]): f"{job.get('title')} · {job.get('company')}"
            for job in jobs if job.get("status") in {"shortlisted", "preparing", "ready_for_review", "reviewing", "discovered", "rxresume_saved"}
        }
        job_id = st.selectbox("Tailor motivation answers to a job (optional)", list(options), format_func=options.get, key="answer_draft_job")
        job = next((item for item in jobs if int(item["id"]) == job_id), None) if job_id else None
        if job and integrity_for(job)["verdict"] == "suspicious":
            st.error(f"That posting was flagged as suspicious by the integrity check, so it is not sent to {ai_name}. Choose another job or no job.")
            job = None
        consent = st.checkbox(
            "Send the selected questions, a factual summary of my master CV (skills, experience, projects, education, confirmed languages; no contact details)"
            + (" and this job posting" if job else "") + f" to {ai_name}. The answers stay unapproved drafts until I verify them.",
            key="answer_draft_consent",
        )
        ready, reason = provider_status()
        if not ready:
            ai_unavailable(ctx, reason, "answer_draft")
        elif not chosen_ids or not consent:
            st.caption("Tick questions in the Draft column (or Select all) and the consent box above; the button then switches on.")
        if st.button(f"Queue {len(chosen_ids)} question(s) for {ai_name}", type="primary", key="answer_draft_run",
                     disabled=not (chosen_ids and consent and ready),
                     help=f"Add as many as you like, also while a batch is running. {ai_name} drafts them {_queue.BATCH} at a time in the background."):
            added = _queue.enqueue("answer_draft", chosen_ids, job_id=int(job["id"]) if job else 0)
            _queue.ensure_worker(ctx.project_root)
            table_select_all_reset("answer_draft_editor", ["Draft"])
            st.toast(f"{added} question(s) queued" + (f"; {len(chosen_ids) - added} were already in the queue" if added < len(chosen_ids) else "") + ".")
            st.rerun()
        ai_queue_panel("answer_draft", str(ctx.project_root))


# ================================================================ contact details editor
def contact_details_editor(data_dir) -> None:
    """Edit, add or clear the contact fields used for safe form prefill (local only)."""
    from application_autopilot.application_profile import (
        PROFILE_FIELDS, ApplicationProfileError, load_application_profile, load_custom_contact_fields, profile_path, save_application_profile,
    )

    try:
        profile = load_application_profile(data_dir)
    except ApplicationProfileError as exc:
        st.warning(f"{exc} Saving below writes a fresh profile.")
        profile = {}
    custom = load_custom_contact_fields(data_dir)
    if st.session_state.pop("_contact_saved", False):
        # Removing the toggle's state left the switch drawn as "on" while the page showed the
        # read-only table. A new widget key gives a fresh switch that starts off.
        st.session_state["contact_edit_version"] = st.session_state.get("contact_edit_version", 0) + 1
        st.success("Contact details saved privately.")
    st.caption("These details are stored locally by default. If you approve an employer form or submission, the selected fields are sent to that employer. Python fills only empty, clearly labelled contact fields; salary, work authorisation and legal answers belong in Answer library.")
    editing = st.toggle("✏️ Edit contact details", key=f"contact_edit_mode_{st.session_state.get('contact_edit_version', 0)}")
    if not editing:
        reveal = st.checkbox("Show the actual saved values on this screen", key="application_profile_reveal_values")
        st.dataframe([
            {"Field": label, "Saved value": (profile.get(key, "Not saved") if reveal else ("Saved · hidden" if profile.get(key) else "Not saved"))}
            for key, label in PROFILE_FIELDS
        ] + [
            {"Field": f"{item['label']} (extra · not auto-filled)", "Saved value": item["value"] if reveal else "Saved · hidden"} for item in custom
        ], hide_index=True, width="stretch")
        st.caption(f"Private profile file: {profile_path(data_dir)}")
        return
    with st.form("contact_details_form"):
        st.markdown("**Contact fields used for prefill** · leave a box empty to remove that value")
        values: dict[str, str] = {}
        columns = st.columns(2)
        for index, (key, label) in enumerate(PROFILE_FIELDS):
            placeholder = {"email": "name@example.com", "phone": "International phone number", "linkedin_url": "https://www.linkedin.com/in/example-profile",
                           "github_url": "https://github.com/…", "portfolio_url": "https://…", "website_url": "https://…"}.get(key, "")
            values[key] = columns[index % 2].text_input(label, value=profile.get(key, ""), placeholder=placeholder, key=f"contact_field_{key}")
        st.markdown("**Extra details** · kept for your own copy-paste (for example a second phone number, professional identifier, or preferred name). Hirondesk never fills these into forms automatically.")
        extra = st.data_editor(
            custom or [{"label": "", "value": ""}],
            num_rows="dynamic", hide_index=True, width="stretch", key="contact_custom_editor",
            column_config={"label": st.column_config.TextColumn("Label", width="medium"), "value": st.column_config.TextColumn("Value", width="large")},
        )
        split = st.checkbox("Fill empty first/last name from the full name", value=False, key="contact_split_name")
        submitted = st.form_submit_button("💾 Save contact details", type="primary", key="contact_save")
    if submitted:
        if split and values.get("full_name") and not (values.get("first_name") or values.get("last_name")):
            parts = values["full_name"].split()
            if len(parts) >= 2:
                values["first_name"], values["last_name"] = " ".join(parts[:-1]), parts[-1]
        records = extra.to_dict("records") if hasattr(extra, "to_dict") else list(extra)
        try:
            path = save_application_profile(values, data_dir, custom_fields=[{"label": row.get("label") or "", "value": row.get("value") or ""} for row in records])
        except ApplicationProfileError as exc:
            st.error(str(exc))
            return
        if not values.get("email") or not (values.get("full_name") or (values.get("first_name") and values.get("last_name"))):
            st.warning("Saved. Applications still need an email and a name (full name, or first and last name).")
            return
        st.session_state["_contact_saved"] = str(path)
        st.rerun()
