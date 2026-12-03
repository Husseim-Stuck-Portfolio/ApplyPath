"""Your interview question bank: questions asked in real interviews, your answers, and optional AI coaching.

* Questions are grouped by category, tagged with where they came from (a real
  interview, a pasted list, Autopilot's common questions) and deduplicated: near
  identical wordings are merged and kept as alternative phrasings.
* For each question you keep your own answer (with a short version history), the
  latest AI feedback and score, and how often you practised it.
* ``import_text`` reads lists like "1. Background …" headings followed by one
  question per line, so a list you collected can be pasted as is.

Stored privately in ``interview_questions.json``; nothing is synced.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

from application_autopilot.private_store import load_json, save_json

BANK_FILE = "interview_questions.json"
CATEGORIES = (
    "Background & motivation", "Technical skills & tools", "Project deep-dive", "System design & scenarios",
    "Stakeholders & communication", "Data quality", "Analytical techniques", "Behavioral", "AI & automation",
    "Logistics", "Curveball", "Closing", "Other",
)
HEADING_TO_CATEGORY = (
    (r"background|career|motivation", "Background & motivation"), (r"technical|skills|tools", "Technical skills & tools"),
    (r"project|deep.?dive", "Project deep-dive"), (r"system design|scenario", "System design & scenarios"),
    (r"stakeholder|communication|prioriti", "Stakeholders & communication"), (r"data quality", "Data quality"),
    (r"analytic", "Analytical techniques"), (r"behavio", "Behavioral"), (r"\bai\b|automation", "AI & automation"),
    (r"logistic", "Logistics"), (r"curveball|unconventional", "Curveball"), (r"empathy|closing|wrap", "Closing"),
)
STAGE_FOR_CATEGORY = {
    "Background & motivation": "Recruiter screen", "Logistics": "Recruiter screen", "Curveball": "Final / team", "Closing": "Final / team",
    "Behavioral": "Hiring manager", "Stakeholders & communication": "Hiring manager", "AI & automation": "Hiring manager",
    "Technical skills & tools": "Technical / case", "Project deep-dive": "Technical / case", "System design & scenarios": "Technical / case",
    "Data quality": "Technical / case", "Analytical techniques": "Technical / case",
}
DUPLICATE_THRESHOLD = 0.6
STOP = {"the", "a", "an", "you", "your", "do", "does", "did", "are", "is", "of", "to", "in", "for", "and", "or", "with", "have", "what", "how",
        "please", "any", "on", "at", "this", "that", "be", "me", "about", "tell", "it", "i", "we", "e", "g", "eg", "s", "would", "can"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tokens(text: object) -> set[str]:
    words = re.findall(r"[a-z0-9äöüß+#]+", str(text or "").casefold())
    return {word for word in words if word not in STOP and len(word) > 1}


def similarity(left: object, right: object) -> float:
    a, b = _tokens(left), _tokens(right)
    return len(a & b) / len(a | b) if a and b else 0.0


def category_for_heading(heading: str) -> str:
    for pattern, category in HEADING_TO_CATEGORY:
        if re.search(pattern, heading, re.I):
            return category
    return "Other"


def load_bank(directory=None) -> list[dict]:
    items = load_json(BANK_FILE, [], directory)
    clean = []
    for item in items:
        if not isinstance(item, dict) or not str(item.get("question") or "").strip():
            continue
        item.setdefault("id", uuid.uuid4().hex[:10])
        item["aliases"] = [str(value) for value in item.get("aliases", []) if str(value).strip()]
        item["versions"] = [value for value in item.get("versions", []) if isinstance(value, dict)][-5:]
        item["sources"] = [str(value) for value in item.get("sources", []) if str(value).strip()]
        clean.append(item)
    return clean


def save_bank(items: list[dict], directory=None):
    return save_json(BANK_FILE, items, directory)


def find_duplicate(question: str, items: list[dict], threshold: float = DUPLICATE_THRESHOLD) -> dict | None:
    best, best_score = None, 0.0
    for item in items:
        for phrase in [item["question"], *item.get("aliases", [])]:
            score = similarity(question, phrase)
            if score > best_score:
                best, best_score = item, score
    return best if best_score >= threshold else None


def add_question(question: str, *, category: str = "Other", source: str = "", company: str = "", asked_on: str = "",
                 answer: str = "", directory=None, items: list[dict] | None = None) -> tuple[dict, bool]:
    """Add one question, or merge it into a near-identical one. Returns (entry, created)."""
    question = " ".join(str(question or "").split())[:600]
    if not question:
        raise ValueError("The question is empty.")
    own = items is None
    items = load_bank(directory) if own else items
    duplicate = find_duplicate(question, items)
    if duplicate:
        if question.casefold() != duplicate["question"].casefold() and question not in duplicate["aliases"]:
            # keep the more detailed wording as the main question
            if len(question) > len(duplicate["question"]):
                duplicate["aliases"].append(duplicate["question"])
                duplicate["question"] = question
            else:
                duplicate["aliases"].append(question)
        for value, key in ((source, "sources"), (company, "companies")):
            if value and value not in duplicate.setdefault(key, []):
                duplicate[key].append(value)
        if answer and not duplicate.get("my_answer"):
            duplicate["my_answer"] = answer
        duplicate["updated_at"] = _now()
        if own:
            save_bank(items, directory)
        return duplicate, False
    entry = {
        "id": uuid.uuid4().hex[:10], "question": question, "aliases": [], "category": category if category in CATEGORIES else "Other",
        "sources": [source] if source else [], "companies": [company] if company else [], "asked_on": asked_on[:10],
        "my_answer": str(answer or "").strip()[:6000], "versions": [], "feedback": {}, "practiced": 0, "starred": False,
        "created_at": _now(), "updated_at": _now(),
    }
    items.append(entry)
    if own:
        save_bank(items, directory)
    return entry, True


def parse_question_list(text: str) -> list[tuple[str, str]]:
    """[(category, question)] from a pasted list: numbered headings set the category, other lines are questions."""
    category = "Other"
    rows: list[tuple[str, str]] = []
    for raw in str(text or "").splitlines():
        line = raw.strip().strip("•-*").strip()
        if not line:
            continue
        heading = re.match(r"^\d{1,2}[.)]\s+(.+)$", line)
        if heading and not line.rstrip().endswith("?") and len(line) < 90:
            category = category_for_heading(heading.group(1))
            continue
        if line.startswith("#"):
            category = category_for_heading(line.lstrip("# "))
            continue
        line = re.sub(r"^\[[^\]]{0,60}\]\s*", "", line)  # "[at the end of the interview] Before we wrap up…"
        if len(line) >= 12:
            rows.append((category, line))
    return rows


def import_text(text: str, *, source: str = "Asked in a past interview", directory=None) -> dict:
    """Import a pasted list. Returns {"added": n, "merged": n, "total": n}."""
    items = load_bank(directory)
    added = merged = 0
    for category, question in parse_question_list(text):
        _, created = add_question(question, category=category, source=source, items=items)
        added += created
        merged += not created
    save_bank(items, directory)
    return {"added": added, "merged": merged, "total": len(items)}


# Same question, different words: a common question is not added when your bank already asks it this way.
EQUIVALENTS = {
    "Why are you interested in this role and our company?": r"interested in this (company|role)|why (this|our) company",
    "Why are you looking for a new position?": r"why did you leave|looking for a new (job|role|position)",
    "When could you start?": r"start date|when can you start|earliest .*start",
    "How do you explain technical results to non-technical people?": r"non-technical (audience|people|stakeholder)",
    "What are your salary expectations?": r"salary expectation",
}


def merge_entries(keep_id: str, drop_id: str, directory=None) -> dict:
    """Merge two questions that mean the same: the second becomes an alternative wording of the first."""
    items = load_bank(directory)
    keep = next((item for item in items if item["id"] == keep_id), None)
    drop = next((item for item in items if item["id"] == drop_id), None)
    if keep is None or drop is None or keep is drop:
        raise ValueError("Pick two different questions.")
    for phrase in [drop["question"], *drop.get("aliases", [])]:
        if phrase != keep["question"] and phrase not in keep["aliases"]:
            keep["aliases"].append(phrase)
    for key in ("sources", "companies"):
        keep[key] = list(dict.fromkeys([*keep.get(key, []), *drop.get(key, [])]))
    if not keep.get("my_answer") and drop.get("my_answer"):
        keep["my_answer"] = drop["my_answer"]
    elif drop.get("my_answer") and drop["my_answer"] != keep.get("my_answer"):
        keep["versions"] = (keep.get("versions", []) + [{"text": drop["my_answer"], "at": drop.get("updated_at", ""), "merged_from": drop["question"]}])[-5:]
    keep["practiced"] = int(keep.get("practiced") or 0) + int(drop.get("practiced") or 0)
    keep["starred"] = bool(keep.get("starred") or drop.get("starred"))
    keep["updated_at"] = _now()
    save_bank([item for item in items if item["id"] != drop_id], directory)
    return keep


def likely_duplicates(items: list[dict], threshold: float = 0.35) -> list[tuple[float, dict, dict]]:
    """Pairs that may mean the same, for you to merge or keep apart."""
    pairs = []
    for index, left in enumerate(items):
        for right in items[index + 1:]:
            score = similarity(left["question"], right["question"])
            if score >= threshold:
                pairs.append((round(score, 2), left, right))
    return sorted(pairs, key=lambda item: -item[0])


def seed_common_questions(directory=None) -> int:
    """Add Autopilot's common interview questions once (deduplicated against what you have)."""
    from application_autopilot.interview_prep import GENERAL_QUESTIONS

    items = load_bank(directory)
    created = 0
    mapping = {"Recruiter screen": "Background & motivation", "Hiring manager": "Behavioral", "Technical / case": "System design & scenarios", "Final / team": "Closing"}
    for stage, questions in GENERAL_QUESTIONS.items():
        for question, _ in questions:
            pattern = EQUIVALENTS.get(question)
            twin = next((item for item in items if pattern and any(re.search(pattern, phrase, re.I) for phrase in [item["question"], *item["aliases"]])), None)
            if twin is not None:
                if question not in twin["aliases"] and question != twin["question"]:
                    twin["aliases"].append(question)
                continue
            category = "Logistics" if re.search(r"salary|start", question, re.I) else mapping.get(stage, "Other")
            _, new = add_question(question, category=category, source="Autopilot common questions", items=items)
            created += new
    save_bank(items, directory)
    return created


def update_entry(entry_id: str, directory=None, **changes) -> dict:
    items = load_bank(directory)
    entry = next((item for item in items if item["id"] == entry_id), None)
    if entry is None:
        raise ValueError("That question no longer exists.")
    if "my_answer" in changes:
        new = str(changes["my_answer"] or "").strip()[:6000]
        if entry.get("my_answer") and new != entry["my_answer"]:
            entry["versions"] = (entry.get("versions", []) + [{"text": entry["my_answer"], "at": entry.get("updated_at", "")}])[-5:]
        entry["my_answer"] = new
    for key in ("category", "starred", "feedback", "practiced", "question", "asked_on", "notes"):
        if key in changes:
            entry[key] = changes[key]
    entry["updated_at"] = _now()
    save_bank(items, directory)
    return entry


def delete_entry(entry_id: str, directory=None) -> None:
    save_bank([item for item in load_bank(directory) if item["id"] != entry_id], directory)


def bank_for_stage(items: list[dict], stage: str) -> list[dict]:
    return [item for item in items if STAGE_FOR_CATEGORY.get(item.get("category", ""), "Hiring manager") == stage]


def progress(items: list[dict]) -> dict:
    answered = [item for item in items if str(item.get("my_answer") or "").strip()]
    scored = [int(item["feedback"]["score"]) for item in items if isinstance(item.get("feedback"), dict) and item["feedback"].get("score")]
    return {"total": len(items), "answered": len(answered), "reviewed": len(scored),
            "average_score": round(sum(scored) / len(scored), 1) if scored else None,
            "from_interviews": sum(any("interview" in source.casefold() for source in item.get("sources", [])) for item in items)}
