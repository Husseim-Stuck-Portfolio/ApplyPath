"""Candidate profile: the master CV import and the English and German profile documents."""

from __future__ import annotations

import html as html_lib
import json
from pathlib import Path

import streamlit as st

from application_autopilot.application_profile import load_application_profile, save_application_profile
from application_autopilot.candidate_profile_edits import (
    apply_candidate_profile_edits,
    load_candidate_profile_edits,
    save_candidate_profile_edits,
)
from application_autopilot.candidate_skills import load_skill_overrides, save_skill_overrides
from application_autopilot.db import database_path
from application_autopilot.matching import load_candidate_evidence, match_job
from application_autopilot.profile_import import import_resume_json
from application_autopilot.web_common import PROJECT_ROOT, _page_hero
from application_autopilot.web_search import _search_keywords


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
