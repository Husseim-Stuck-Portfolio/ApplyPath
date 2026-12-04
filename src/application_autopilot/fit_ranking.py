"""Transparent, rule-based review-priority ranking.

Inspired by the /rank workflow of ai-job-search, but deterministic: every
point in the score comes from a visible rule, so the user can see why a role
ranks where it does. The score is a *review priority*, not a prediction of
interview success, and it is provisional until calibrated against outcomes.

Weights follow ``project_profile.json -> matching_model.weights_percent``.
Deal-breakers and the language gate can veto a role regardless of score.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from application_autopilot.private_store import load_json, save_json
from application_autopilot.search_preferences import default_excluded_job_types, excluded_title_hits
from application_autopilot.sources import html_to_text

PREFERENCES_FILE = "ranking_preferences.json"
DEFAULT_WEIGHTS = {
    "technical_skill_match": 30,
    "relevant_experience": 25,
    "responsibilities_match": 15,
    "seniority_match": 10,
    "location_and_work_arrangement": 10,
    "language_and_eligibility": 5,
    "publication_freshness": 5,
}
DIMENSION_LABELS = {
    "technical_skill_match": "Skills with CV evidence",
    "relevant_experience": "Role / title relevance",
    "responsibilities_match": "Search phrases shared with CV",
    "seniority_match": "Seniority fit",
    "location_and_work_arrangement": "Location & work mode",
    "language_and_eligibility": "Language gate",
    "publication_freshness": "Posting freshness",
}
DEFAULT_PREFERENCES = {
    "weights": DEFAULT_WEIGHTS,
    "deal_breakers": [],
    "avoid_seniority_terms": [
        "senior", "sr.", "lead", "head of", "principal", "staff", "director", "manager",
        "teamleiter", "teamlead", "leitung", "leiter", "vp",
    ],
    "target_seniority": "Any",
    "excluded_job_types": list(default_excluded_job_types()),
    "target_titles": [],
    "follow_up_days": 10,
    "max_follow_ups": 2,
    "stale_after_days": 60,
}
BANDS = (
    (90, "Priority", "green"),
    (80, "Prepare", "teal"),
    (70, "Review", "blue"),
    (0, "Low priority", "grey"),
)
CEFR = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}
LEVEL_WORDS = {
    "native": 6, "muttersprache": 6, "muttersprachlich": 6, "mother tongue": 6,
    "fluent": 5, "fließend": 5, "fliessend": 5, "verhandlungssicher": 5, "business fluent": 5,
    "excellent": 5, "sehr gut": 5, "sehr gute": 5, "proficient": 5,
    "good": 4, "gute": 4, "solid": 4, "working knowledge": 3, "basic": 2, "grundkenntnisse": 2,
}
LANGUAGE_PATTERNS = {
    "German": r"\b(?:german|deutsch(?:kenntnisse|e|en)?|deutschsprachig)\b",
    "English": r"\b(?:english|englisch(?:kenntnisse|e|en)?)\b",
    "French": r"\b(?:french|französisch(?:kenntnisse)?|francais|français)\b",
    "Spanish": r"\b(?:spanish|spanisch(?:kenntnisse)?|español)\b",
    "Dutch": r"\b(?:dutch|niederländisch(?:kenntnisse)?)\b",
    "Italian": r"\b(?:italian|italienisch(?:kenntnisse)?)\b",
    "Polish": r"\b(?:polish|polnisch(?:kenntnisse)?)\b",
    "Czech": r"\b(?:czech|tschechisch(?:kenntnisse)?)\b",
}
REQUIRED_MARKERS = ("required", "must", "essential", "mandatory", "need", "erforderlich", "voraussetzung", "zwingend", "setzen voraus", "bringst", "verfügst", "you have", "you bring")
PREFERRED_MARKERS = ("preferred", "nice to have", "plus", "bonus", "advantage", "wünschenswert", "von vorteil", "vorteilhaft", "ideally", "idealerweise")
DEADLINE_MARKERS = r"(?:application deadline|deadline|apply by|apply before|closing date|closes on|bewerbungsschluss|bewerbungsfrist|bis zum|bis spätestens|spätestens bis)"
MONTHS = {
    "january": 1, "jan": 1, "januar": 1, "february": 2, "feb": 2, "februar": 2, "march": 3, "mar": 3, "märz": 3, "maerz": 3,
    "april": 4, "apr": 4, "may": 5, "mai": 5, "june": 6, "jun": 6, "juni": 6, "july": 7, "jul": 7, "juli": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10, "oktober": 10, "okt": 10,
    "november": 11, "nov": 11, "december": 12, "dec": 12, "dezember": 12, "dez": 12,
}


def load_ranking_preferences(directory=None) -> dict:
    stored = load_json(PREFERENCES_FILE, {}, directory)
    merged = {**DEFAULT_PREFERENCES, **{key: value for key, value in stored.items() if key in DEFAULT_PREFERENCES}}
    weights = dict(DEFAULT_WEIGHTS)
    if isinstance(stored.get("weights"), dict):
        for key in DEFAULT_WEIGHTS:
            try:
                weights[key] = max(0, int(stored["weights"].get(key, weights[key])))
            except (TypeError, ValueError):
                pass
    merged["weights"] = weights
    for key in ("deal_breakers", "avoid_seniority_terms", "target_titles", "excluded_job_types"):
        merged[key] = [str(item).strip() for item in merged.get(key, []) if str(item).strip()]
    if merged.get("target_seniority") not in {"Any", "Early career", "Mid-level", "Senior+"}:
        merged["target_seniority"] = "Any"
    for key in ("follow_up_days", "max_follow_ups", "stale_after_days"):
        try:
            merged[key] = max(1, int(merged[key]))
        except (TypeError, ValueError):
            merged[key] = DEFAULT_PREFERENCES[key]
    return merged


def save_ranking_preferences(preferences: dict, directory=None):
    clean = load_ranking_preferences(directory)
    for key in DEFAULT_PREFERENCES:
        if key in preferences:
            clean[key] = preferences[key]
    return save_json(PREFERENCES_FILE, clean, directory)


def _phrase_in(phrase: str, text: str) -> bool:
    phrase = phrase.strip().casefold()
    if not phrase:
        return False
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text) is not None


def _sentence_around(text: str, start: int, end: int) -> str:
    left = max(text.rfind(mark, 0, start) for mark in (".", "\n", ";", "•", "!", "?")) + 1
    right_candidates = [index for index in (text.find(mark, end) for mark in (".", "\n", ";", "•", "!", "?")) if index >= 0]
    right = min(right_candidates) if right_candidates else min(len(text), end + 160)
    return " ".join(text[left:right].split())[:280]


def _level_in(sentence: str) -> int | None:
    match = re.search(r"\b([abc][12])\b", sentence, re.IGNORECASE)
    if match:
        return CEFR[match.group(1).upper()]
    for word, value in sorted(LEVEL_WORDS.items(), key=lambda item: -len(item[0])):
        if word in sentence:
            return value
    return None


def candidate_language_levels(evidence: dict) -> dict[str, dict]:
    """Return {language: {"level": int|None, "confirmed": bool, "label": str}} from local evidence."""
    result: dict[str, dict] = {}
    for item in evidence.get("confirmed_languages", []) or []:
        parts = str(item).split()
        if not parts:
            continue
        name = parts[0].title()
        level = CEFR.get(parts[-1].upper()) if len(parts) > 1 else None
        result[name] = {"level": level, "confirmed": True, "label": str(item)}
    for item in evidence.get("profile_languages", []) or []:
        name = str(item.get("language_en") or "").strip().title()
        if not name or (name in result and result[name]["confirmed"]):
            continue
        raw_level = str(item.get("level_en") or "").strip()
        level = CEFR.get(raw_level.upper()[:2]) if raw_level else None
        if level is None and raw_level:
            level = _level_in(raw_level.casefold())
        result[name] = {"level": level, "confirmed": bool(item.get("confirmed")), "label": f"{name} {raw_level}".strip()}
    return result


def language_gate(job_text: str, candidate_levels: dict[str, dict], posting_language: str = "") -> dict:
    lowered = job_text.casefold()
    requirements: list[dict] = []
    vetoes: list[str] = []
    flags: list[str] = []
    for language, pattern in LANGUAGE_PATTERNS.items():
        match = re.search(pattern, lowered)
        if not match:
            continue
        sentence = _sentence_around(lowered, match.start(), match.end())
        required = any(marker in sentence for marker in REQUIRED_MARKERS) and not any(marker in sentence for marker in PREFERRED_MARKERS)
        level = _level_in(sentence)
        requirements.append({"language": language, "required": required, "level": level, "context": sentence})
        candidate = candidate_levels.get(language)
        if candidate is None:
            if required:
                vetoes.append(f"Requires {language}, which is not in your profile")
            else:
                flags.append(f"Mentions {language} (not in your profile)")
            continue
        if not candidate["confirmed"]:
            flags.append(f"{language} is required/mentioned but your level is not confirmed yet")
        elif level and candidate["level"] and candidate["level"] < level:
            flags.append(f"Asks for {language} above your confirmed level ({candidate['label']})")
    if posting_language == "German" and "German" not in {item["language"] for item in requirements}:
        candidate = candidate_levels.get("German")
        if candidate is None:
            flags.append("Posting is written in German; German is not in your profile")
        elif not candidate["confirmed"]:
            flags.append("Posting is written in German; confirm your German level in Candidate profile")
    return {"requirements": requirements, "vetoes": vetoes, "flags": flags}


def _parse_day(day: str, month: str, year: str | None, today: date) -> date | None:
    try:
        month_number = int(month) if month.isdigit() else MONTHS.get(month.casefold().rstrip("."))
        if not month_number:
            return None
        year_number = int(year) if year else today.year
        if year_number < 100:
            year_number += 2000
        value = date(year_number, month_number, int(day))
        if not year and value < today - timedelta(days=60):
            value = date(year_number + 1, month_number, int(day))
        return value
    except (TypeError, ValueError):
        return None


def find_deadline(text: str, today: date | None = None) -> date | None:
    today = today or date.today()
    lowered = text.casefold()
    for marker in re.finditer(DEADLINE_MARKERS, lowered):
        window = lowered[marker.end(): marker.end() + 60]
        iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", window)
        if iso:
            try:
                return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
            except ValueError:
                pass
        numeric = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{2,4})?", window)
        if numeric:
            parsed = _parse_day(numeric.group(1), numeric.group(2), numeric.group(3), today)
            if parsed:
                return parsed
        words = re.search(r"(\d{1,2})(?:st|nd|rd|th|\.)?\s+([a-zä]+)\.?,?\s*(\d{4})?", window)
        if words and words.group(2).rstrip(".") in MONTHS:
            parsed = _parse_day(words.group(1), words.group(2), words.group(3), today)
            if parsed:
                return parsed
        words = re.search(r"([a-zä]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})?", window)
        if words and words.group(1).rstrip(".") in MONTHS:
            parsed = _parse_day(words.group(2), words.group(1), words.group(3), today)
            if parsed:
                return parsed
    return None


def _posting_day(job: dict) -> date | None:
    for key in ("published_at", "first_seen_at"):
        raw = str(job.get(key) or "").strip()
        if not raw:
            continue
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")[:25]).date()
        except ValueError:
            try:
                return date.fromisoformat(raw[:10])
            except ValueError:
                continue
    return None


def location_score(job: dict, job_text: str) -> tuple[float, str]:
    location = str(job.get("location") or "")
    combined = f"{location}\n{job.get('workplace_type') or ''}\n{job_text[:4000]}"
    lowered = combined.casefold()
    is_remote = any(term in lowered for term in ("remote", "home office", "homeoffice", "home-office", "work from home", "fully distributed"))
    if is_remote and any(term in lowered for term in ("worldwide", "anywhere", "global")):
        return 0.7, "Remote · worldwide"
    if is_remote:
        return 0.5, "Remote · eligibility unclear"
    if not location.strip():
        return 0.4, "Location not listed"
    return 0.55, "Location listed · check fit"


_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:years?|yrs|jahren?)\b")
_EXPERIENCE_WORDS = ("experience", "erfahrung", "berufspraxis")
# Years that describe the company ("seit 40 Jahren", "since 1985", "for over 30 years") are not a requirement.
_NOT_A_REQUIREMENT_BEFORE = ("seit", "since")
MAX_REQUIRED_YEARS = 15


def required_experience_years(lowered_text: str) -> list[int]:
    """Years of experience a posting asks for, e.g. "5+ years of experience", "mindestens 3 Jahre
    Berufserfahrung", "Berufserfahrung von 5 Jahren". A number of years only counts when an experience
    word is close by in the same sentence; "seit 40 Jahren" (company history) does not count."""
    found: list[int] = []
    for match in _YEARS.finditer(lowered_text):
        value = int(match.group(1))
        if not 1 <= value <= MAX_REQUIRED_YEARS:
            continue
        before = lowered_text[max(0, match.start() - 40):match.start()]
        after = lowered_text[match.end():match.end() + 40]
        # Stay inside the sentence.
        before = re.split(r"[.!?\n;]", before)[-1]
        after = re.split(r"[.!?\n;]", after)[0]
        if any(re.search(rf"\b{word}\b\W*(?:\w+\W+)?$", before) for word in _NOT_A_REQUIREMENT_BEFORE):
            continue
        if any(word in before or word in after for word in _EXPERIENCE_WORDS):
            found.append(value)
    return found


def rank_job(job: dict, match_result: dict, evidence: dict, preferences: dict | None = None, *, today: date | None = None, posting_language: str = "") -> dict:
    """Score one saved job. ``match_result`` comes from ``matching.match_job``."""
    preferences = preferences or load_ranking_preferences()
    today = today or date.today()
    weights = preferences.get("weights") or DEFAULT_WEIGHTS
    title = str(job.get("title") or "")
    job_text = html_to_text(str(job.get("description_text") or ""))
    full_text = f"{title}\n{job.get('location') or ''}\n{job_text}"
    lowered_full = full_text.casefold()
    lowered_title = title.casefold()

    dimensions: dict[str, dict] = {}
    strengths: list[str] = []
    gaps: list[str] = []
    flags: list[str] = []
    vetoes: list[str] = []

    # Skills (required mentions count double)
    requirements = match_result.get("skill_requirements", []) if match_result.get("available") else []
    if requirements:
        total = covered = 0.0
        for item in requirements:
            weight = 2.0 if item.get("posting_language") == "Required language in posting" else 1.0
            total += weight
            if item.get("in_selected_cv"):
                covered += weight
                strengths.append(item["skill"])
            else:
                gaps.append(item["skill"] + (" (required)" if weight > 1 else ""))
        skill_ratio = covered / total if total else 0.5
        skill_note = f"{sum(1 for item in requirements if item.get('in_selected_cv'))}/{len(requirements)} named skills have CV evidence"
    else:
        skill_ratio = 0.5
        skill_note = "No known skills detected in the posting text"
    dimensions["technical_skill_match"] = {"ratio": skill_ratio, "note": skill_note}

    # Role relevance
    target_titles = [term for term in preferences.get("target_titles", []) if term]
    title_hits = [term for term in target_titles if _phrase_in(term, lowered_title)]
    keyword_hits = match_result.get("search_terms_in_posting", []) if match_result.get("available") else []
    keyword_title_hits = [term for term in keyword_hits if _phrase_in(term, lowered_title)]
    experience_hits = match_result.get("confirmed_titles_mentioned", []) if match_result.get("available") else []
    if title_hits or experience_hits:
        role_ratio, role_note = 1.0, "Title matches " + ", ".join((title_hits or experience_hits)[:3])
    elif keyword_title_hits:
        role_ratio, role_note = 0.8, "Title contains search term " + ", ".join(keyword_title_hits[:3])
    elif keyword_hits:
        role_ratio, role_note = 0.5, "Search terms appear in the description only"
    else:
        role_ratio, role_note = 0.15, "No target title or search term found"
    dimensions["relevant_experience"] = {"ratio": role_ratio, "note": role_note}

    # Responsibilities / shared phrases
    shared = match_result.get("matched_search_terms", []) if match_result.get("available") else []
    dimensions["responsibilities_match"] = {
        "ratio": min(1.0, len(shared) / 3) if shared else 0.0,
        "note": f"{len(shared)} search phrase(s) in both posting and CV" if shared else "No shared search phrases",
    }

    # Seniority
    seniority_hits = [term for term in preferences.get("avoid_seniority_terms", []) if _phrase_in(term, lowered_title)]
    early_career_hits = [term for term in ("junior", "werkstudent", "entry", "graduate", "trainee", "associate") if _phrase_in(term, lowered_title)]
    target_seniority = preferences.get("target_seniority", "Any")
    if target_seniority == "Early career":
        if early_career_hits:
            seniority_ratio, seniority_note = 1.0, "Title matches early-career target"
        elif seniority_hits:
            seniority_ratio, seniority_note = 0.2, "Title suggests a more senior role"
        else:
            seniority_ratio, seniority_note = 0.8, "No seniority conflict found"
    elif target_seniority == "Mid-level":
        if early_career_hits:
            seniority_ratio, seniority_note = 0.2, "Title suggests an early-career role"
        elif seniority_hits:
            seniority_ratio, seniority_note = 0.2, "Title suggests a more senior role"
        else:
            years = required_experience_years(lowered_full)
            seniority_ratio, seniority_note = (0.65, f"Asks for {max(years)}+ years") if years and max(years) >= 6 else (0.9, "No seniority conflict found")
    elif target_seniority == "Senior+":
        if seniority_hits:
            seniority_ratio, seniority_note = 1.0, "Title matches senior target"
        elif early_career_hits:
            seniority_ratio, seniority_note = 0.0, "Title suggests an early-career role"
        else:
            years = required_experience_years(lowered_full)
            seniority_ratio, seniority_note = (0.75, f"Asks for {max(years)}+ years") if years and max(years) >= 6 else (0.55, "No senior-level wording found")
    elif early_career_hits:
        seniority_ratio, seniority_note = 1.0, "Junior / entry wording"
    elif seniority_hits:
        seniority_ratio, seniority_note = 0.0, "Title says " + ", ".join(seniority_hits[:2])
        flags.append("Above preferred seniority: " + ", ".join(seniority_hits[:2]))
    else:
        years = required_experience_years(lowered_full)
        if years and max(years) >= 6:
            seniority_ratio, seniority_note = 0.35, f"Asks for {max(years)}+ years"
            flags.append(f"Asks for {max(years)}+ years of experience")
        else:
            seniority_ratio, seniority_note = 0.85, "No seniority conflict found"
    dimensions["seniority_match"] = {"ratio": seniority_ratio, "note": seniority_note}

    # Location
    location_ratio, location_note = location_score(job, job_text)
    dimensions["location_and_work_arrangement"] = {"ratio": location_ratio, "note": location_note}

    # Language gate
    gate = language_gate(full_text, candidate_language_levels(evidence), posting_language)
    vetoes.extend(gate["vetoes"])
    flags.extend(gate["flags"])
    language_ratio = 0.0 if gate["vetoes"] else (0.5 if gate["flags"] else 1.0)
    dimensions["language_and_eligibility"] = {
        "ratio": language_ratio,
        "note": "; ".join(gate["vetoes"] or gate["flags"]) or "No language conflicts",
    }

    # Freshness and deadlines
    posted = _posting_day(job)
    age = (today - posted).days if posted else None
    if age is None:
        freshness, freshness_note = 0.5, "Posting date unknown"
    else:
        freshness = 1.0 if age <= 7 else 0.8 if age <= 14 else 0.6 if age <= 30 else 0.3 if age <= preferences.get("stale_after_days", 60) else 0.05
        freshness_note = f"Seen {age} day(s) ago"
    deadline = find_deadline(full_text, today)
    deadline_days = (deadline - today).days if deadline else None
    expired = False
    if deadline_days is not None and deadline_days < 0:
        expired = True
        flags.append(f"Deadline passed on {deadline.isoformat()}")
        freshness = 0.0
    elif deadline_days is not None and deadline_days <= 7:
        flags.append(f"Deadline in {deadline_days} day(s) · {deadline.isoformat()}")
    if age is not None and age > preferences.get("stale_after_days", 60) and not deadline:
        expired = True
        flags.append(f"Possibly expired · first seen {age} days ago")
    dimensions["publication_freshness"] = {"ratio": freshness, "note": freshness_note}

    # Title-only exclusions for student, internship, and temporary training roles.
    for phrase in excluded_title_hits(title, preferences.get("excluded_job_types", [])):
        vetoes.append(f"Excluded job type in title: “{phrase}”")

    # Deal-breakers
    for phrase in preferences.get("deal_breakers", []):
        if _phrase_in(phrase, lowered_full):
            vetoes.append(f"Deal-breaker: “{phrase}”")

    total_weight = sum(max(0, int(weights.get(key, 0))) for key in DEFAULT_WEIGHTS) or 1
    score = 0.0
    for key, item in dimensions.items():
        weight = max(0, int(weights.get(key, 0)))
        item["weight"] = weight
        item["points"] = round(item["ratio"] * weight * 100 / total_weight, 1)
        item["label"] = DIMENSION_LABELS[key]
        score += item["points"]
    score = round(score)
    if vetoes:
        band, tone = "Vetoed", "red"
    else:
        band, tone = next((label, colour) for threshold, label, colour in BANDS if score >= threshold)
    return {
        "score": score,
        "band": band,
        "tone": tone,
        "vetoed": bool(vetoes),
        "vetoes": vetoes,
        "flags": list(dict.fromkeys(flags)),
        "strengths": list(dict.fromkeys(strengths))[:8],
        "gaps": list(dict.fromkeys(gaps))[:8],
        "dimensions": dimensions,
        "deadline": deadline.isoformat() if deadline else "",
        "deadline_days": deadline_days,
        "expired": expired,
        "location_label": location_note,
        "language_requirements": gate["requirements"],
        "note": "Provisional review priority from visible rules. It is not an eligibility decision or interview probability.",
    }
