from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from application_autopilot.sources import html_to_text


SKILL_GROUPS: dict[str, dict[str, tuple[str, ...]]] = {
    "Communication & collaboration": {
        "Written communication": ("Written communication", "Technical writing", "Business writing"),
        "Presentation": ("Presentation", "Presentations", "Public speaking"),
        "Stakeholder management": ("Stakeholder management", "Stakeholder engagement"),
        "Facilitation": ("Facilitation", "Workshop facilitation"),
        "Customer service": ("Customer service", "Customer support", "Client service"),
    },
    "Project delivery": {
        "Project management": ("Project management", "Project delivery"),
        "Agile": ("Agile", "Agile methodology"),
        "Scrum": ("Scrum", "Scrum framework"),
        "Process improvement": ("Process improvement", "Continuous improvement"),
        "Budget management": ("Budget management", "Budgeting"),
        "Risk management": ("Risk management", "Risk assessment"),
    },
    "Workplace tools": {
        "Microsoft Excel": ("Microsoft Excel", "Excel"),
        "Microsoft PowerPoint": ("Microsoft PowerPoint", "PowerPoint"),
        "Microsoft Word": ("Microsoft Word", "Word"),
        "Google Workspace": ("Google Workspace", "Google Docs", "Google Sheets"),
        "Jira": ("Jira", "Atlassian Jira"),
        "Salesforce": ("Salesforce", "Salesforce CRM"),
    },
    "Research & analysis": {
        "Data analysis": ("Data analysis", "Data analytics"),
        "User research": ("User research", "UX research"),
        "Qualitative research": ("Qualitative research", "Qualitative analysis"),
        "Quantitative research": ("Quantitative research", "Quantitative analysis"),
        "Reporting": ("Reporting", "Management reporting"),
    },
}

SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    skill: aliases
    for group in SKILL_GROUPS.values()
    for skill, aliases in group.items()
}

_REQUIRED = re.compile(r"\b(required|must have|must-have|essential|mandatory|minimum requirement|you need|proficient in|proficiency in)\b", re.I)
_PREFERRED = re.compile(r"\b(preferred|nice to have|nice-to-have|desirable|bonus|ideally|an advantage)\b", re.I)
_SENTENCE_BREAK = re.compile(r"[.!?;\n]")


@lru_cache(maxsize=512)
def _alias_pattern(aliases: tuple[str, ...]) -> re.Pattern[str] | None:
    unique = list(dict.fromkeys(str(alias).strip() for alias in aliases if str(alias).strip()))
    unique.sort(key=len, reverse=True)
    if not unique:
        return None
    alternatives = [r"\s+".join(re.escape(part) for part in alias.split()) for alias in unique]
    expression = r"(?<!\w)(?P<alias>(?:" + "|".join(alternatives) + r"))(?!\w)"
    return re.compile(expression, flags=re.I | re.UNICODE)


def _phrase_spans(text: str, aliases: Iterable[str]) -> list[tuple[int, int, str]]:
    pattern = _alias_pattern(tuple(aliases))
    if not pattern:
        return []
    # Longest aliases are tried first, so “Tableau Desktop” is counted once
    # instead of also being counted as the shorter “Tableau” alias.
    return [(match.start(), match.end(), match.group("alias")) for match in pattern.finditer(text)]


def _candidate_skill_evidence(aliases: tuple[str, ...], candidate_skills: list[str]) -> list[str]:
    return [term for term in candidate_skills if _phrase_spans(term, aliases)]


def _mention_context(text: str, start: int, end: int) -> tuple[str, str]:
    breaks_before = list(_SENTENCE_BREAK.finditer(text, 0, start))
    left = breaks_before[-1].end() if breaks_before else max(0, start - 130)
    next_break = _SENTENCE_BREAK.search(text, end)
    right = next_break.start() if next_break else min(len(text), end + 130)
    snippet = " ".join(text[left:right].split())[:260]
    context = text[left:right]
    if _REQUIRED.search(context):
        priority = "Explicit required wording"
    elif _PREFERRED.search(context):
        priority = "Explicit preferred wording"
    else:
        priority = "Mentioned"
    return snippet, priority


def _definitions(candidate_skills: list[str], custom_skills: list[dict] | None) -> dict[str, dict]:
    definitions = {
        skill: {"category": category, "aliases": aliases}
        for category, group in SKILL_GROUPS.items()
        for skill, aliases in group.items()
    }

    for raw in custom_skills or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        aliases = raw.get("aliases") if isinstance(raw.get("aliases"), list) else []
        normalized_aliases = tuple(dict.fromkeys([name] + [str(item).strip() for item in aliases if str(item).strip()]))
        if name and normalized_aliases:
            definitions[name] = {"category": str(raw.get("category") or "Custom watchlist"), "aliases": normalized_aliases}

    for term in candidate_skills:
        phrase = str(term).strip()
        if not phrase or any(_phrase_spans(phrase, value["aliases"]) for value in definitions.values()):
            continue
        if phrase.casefold() not in {name.casefold() for name in definitions}:
            definitions[phrase] = {"category": "Selected CV phrase", "aliases": (phrase,)}
    return definitions


def analyze_skill_demand(
    jobs: list[dict],
    candidate_skills: list[str] | None = None,
    custom_skills: list[dict] | None = None,
) -> dict:
    """Count literal alias mentions across saved postings without making fit decisions."""
    candidate_skills = candidate_skills or []
    definitions = _definitions(candidate_skills, custom_skills)
    results: list[dict] = []
    jobs_with_descriptions = sum(bool(str(job.get("description_text") or "").strip()) for job in jobs)

    for skill, definition in definitions.items():
        posting_details: list[dict] = []
        total_mentions = required_mentions = preferred_mentions = 0
        for job in jobs:
            title = str(job.get("title") or "")
            description = html_to_text(str(job.get("description_text") or ""))
            title_hits = _phrase_spans(title, definition["aliases"])
            description_hits = _phrase_spans(description, definition["aliases"])
            if not title_hits and not description_hits:
                continue
            contexts = [_mention_context(description, start, end) for start, end, _ in description_hits]
            required_count = sum(priority == "Explicit required wording" for _, priority in contexts)
            preferred_count = sum(priority == "Explicit preferred wording" for _, priority in contexts)
            mention_count = len(title_hits) + len(description_hits)
            total_mentions += mention_count
            required_mentions += required_count
            preferred_mentions += preferred_count
            posting_details.append({
                "job_id": job.get("id"),
                "title": title or "Untitled role",
                "company": job.get("company") or "Company not listed",
                "location": job.get("location") or "Location not listed",
                "status": job.get("status") or "discovered",
                "url": job.get("url") or "",
                "title_mentions": len(title_hits),
                "description_mentions": len(description_hits),
                "mentions": mention_count,
                "required_mentions": required_count,
                "preferred_mentions": preferred_count,
                "snippets": list(dict.fromkeys(snippet for snippet, _ in contexts if snippet))[:3],
            })

        cv_terms = _candidate_skill_evidence(definition["aliases"], candidate_skills)
        results.append({
            "skill": skill,
            "category": definition["category"],
            "postings": len(posting_details),
            "mentions": total_mentions,
            "required_mentions": required_mentions,
            "preferred_mentions": preferred_mentions,
            "cv_evidence": cv_terms,
            "has_cv_evidence": bool(cv_terms),
            "posting_details": sorted(posting_details, key=lambda item: (item["mentions"], item["title"].casefold()), reverse=True),
        })

    results.sort(key=lambda item: (item["postings"], item["mentions"], item["skill"].casefold()), reverse=True)
    return {
        "skills": results,
        "job_count": len(jobs),
        "jobs_with_descriptions": jobs_with_descriptions,
        "jobs_title_only": max(0, len(jobs) - jobs_with_descriptions),
        "definitions_count": len(definitions),
    }
