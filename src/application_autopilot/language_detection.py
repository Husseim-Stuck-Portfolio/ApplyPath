from __future__ import annotations

import re


_GERMAN_WORDS = {
    "aber", "ab", "als", "an", "auch", "auf", "aus", "bei", "beim", "bis", "bist", "bitte",
    "das", "dass", "dem", "den", "der", "des", "die", "diese", "diesem", "diesen", "dieser",
    "du", "durch", "ein", "eine", "einem", "einen", "einer", "eines", "für", "geeignet", "gesucht",
    "haben", "hier", "ihre", "ihren", "ihrer", "im", "in", "ist", "kann", "können", "mit", "nach",
    "oder", "sich", "sie", "sind", "stellen", "und", "unser", "unsere", "unsere", "vom", "von", "vor",
    "werden", "wie", "wir", "wird", "wirken", "zu", "zum", "zur", "über", "berufserfahrung", "kenntnisse",
    "bewerbung", "aufgaben", "anforderungen", "stellenangebot", "stellenanzeige", "verantwortung", "arbeitgeber",
}
_ENGLISH_WORDS = {
    "a", "about", "an", "and", "are", "as", "at", "be", "by", "can", "experience", "for", "from",
    "have", "how", "in", "is", "it", "job", "join", "looking", "of", "on", "or", "our", "role", "skills",
    "team", "the", "their", "this", "to", "we", "what", "when", "where", "which", "who", "will", "with",
    "work", "you", "your", "responsibilities", "requirements", "qualifications", "apply", "application", "seeking",
}


def detect_text_language(text: object) -> tuple[str, str, int, int]:
    """Return a simple explainable English/German estimate and evidence counts."""
    words = re.findall(r"[a-zäöüß]+", str(text or "").casefold())
    german_hits = sum(word in _GERMAN_WORDS for word in words)
    english_hits = sum(word in _ENGLISH_WORDS for word in words)
    german_hits += 2 * sum(character in str(text or "").casefold() for character in "äöüß")
    if german_hits >= 3 and german_hits > english_hits:
        return "German", "high" if german_hits >= english_hits + 4 else "medium", german_hits, english_hits
    if english_hits >= 3 and english_hits >= german_hits:
        return "English", "high" if english_hits >= german_hits + 4 else "medium", german_hits, english_hits
    return "English", "low", german_hits, english_hits


def detect_job_language(job: dict) -> dict[str, object]:
    """Estimate the main language from a posting's title and visible text."""
    title = str(job.get("title") or "")
    description = str(job.get("description_text") or "")
    if not description:
        description = re.sub(r"<[^>]+>", " ", str(job.get("description_html") or ""))
    text = f"{title} {title} {description}"
    language, confidence, german_hits, english_hits = detect_text_language(text)
    if len(re.findall(r"\w+", text, flags=re.UNICODE)) < 25:
        confidence = "low"
    return {
        "language": language,
        "confidence": confidence,
        "german_signals": german_hits,
        "english_signals": english_hits,
    }
