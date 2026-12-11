"""Build question-only exports for the opt-in public question bank."""

from __future__ import annotations

import json
import re
import uuid


EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
LOCAL_PATH_RE = re.compile(r"(?:/(?:Users|home)/[^/\s]+/|[A-Za-z]:\\Users\\[^\\\s]+\\)", re.I)
URL_RE = re.compile(r"https?://\S+", re.I)
PHONE_RE = re.compile(r"(?<!\w)\+?\d[\d\s()./-]{7,}\d(?!\w)")
LINKEDIN_PROFILE_RE = re.compile(r"linkedin\.com/in/[A-Za-z0-9_-]+", re.I)
PUBLIC_CATEGORY_LABELS = {value.casefold(): value for value in (
    "Personal introduction", "Motivation and role fit", "Experience and achievements", "Skills and tools",
    "Languages", "Salary and compensation", "Availability and notice", "Work authorization",
    "Location and work model", "Personal details and screening", "Background & motivation",
    "Technical skills & tools", "Project deep-dive", "System design & scenarios",
    "Stakeholders & communication", "Data quality", "Analytical techniques", "Behavioral",
    "AI & automation", "Logistics", "Curveball", "Closing", "Other",
)}


MIN_QUESTION_LENGTH = 3


class CommunityContributionError(ValueError):
    pass


def shareable_wording(entry: dict) -> str:
    """The question wording as it would be shared, or "" when it is blank or too short to be a question."""
    text = " ".join(str(entry.get("question") or "").split())[:500]
    return text if len(text) >= MIN_QUESTION_LENGTH else ""


def build_question_contribution(entries: list[dict]) -> dict:
    """Export only selected question wording and public taxonomy fields.

    Answers, aliases, employer names, job IDs, dates, source links, and private
    notes are deliberately never copied to the contribution document. Blank or
    too-short questions are left out instead of stopping the whole export.
    """
    if not isinstance(entries, list) or not entries or len(entries) > 50:
        raise CommunityContributionError("Choose between 1 and 50 questions to prepare a contribution.")
    questions = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        text = shareable_wording(entry)
        if not text:
            continue  # blank or too short: left out
        language = " ".join(str(entry.get("language") or "English").split())[:16] or "English"
        raw_category = " ".join(str(entry.get("category") or "Other").split())[:80] or "Other"
        # A custom category in a private answer library can itself reveal a company,
        # project, or other personal detail. Public exports use only shared taxonomy.
        category = PUBLIC_CATEGORY_LABELS.get(raw_category.casefold(), "Other")
        included_text = "\n".join((text, language, category))
        if EMAIL_RE.search(included_text) or LOCAL_PATH_RE.search(included_text) or URL_RE.search(included_text) or PHONE_RE.search(included_text) or LINKEDIN_PROFILE_RE.search(included_text):
            raise CommunityContributionError("A selected question contains a possible personal detail, local path, email, phone number, or profile URL. Remove or generalize it before sharing.")
        normalized = text.casefold()
        if normalized in seen:
            continue
        seen.add(normalized)
        questions.append({
            "id": "question-" + uuid.uuid4().hex[:12],
            "text": text,
            "language": language,
            "category": category,
            "source": "user",
            "aliases": [],
        })
    if not questions:
        raise CommunityContributionError("The selected questions are blank or too short to share. Choose others.")
    return {"schema_version": 1, "questions": questions}


def question_contribution_json(entries: list[dict]) -> str:
    return json.dumps(build_question_contribution(entries), ensure_ascii=False, indent=2) + "\n"
