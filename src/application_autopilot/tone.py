"""Tone settings for CV and motivation-letter drafting, including optional light humor.

Humor starts off and can be enabled and edited by each user. The setting lives
in ``tone_settings.json`` and feeds:

* the drafting brief (``brief_section``),
* the hiring-manager reviewer (``reviewer_note``) so it does not edit the humor out,
* the Humanizer (``humanizer_rule``) so the joke survives the rewrite.

Humor never bends the truth: every fact in a funny line must still come from the CV,
and numbers stay exact.
"""

from __future__ import annotations

from application_autopilot.private_store import load_json, save_json

TONE_FILE = "tone_settings.json"
DEFAULT_SAMPLE = (
    "A good process should make complex work easier to understand. I enjoy finding the clear next step in a messy problem."
)
LEVELS = {"subtle": "one light touch", "warm": "one or two light touches"}


def load_tone(directory=None) -> dict:
    value = load_json(TONE_FILE, {}, directory)
    level = str(value.get("level") or "subtle")
    return {
        "humor": bool(value.get("humor", False)),
        "level": level if level in LEVELS else "subtle",
        "sample": str(value.get("sample") or DEFAULT_SAMPLE).strip()[:1500],
        "in_resume": bool(value.get("in_resume", True)),
    }


def save_tone(directory=None, **changes) -> dict:
    current = load_tone(directory)
    for key in ("humor", "in_resume"):
        if key in changes:
            current[key] = bool(changes[key])
    if changes.get("level") in LEVELS:
        current["level"] = changes["level"]
    if "sample" in changes:
        current["sample"] = str(changes["sample"] or "").strip()[:1500] or DEFAULT_SAMPLE
    save_json(TONE_FILE, current, directory)
    return current


def brief_section(tone: dict, language: str = "English") -> str:
    """Markdown section for the drafting brief."""
    german = str(language).casefold().startswith(("de", "german"))
    lines = [
        "## Tone: win over the hiring manager",
        "",
        "- Write for the person who decides: a hiring manager or recruiter skimming many applications. The first two lines of the letter and the CV profile must make them want to keep reading: concrete, confident, human.",
        "- Lead with the evidence that matters most for this posting (scale, results, tools they named), in plain words.",
    ]
    if not tone.get("humor"):
        lines += ["- Keep the tone professional and warm, without jokes.", ""]
        return "\n".join(lines)
    amount = LEVELS[tone.get("level", "subtle")]
    lines += [
        f"- **Light humor is wanted** ({amount} in the letter). The candidate's own line, approved by them, shows the voice:",
        "",
        f"  > {tone.get('sample') or DEFAULT_SAMPLE}",
        "",
        "- Motivation letter: open with a short, self-aware line in this spirit, adapted to this role and company (you may reuse the candidate's line, "
        "tightened, when it fits). Then go straight to the evidence. Do not explain the joke, do not stack jokes, and keep the rest of the letter serious and specific.",
    ]
    if tone.get("in_resume", True):
        lines.append("- CV: at most one light half-sentence in the profile summary. Headings, experience bullets, skills and dates stay strictly factual and ATS-friendly.")
    else:
        lines.append("- CV: no humor at all; keep it strictly factual and ATS-friendly.")
    lines += [
        "- Humor never bends facts: every number and claim in a funny line must come from the candidate sources and stay exact "
        "Use only numbers and claims present in the candidate's source material. No sarcasm, nothing at anyone's expense, no memes, no emojis.",
        "- Read the room: for conservative employers (banks, insurance, public sector, law, healthcare) or a very formal posting, reduce it to a gentle hint.",
    ]
    if german:
        lines.append("- German drafts: keep it subtle, a wink rather than a joke, in correct business German (Sie-Form). Translate the idea, never the English line word for word.")
    lines.append("")
    return "\n".join(lines)


def reviewer_note(tone: dict) -> str:
    if not tone.get("humor"):
        return ""
    return (
        "\n\nTONE: the candidate deliberately wants light humor (a self-aware opening line in the letter, at most a half-sentence in the CV profile) "
        "to win over the hiring manager. Do not remove it or call it unprofessional. Edit it only if it is inaccurate, misses this employer's tone, "
        "is longer than two sentences, or there are several jokes; then propose a tighter version."
    )


def humanizer_rule(tone: dict) -> str:
    if not tone.get("humor"):
        return ""
    return ("The candidate deliberately wants light humor: keep the humorous opening line of the letter (and a light touch in the CV profile, "
            "if present). You may tighten it, but do not remove it, flatten it into corporate language, or add more jokes.")
