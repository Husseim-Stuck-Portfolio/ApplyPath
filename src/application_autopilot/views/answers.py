"""Answer library: your saved answers to application questions, their translations, and the community question bank."""

from __future__ import annotations

import csv
import hashlib
import html as html_lib
import json
import re
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import streamlit as st

from application_autopilot import web_pages
from application_autopilot.ai_provider import provider_label, provider_status
from application_autopilot.application_answers import (
    APPLICATION_ANSWER_CATEGORIES,
    CHOICE_TYPES,
    LEAVE_BLANK,
    answer_catalog_path,
    is_leave_blank,
    load_answer_catalog,
    normalize_answer_language,
    parse_question_phrasings,
    save_answer,
    save_answer_catalog,
    save_pending_question,
    save_translation_draft,
    seed_default_questions,
    synchronize_translation_companions,
)
from application_autopilot.candidate_profile_edits import apply_candidate_profile_edits, load_candidate_profile_edits
from application_autopilot.db import database_path
from application_autopilot.matching import load_candidate_evidence
from application_autopilot.translation import TranslationError, translate_application_answer
from application_autopilot.web_common import (
    PROJECT_ROOT,
    _candidate_profile_path,
    _navigate,
    _page_hero,
    _preferred_ai_provider,
)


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
    from application_autopilot.community_contributions import CommunityContributionError, question_contribution_json, shareable_wording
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
        to_share = [item for item in entries if shareable_wording(item)  # blank or too-short questions are never offered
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
