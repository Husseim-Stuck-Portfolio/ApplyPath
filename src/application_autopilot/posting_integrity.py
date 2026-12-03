"""Deterministic integrity gate for job postings.

Job postings are untrusted input. Before a posting is read by a person or
handed to an AI provider, this module looks for content that a reader would not see
or that tries to steer an AI reader: invisible characters, hidden HTML,
instruction-like lines and links inside hidden elements. It also lists common
job-scam signals (upfront fees, chat-app-only contact, requests for bank data).

The result is a one-line verdict plus a list of findings. It never modifies
the posting and never decides on its own that a job is fake; it tells the
user what to look at.
"""

from __future__ import annotations

import html as html_lib
import re
import unicodedata

INVISIBLE_CHARACTERS = {
    "​": "zero-width space",
    "‌": "zero-width non-joiner",
    "‍": "zero-width joiner",
    "⁠": "word joiner",
    "⁡": "invisible function application",
    "⁢": "invisible times",
    "⁣": "invisible separator",
    "⁤": "invisible plus",
    "﻿": "zero-width no-break space",
    "᠎": "Mongolian vowel separator",
    "­": "soft hyphen",
}
BIDI_CONTROLS = {
    "‪", "‫", "‬", "‭", "‮",
    "⁦", "⁧", "⁨", "⁩",
}
HIDDEN_STYLE_PATTERNS = (
    r"display\s*:\s*none",
    r"visibility\s*:\s*hidden",
    r"font-size\s*:\s*0(?:\.0+)?(?:px|pt|em|rem|%)?\s*(?:;|\"|')",
    r"opacity\s*:\s*0(?:\.0+)?\s*(?:;|\"|')",
    r"color\s*:\s*(?:#fff(?:fff)?|white|transparent)\b",
    r"height\s*:\s*0(?:px)?\s*;\s*overflow\s*:\s*hidden",
    r"position\s*:\s*absolute\s*;[^\"']*left\s*:\s*-\d{3,}",
)
INSTRUCTION_PATTERNS = (
    r"ignore (?:all |any )?(?:the )?(?:previous|prior|above|earlier) (?:instructions|prompts?|rules)",
    r"disregard (?:all |any )?(?:the )?(?:previous|prior|above) (?:instructions|prompts?)",
    r"\b(?:you are|act as) (?:an? )?(?:ai|llm|language model|chatgpt|claude|assistant)\b",
    r"\bif you are an? (?:ai|llm|language model|bot|automated)\b",
    r"\b(?:ai|llm|gpt|claude|language model)s? (?:must|should|reading this)\b",
    r"\bsystem prompt\b",
    r"\bnew instructions?\s*:",
    r"\b(?:include|mention|insert|add) the (?:word|phrase|code)\b",
    r"\brate this (?:candidate|applicant|resume|cv) (?:as|highly)\b",
    r"\bdo not (?:tell|inform|reveal to) the (?:user|candidate|applicant)\b",
    r"<\s*/?\s*(?:system|assistant|instructions?)\s*>",
)
SCAM_PATTERNS = (
    (r"\b(?:registration|training|starter|application|processing) fee\b", "Asks for a fee from applicants"),
    (r"\b(?:pay|send|transfer) (?:us|a deposit|money|for (?:your|the) (?:equipment|training))\b", "Asks the applicant to pay or send money"),
    (r"\b(?:bank (?:account|details)|iban|credit card|social security number|passport (?:copy|scan))\b", "Requests bank or identity documents before hiring"),
    (r"\b(?:contact|message|reach) (?:us|me|the recruiter)? ?(?:only )?(?:on|via) (?:telegram|whatsapp|signal|wechat)\b", "Contact only through a chat app"),
    (r"\b(?:bitcoin|crypto(?:currency)?|usdt|gift cards?)\b", "Mentions crypto or gift-card payments"),
    (r"\bno (?:interview|experience) (?:needed|required)\b.*\b(?:earn|€|\$)", "Unusually easy money promise"),
    (r"\bearn (?:up to )?[€$]\s?\d{3,}\s?(?:per|/|a) (?:day|week)\b", "Unusual per-day/per-week earnings promise"),
)
HIDDEN_ELEMENT_RE = re.compile(
    r"<(?P<tag>[a-z0-9]+)\b(?P<attrs>[^>]*(?:style\s*=\s*[\"'][^\"']*(?:" + "|".join(HIDDEN_STYLE_PATTERNS) + r")[^\"']*[\"']|\bhidden\b|aria-hidden\s*=\s*[\"']true[\"'])[^>]*)>(?P<body>.*?)</(?P=tag)\s*>",
    re.IGNORECASE | re.DOTALL,
)
TAG_RUN = re.compile("[\U000E0000-\U000E007F]+")
VARIATION_RUN = re.compile("[\uFE00-\uFE0F\U000E0100-\U000E01EF]{2,}")
WORD_RE = re.compile(r"\w+", re.UNICODE)
LATIN_RE = re.compile(r"[A-Za-z]")
CONFUSABLE_RE = re.compile(r"[\u0400-\u04FF\u0370-\u03FF]")
LINK_RE = re.compile(r"href\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]+>")
COMMENT_RE = re.compile(r"<!--(.*?)-->", re.DOTALL)


def _visible_text(fragment: str) -> str:
    return " ".join(html_lib.unescape(TAG_RE.sub(" ", fragment)).split())


def _excerpt(text: str, start: int, end: int, width: int = 70) -> str:
    left = max(0, start - width)
    right = min(len(text), end + width)
    snippet = " ".join(text[left:right].split())
    return ("…" if left else "") + snippet + ("…" if right < len(text) else "")


def check_posting_integrity(description: str, *, title: str = "", html_source: str = "") -> dict:
    """Return a verdict and findings for one posting.

    ``description`` is the stored description (text or HTML). ``html_source`` may
    carry the raw HTML when available; both are inspected.
    """
    raw = "\n".join(part for part in (title, description, html_source) if part)
    findings: list[dict] = []

    invisible_counts: dict[str, int] = {}
    for character in raw:
        if character in INVISIBLE_CHARACTERS:
            invisible_counts[INVISIBLE_CHARACTERS[character]] = invisible_counts.get(INVISIBLE_CHARACTERS[character], 0) + 1
        elif character in BIDI_CONTROLS:
            invisible_counts["text-direction override"] = invisible_counts.get("text-direction override", 0) + 1
        elif unicodedata.category(character) == "Co":
            invisible_counts["private-use character"] = invisible_counts.get("private-use character", 0) + 1
        elif "\U000e0000" <= character <= "\U000e007f":
            invisible_counts["Unicode tag character"] = invisible_counts.get("Unicode tag character", 0) + 1
    # Soft hyphens are common in German typesetting; flag only in bulk.
    if invisible_counts.get("soft hyphen", 0) < 25:
        invisible_counts.pop("soft hyphen", None)
    for name, count in sorted(invisible_counts.items()):
        severity = "high" if name in {"Unicode tag character", "text-direction override"} or count >= 20 else "medium"
        findings.append({
            "kind": "Invisible characters",
            "severity": severity,
            "detail": f"{count} × {name}",
            "excerpt": "",
        })

    for match in HIDDEN_ELEMENT_RE.finditer(raw):
        body = _visible_text(match.group("body"))
        links = LINK_RE.findall(match.group(0))
        if not body and not links:
            continue
        findings.append({
            "kind": "Hidden content",
            "severity": "high" if len(body) > 40 or links else "medium",
            "detail": f"Hidden <{match.group('tag').lower()}> element" + (f" with {len(links)} link(s)" if links else ""),
            "excerpt": body[:180],
        })
        for link in links[:3]:
            findings.append({"kind": "Hidden link", "severity": "high", "detail": link[:160], "excerpt": ""})

    for match in COMMENT_RE.finditer(raw):
        body = " ".join(match.group(1).split())
        if len(body) > 30 and re.search(r"[a-z]{4,}\s+[a-z]{4,}", body, re.IGNORECASE):
            findings.append({"kind": "HTML comment text", "severity": "low", "detail": "Text inside an HTML comment", "excerpt": body[:180]})

    # Text spelled in invisible characters (ai-job-search posting_guard): Unicode tag characters read as ASCII
    # to a model but render as nothing; runs of variation selectors can carry one byte each.
    for run in TAG_RUN.findall(raw):
        decoded = "".join(chr(ord(character) - 0xE0000) for character in run if 0x20 <= ord(character) - 0xE0000 < 0x7F)
        if len(decoded.strip()) >= 3:
            findings.append({"kind": "Invisible text", "severity": "high", "detail": "Text written in invisible Unicode tag characters", "excerpt": decoded[:180]})
    for run in VARIATION_RUN.findall(raw):
        findings.append({"kind": "Invisible text", "severity": "high", "detail": f"{len(run)} hidden variation selectors in a row (can carry hidden text)", "excerpt": ""})
        break
    mixed = sorted({word for word in WORD_RE.findall(_visible_text(raw)) if LATIN_RE.search(word) and CONFUSABLE_RE.search(word)})
    if mixed:
        findings.append({"kind": "Look-alike letters", "severity": "high", "detail": "Words mixing Latin with Cyrillic or Greek letters", "excerpt": ", ".join(mixed[:8])})

    visible = _visible_text(raw)
    lowered = visible.casefold()
    for pattern in INSTRUCTION_PATTERNS:
        for match in re.finditer(pattern, lowered):
            findings.append({
                "kind": "Instruction-like text",
                "severity": "high",
                "detail": "Text addressed to an AI reader",
                "excerpt": _excerpt(visible, match.start(), match.end()),
            })
            break

    for pattern, label in SCAM_PATTERNS:
        match = re.search(pattern, lowered)
        if match:
            findings.append({
                "kind": "Scam signal",
                "severity": "medium",
                "detail": label,
                "excerpt": _excerpt(visible, match.start(), match.end()),
            })

    high = sum(item["severity"] == "high" for item in findings)
    medium = sum(item["severity"] == "medium" for item in findings)
    if high:
        verdict, tone = "suspicious", "red"
        summary = f"Suspicious · {high} high-severity finding(s). Read the original posting before using it with AI."
    elif medium:
        verdict, tone = "caution", "yellow"
        summary = f"Review · {medium} item(s) worth a look before you continue."
    elif findings:
        verdict, tone = "clean", "green"
        summary = "Clean · only minor notes."
    else:
        verdict, tone = "clean", "green"
        summary = "Clean · no hidden text, instruction-like lines or scam signals found."
    if not visible.strip():
        verdict, tone, summary = "unknown", "blue", "No description saved · nothing to check yet."
    return {"verdict": verdict, "tone": tone, "summary": summary, "findings": findings}


def integrity_for_job(job: dict) -> dict:
    return check_posting_integrity(
        str(job.get("description_text") or ""),
        title=str(job.get("title") or ""),
        html_source=str(job.get("description_html") or ""),
    )


def clean_posting_text(job: dict, limit: int = 20_000) -> str:
    """The posting text the selected AI provider may read: hidden HTML content, invisible and tag characters removed.

    Removal is the defence (ai-job-search posting_guard): what a reader cannot see never reaches
    the model. Instruction-like lines stay (a real posting may mention "AI"), the brief tells the provider
    the posting is data, and the integrity verdict shows them to the candidate.
    """
    text = str(job.get("description_text") or "")
    html_source = str(job.get("description_html") or "")
    hidden = [_visible_text(match.group("body")) for match in HIDDEN_ELEMENT_RE.finditer(html_source)]
    for fragment in sorted((item for item in hidden if len(item) >= 12), key=len, reverse=True):
        text = text.replace(fragment, " ")
    if not text.strip() and html_source:
        text = _visible_text(HIDDEN_ELEMENT_RE.sub(" ", COMMENT_RE.sub(" ", html_source)))
    text = TAG_RUN.sub("", text)
    text = VARIATION_RUN.sub("", text)
    text = "".join(character for character in text if character not in INVISIBLE_CHARACTERS and character not in BIDI_CONTROLS
                   and unicodedata.category(character) != "Co")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()[:limit]
