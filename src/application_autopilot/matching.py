from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from application_autopilot.sources import html_to_text
from application_autopilot.skill_intelligence import SKILL_ALIASES
from application_autopilot.candidate_skills import load_skill_overrides
from application_autopilot.candidate_profile_edits import apply_candidate_profile_edits, load_candidate_profile_edits
from application_autopilot.db import database_path
# Same language detection as the fit ranking, so the comparison table and the score agree.
# Regexes keep accented letters and German compounds ("Französischkenntnisse"), which the
# ASCII-only tokenizer below cannot match.
from application_autopilot.fit_ranking import LANGUAGE_PATTERNS, LEVEL_WORDS


REQUIRED_MARKERS = ("required", "must have", "must-have", "essential", "mandatory", "minimum requirement", "you need",
                    "erforderlich", "voraussetzung", "zwingend", "setzen voraus")
PREFERRED_MARKERS = ("preferred", "nice to have", "nice-to-have", "desirable", "bonus", "ideally", "advantage",
                     "von vorteil", "vorteilhaft", "wünschenswert", "idealerweise")


@lru_cache(maxsize=1024)
def _tokens(text: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """Tokenize once per distinct text; ranking many postings reuses the same haystack."""
    tokens = tuple(re.findall(r"[a-z0-9]+", text.casefold()))
    return tokens, frozenset(tokens)


def _phrase_present(phrase: str, text: str) -> bool:
    tokens, _ = _tokens(phrase)
    haystack, vocabulary = _tokens(text)
    if not tokens or not haystack or len(tokens) > len(haystack):
        return False
    if any(token not in vocabulary for token in tokens):
        return False
    width = len(tokens)
    return any(haystack[index:index + width] == tokens for index in range(len(haystack) - width + 1))


def _skill_context(text: str, aliases: tuple[str, ...]) -> tuple[bool, str]:
    lowered = text.casefold()
    for alias in aliases:
        if not _phrase_present(alias, lowered):
            continue
        position = lowered.find(alias.casefold())
        start_candidates = [lowered.rfind(mark, 0, position) for mark in (".", "\n", ";", "!", "?")]
        start = max(start_candidates) + 1
        end_candidates = [index for index in (lowered.find(".", position), lowered.find("\n", position), lowered.find(";", position), lowered.find("!", position), lowered.find("?", position)) if index >= 0]
        end = min(end_candidates) if end_candidates else min(len(text), position + 180)
        sentence = " ".join(text[start:end].split())
        sentence = sentence[:260]
        context = sentence.casefold()
        if any(marker in context for marker in REQUIRED_MARKERS):
            return True, "Required language in posting"
        if any(marker in context for marker in PREFERRED_MARKERS):
            return True, "Preferred language in posting"
        return True, "Mentioned in posting"
    return False, ""


_LEVEL_PATTERN = re.compile(
    r"\b(?:[abc][12]|" + "|".join(re.escape(word) for word in sorted(LEVEL_WORDS, key=len, reverse=True)) + r")\b"
)


def _level_near(segment: str, offset: int) -> str | None:
    """Level word or CEFR code closest before the language name in a segment, otherwise just after it."""
    levels = list(_LEVEL_PATTERN.finditer(segment))
    before = [item for item in levels if item.end() <= offset]
    after = [item for item in levels if item.start() >= offset]
    chosen = max(before, key=lambda item: (item.end(), len(item.group(0)))) if before else (after[0] if after else None)
    if chosen is None:
        return None
    return chosen.group(0).upper() if re.fullmatch(r"[abc][12]", chosen.group(0)) else chosen.group(0)


def _language_context(text: str, pattern: str) -> dict | None:
    # lower() rather than casefold(): casefold() turns "ß" into "ss", which shifts positions
    # between the lowered text and the original sentence.
    lowered = text.lower()
    for match in re.finditer(pattern, lowered):
        position = match.start()
        start = max(lowered.rfind(mark, 0, position) for mark in (".", "\n", ";", "!", "?")) + 1
        end_candidates = [index for index in (lowered.find(".", position), lowered.find("\n", position), lowered.find(";", position), lowered.find("!", position), lowered.find("?", position)) if index >= 0]
        end = min(end_candidates) if end_candidates else min(len(text), position + 180)
        # A sentence often lists several languages ("Sehr gute Deutsch- und gute Englischkenntnisse,
        # Französischkenntnisse vorteilhaft"). Work on this language's own clause (between commas or a
        # colon) so a marker or level meant for another language is not applied to this one.
        clause_start = max(lowered.rfind(mark, start, position) for mark in (",", ":")) + 1
        clause_start = max(clause_start, start)
        next_comma = lowered.find(",", match.end(), end)
        clause_end = next_comma if next_comma >= 0 else end
        # Requirement: the last marker up to the end of this clause. Markers in later clauses belong to
        # later languages; an earlier one still applies to a list ("You need German, English and French").
        scope = lowered[start:clause_end]
        markers = [(scope.rfind(marker), "Required language in posting") for marker in REQUIRED_MARKERS]
        markers += [(scope.rfind(marker), "Preferred language in posting") for marker in PREFERRED_MARKERS]
        found = max((item for item in markers if item[0] >= 0), default=None)
        requirement = found[1] if found else "Mentioned in posting"
        # Level: first in this language's part of the clause ("Englisch fließend und Deutsch
        # Grundkenntnisse" → split at "und"), then in the whole clause ("Deutsch und Englisch fließend").
        clause = lowered[clause_start:clause_end]
        offset = position - clause_start
        joins = list(re.finditer(r"\s(?:und|and|sowie|oder|or)\s|&", clause))
        part_start = max((item.end() for item in joins if item.end() <= offset), default=0)
        part_end = min((item.start() for item in joins if item.start() >= offset), default=len(clause))
        stated_level = (_level_near(clause[part_start:part_end], offset - part_start)
                        or _level_near(clause, offset) or "Not specified")
        return {"posting_language": requirement, "stated_level": stated_level}
    return None


def load_candidate_evidence(project_root: str | Path) -> dict:
    """Read only relevant terms from the selected local resume; never returns contact details."""
    root = Path(project_root).resolve()
    data_dir = database_path().parent.resolve()
    candidate_path = data_dir / "candidate_profile.json"
    if not candidate_path.is_file():
        return {"available": False, "reason": "Local candidate profile was not found."}
    try:
        profile = json.loads(candidate_path.read_text(encoding="utf-8"))
        resume_reference = Path(profile["sources"]["master_resume"]["path"]).expanduser()
        candidates = [resume_reference] if resume_reference.is_absolute() else [data_dir / resume_reference, root / resume_reference]
        resume_path = next(
            path.resolve() for path in candidates
            if path.is_file() and any(
                path.resolve() == base or base in path.resolve().parents
                for base in (root, data_dir)
            )
        )
        resume = json.loads(resume_path.read_text(encoding="utf-8"))
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return {"available": False, "reason": "The selected master resume could not be read safely."}

    german_path = data_dir / "candidate_profile_de.json"
    try:
        german_profile = json.loads(german_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        german_profile = {}
    edits = load_candidate_profile_edits(profile, german_profile, data_dir)
    profile, german_profile = apply_candidate_profile_edits(profile, german_profile, edits)

    sections = resume.get("sections") if isinstance(resume.get("sections"), dict) else {}
    skills: list[str] = []
    education: list[str] = []
    for section_key, section in sections.items():
        if not isinstance(section, dict):
            continue
        section_name = str(section.get("name") or section_key)
        items = section.get("items") if isinstance(section.get("items"), list) else []
        if "skill" in section_key.casefold() or "skill" in section_name.casefold():
            for item in items:
                if not isinstance(item, dict):
                    continue
                terms = item.get("keywords") if isinstance(item.get("keywords"), list) else []
                skills.extend(str(term).strip() for term in terms if str(term).strip())
        if "education" in section_key.casefold() or "education" in section_name.casefold():
            for item in items:
                if isinstance(item, dict) and item.get("area"):
                    education.append(str(item["area"]).strip())

    confirmed_experience = [
        str(item.get("title") or "").strip()
        for item in profile.get("experience", [])
        if isinstance(item, dict) and item.get("verification_state") == "user_confirmed" and item.get("title")
    ]
    confirmed_languages: list[str] = []
    languages = profile.get("languages") if isinstance(profile.get("languages"), dict) else {}
    for language, item in languages.items():
        if isinstance(item, dict) and item.get("verification_state") == "user_confirmed":
            level = str(item.get("level") or "").strip()
            confirmed_languages.append(f"{language} {level}".strip())

    profile_languages = [
        {
            "language_en": str(item.get("language_en") or "").strip(),
            "level_en": str(item.get("level_en") or "").strip(),
            "language_de": str(item.get("language_de") or "").strip(),
            "level_de": str(item.get("level_de") or "").strip(),
            "confirmed": bool(item.get("confirmed")),
        }
        for item in edits.get("languages", [])
        if isinstance(item, dict) and str(item.get("language_en") or "").strip()
    ]
    experience_phrasing = [dict(item) for item in edits.get("experience", []) if isinstance(item, dict)]
    if edits.get("profile_summary_en"):
        profile_summary_en = str(edits["profile_summary_en"]).strip()
    else:
        summary = resume.get("summary")
        profile_summary_en = summary if isinstance(summary, str) else " ".join(str(value) for value in summary.values() if value) if isinstance(summary, dict) else ""
    profile_summary_de = str(edits.get("profile_summary_de") or german_profile.get("profile_summary_de") or "").strip()

    def unique(items: list[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for value in items:
            key = value.casefold()
            if value and key not in seen:
                result.append(value)
                seen.add(key)
        return result

    skills = unique(skills)
    skill_overrides = load_skill_overrides()
    removed = {str(item).casefold() for item in skill_overrides.get("removed", [])}
    skills = [item for item in skills if item.casefold() not in removed]
    added_skills = skill_overrides.get("added", [])
    skills.extend(
        item["english"]
        for item in added_skills
        if item.get("english") and item["english"].casefold() not in {skill.casefold() for skill in skills}
    )
    skills = unique(skills)
    education = unique(education)
    confirmed_experience = unique(confirmed_experience)
    confirmed_languages = unique(confirmed_languages)
    searchable_terms = unique(skills + education + confirmed_experience + confirmed_languages)
    return {
        "available": bool(searchable_terms),
        "document_name": profile.get("sources", {}).get("master_resume", {}).get("document_name", "Selected master CV"),
        "skills": skills,
        "added_skills": added_skills,
        "removed_skill_phrases": sorted(removed),
        "education": education,
        "confirmed_experience": confirmed_experience,
        "confirmed_languages": confirmed_languages,
        "profile_languages": profile_languages,
        "profile_summary_en": profile_summary_en,
        "profile_summary_de": profile_summary_de,
        "experience_phrasing": experience_phrasing,
        "searchable_terms": searchable_terms,
        "skill_note": "Skills are matched as phrases listed in the selected CV or explicitly confirmed by you; proficiency levels are not inferred.",
        "education_note": "Education phrases are shown as CV text and may still need profile review.",
    }


def match_job(job: dict, evidence: dict, configured_keywords: list[str]) -> dict:
    if not evidence.get("available"):
        return {"available": False, "reason": evidence.get("reason", "Candidate evidence is unavailable.")}
    job_text = "\n".join(
        html_to_text(str(job.get(field) or ""))
        for field in ("title", "description_text", "location", "workplace_type", "employment_type")
    )
    candidate_text = "\n".join(evidence.get("searchable_terms", []))
    mentioned = [term for term in configured_keywords if _phrase_present(term, job_text)]
    overlap = [term for term in mentioned if _phrase_present(term, candidate_text)]
    skill_matches = [term for term in evidence.get("skills", []) if _phrase_present(term, job_text)]
    education_matches = [term for term in evidence.get("education", []) if _phrase_present(term, job_text)]
    experience_matches = [term for term in evidence.get("confirmed_experience", []) if _phrase_present(term, job_text)]
    language_matches = [term for term in evidence.get("confirmed_languages", []) if _phrase_present(term, job_text)]
    skill_requirements = []
    candidate_terms = evidence.get("skills", [])
    requirement_aliases = dict(SKILL_ALIASES)
    for candidate_term in candidate_terms:
        phrase = str(candidate_term).strip()
        if phrase:
            requirement_aliases.setdefault(phrase, (phrase,))
    for skill, aliases in requirement_aliases.items():
        posting_hit, requirement_level = _skill_context(job_text, aliases)
        if not posting_hit:
            continue
        candidate_matches = [term for term in candidate_terms if _phrase_present(term, " ".join(aliases)) or any(_phrase_present(alias, term) for alias in aliases)]
        skill_requirements.append({
            "skill": skill,
            "posting_language": requirement_level,
            "candidate_evidence": candidate_matches,
            "in_selected_cv": bool(candidate_matches),
        })
    language_requirements = []
    confirmed_languages = evidence.get("confirmed_languages", [])
    for language, pattern in LANGUAGE_PATTERNS.items():
        context = _language_context(job_text, pattern)
        if context is None:
            continue
        candidate_matches = [term for term in confirmed_languages if _phrase_present(language, term)]
        language_requirements.append({
            "language": language,
            **context,
            "candidate_evidence": candidate_matches,
            "confirmed_level_recorded": bool(candidate_matches),
        })
    return {
        "available": True,
        "matched_search_terms": overlap,
        "candidate_skills_mentioned": skill_matches,
        "education_entries_mentioned": education_matches,
        "confirmed_titles_mentioned": experience_matches,
        "confirmed_languages_mentioned": language_matches,
        "skill_requirements": skill_requirements,
        "language_requirements": language_requirements,
        "search_terms_in_posting": mentioned,
        "posting_terms_not_found_in_cv": [term for term in mentioned if term not in overlap],
        "description_available": bool(str(job.get("description_text") or "").strip()),
        "summary": "Exact phrase and curated skill-alias comparisons are review clues, not an eligibility decision or interview probability.",
    }
