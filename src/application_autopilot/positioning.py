"""Optional primary/adjacent career profiles with per-job matching.

The two editable profiles affect framing and ordering only, never candidate
facts. Users can turn the feature off, define target titles and signal terms,
and override the suggested profile for each job.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

from application_autopilot.private_store import data_dir, load_json, save_json

POSITIONING_FILE = "positioning.json"
ANGLE_SETTINGS_FILE = "positioning_settings.json"
JOB_ANGLES_FILE = "job_angles.json"
ANGLE_IDS = ("primary", "adjacent")

DEFAULT_ANGLES: dict[str, dict] = {
    "primary": {
        "id": "primary", "label": "Primary career profile", "short_label": "Primary",
        "icon": "🔹", "for_roles": "Roles closest to your verified experience",
        "headline_en": "Professional headline based on verified experience",
        "headline_de": "Berufliches Profil auf Basis bestätigter Erfahrung",
        "pitch_en": "", "pitch_de": "", "target_titles": [], "signal_terms": [],
        "lead_skills": [], "cv_section_order": ["Profile", "Key skills", "Experience", "Projects", "Education", "Languages"],
        "cv_guidance": ["Prioritize recent, relevant, and verified experience.", "Use posting terms only when your source material supports them."],
        "letter_guidance": ["Connect the employer's stated need to a verified example.", "Describe a concrete contribution grounded in your experience."],
        "keywords_to_mirror": [], "interview_pitch_guidance": "Describe your experience using only facts you have verified.",
        "base_resume_path": "", "base_resume_id": "", "base_letter_id": "",
    },
    "adjacent": {
        "id": "adjacent", "label": "Adjacent-career profile", "short_label": "Adjacent",
        "icon": "🔸", "for_roles": "Career-transition roles supported by transferable experience",
        "headline_en": "Career-transition headline grounded in verified experience",
        "headline_de": "Profil für den nächsten Karriereschritt auf Basis bestätigter Erfahrung",
        "pitch_en": "", "pitch_de": "", "target_titles": [], "signal_terms": [],
        "lead_skills": [], "cv_section_order": ["Profile", "Transferable skills", "Relevant experience", "Projects", "Education", "Languages"],
        "cv_guidance": ["Lead with verified transferable skills and examples.", "Label adjacent experience accurately; do not imply unheld qualifications."],
        "letter_guidance": ["Explain the transition using verified experience.", "Connect transferable skills to the posting without overstating fit."],
        "keywords_to_mirror": [], "interview_pitch_guidance": "Explain the career transition with evidence and clear limits.",
        "base_resume_path": "", "base_resume_id": "", "base_letter_id": "",
    },
}
LIST_FIELDS = ("target_titles", "signal_terms", "lead_skills", "cv_section_order", "cv_guidance", "letter_guidance", "keywords_to_mirror")
TEXT_FIELDS = ("label", "short_label", "icon", "for_roles", "headline_en", "headline_de", "pitch_en", "pitch_de", "interview_pitch_guidance", "base_resume_path", "base_resume_id", "base_letter_id")


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9äöüß/+#]+", str(text or "").casefold())


def _phrase_count(phrase: str, tokens: list[str], vocabulary: set[str] | None = None) -> int:
    wanted = _tokens(phrase)
    if not wanted or len(wanted) > len(tokens):
        return 0
    if len(wanted) == 1 and len(wanted[0]) >= 6:
        # Long skill terms may also match their grammatical compounds.
        return sum(1 for token in tokens if token.startswith(wanted[0]))
    if vocabulary is not None and any(token not in vocabulary for token in wanted):
        return 0
    width = len(wanted)
    return sum(1 for index in range(len(tokens) - width + 1) if tokens[index:index + width] == wanted)


def load_positioning(directory=None) -> dict[str, dict]:
    stored = load_json(POSITIONING_FILE, {}, directory)
    result = copy.deepcopy(DEFAULT_ANGLES)
    for angle_id in ANGLE_IDS:
        overrides = stored.get(angle_id) if isinstance(stored.get(angle_id), dict) else {}
        for field in TEXT_FIELDS:
            if field in overrides and isinstance(overrides[field], str):
                result[angle_id][field] = overrides[field].strip()
        for field in LIST_FIELDS:
            if isinstance(overrides.get(field), list):
                result[angle_id][field] = [str(item).strip() for item in overrides[field] if str(item).strip()]
    return result


def save_positioning(angles: dict[str, dict], directory=None) -> Path:
    clean: dict[str, dict] = {}
    for angle_id in ANGLE_IDS:
        source = angles.get(angle_id, {})
        clean[angle_id] = {field: str(source.get(field) or "").strip()[:2000] for field in TEXT_FIELDS if field in source}
        for field in LIST_FIELDS:
            if field in source:
                values = source[field]
                if isinstance(values, str):
                    values = values.splitlines()
                clean[angle_id][field] = [str(item).strip()[:300] for item in values if str(item).strip()][:80]
    return save_json(POSITIONING_FILE, clean, directory)


def reset_positioning(directory=None) -> Path:
    return save_json(POSITIONING_FILE, {}, directory)


def load_job_angles(directory=None) -> dict[str, str]:
    value = load_json(JOB_ANGLES_FILE, {}, directory)
    return {str(key): str(angle) for key, angle in value.items() if angle in ANGLE_IDS}


def set_job_angle(job_id: int, angle: str | None, directory=None) -> None:
    """Store a manual angle for one job; ``None`` returns it to automatic."""
    angles = load_job_angles(directory)
    if angle in ANGLE_IDS:
        angles[str(int(job_id))] = angle
    else:
        angles.pop(str(int(job_id)), None)
    save_json(JOB_ANGLES_FILE, angles, directory)


def set_job_angles(changes: dict[int, str | None], directory=None) -> int:
    angles = load_job_angles(directory)
    changed = 0
    for job_id, angle in changes.items():
        key = str(int(job_id))
        before = angles.get(key)
        if angle in ANGLE_IDS:
            angles[key] = angle
        else:
            angles.pop(key, None)
        changed += angles.get(key) != before
    save_json(JOB_ANGLES_FILE, angles, directory)
    return changed


def classify_job(job: dict, angles: dict[str, dict] | None = None) -> dict:
    """Compare posting text with the two user-configured angle profiles."""
    angles = angles or load_positioning()
    title_tokens = _tokens(job.get("title"))
    body_tokens = _tokens(job.get("description_text"))[:6000]
    title_vocabulary, body_vocabulary = set(title_tokens), set(body_tokens)
    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    title_hits: dict[str, list[str]] = {}
    for angle_id in ANGLE_IDS:
        angle = angles[angle_id]
        titles = angle.get("target_titles") or []
        terms = angle.get("signal_terms") or []
        in_title = [term for term in [*titles, *terms] if _phrase_count(term, title_tokens, title_vocabulary)]
        in_body = [term for term in terms if _phrase_count(term, body_tokens, body_vocabulary)]
        body_score = sum(min(3, _phrase_count(term, body_tokens, body_vocabulary)) for term in in_body)
        title_specificity = sum(max(0, len(_tokens(term)) - 1) for term in in_title)
        scores[angle_id] = 4 * len(in_title) + title_specificity + min(12, body_score)
        title_hits[angle_id] = list(dict.fromkeys(in_title))
        evidence[angle_id] = list(dict.fromkeys(in_title + in_body))[:8]
    first, second = ANGLE_IDS
    if title_hits[first] and not title_hits[second]:
        angle_id, confidence = first, "high"
    elif title_hits[second] and not title_hits[first]:
        angle_id, confidence = second, "high"
    elif scores[first] == scores[second] == 0:
        angle_id, confidence = first, "low"
    else:
        angle_id = first if scores[first] >= scores[second] else second
        difference = abs(scores[first] - scores[second])
        confidence = "high" if difference >= 8 else "medium" if difference >= 3 else "low"
    reason = (
        f"Title matches {', '.join(title_hits[angle_id][:3])}" if title_hits[angle_id]
        else f"Description matches {', '.join(evidence[angle_id][:4])}" if evidence[angle_id]
        else f"No configured signals; defaulting to {angles[first]['label']}"
    )
    return {"angle": angle_id, "confidence": confidence, "scores": scores,
            "evidence": evidence, "reason": reason}


def angles_enabled(directory=None) -> bool:
    settings = load_json(ANGLE_SETTINGS_FILE, {"enabled": False}, directory)
    return bool(settings.get("enabled", False)) if isinstance(settings, dict) else False


def set_angles_enabled(enabled: bool, directory=None) -> Path:
    return save_json(ANGLE_SETTINGS_FILE, {"enabled": bool(enabled)}, directory)


def resolve_job_angle(job: dict, angles: dict[str, dict] | None = None, overrides: dict[str, str] | None = None) -> dict:
    angles = angles or load_positioning()
    overrides = load_job_angles() if overrides is None else overrides
    detected = classify_job(job, angles)
    if not angles_enabled():
        detected = {**detected, "angle": ANGLE_IDS[0], "confidence": "single-profile",
                    "reason": "Two-angle mode is off; using the primary profile."}
        overrides = {}
    manual = overrides.get(str(job.get("id")))
    angle_id = manual or detected["angle"]
    return {
        **detected,
        "detected_angle": detected["angle"],
        "angle": angle_id,
        "source": "manual" if manual else "automatic",
        "reason": (
            detected["reason"] if not manual or manual == detected["angle"]
            else f"chosen manually by the candidate; the posting wording pointed to {angles[detected['angle']]['label']} ({detected['reason'].lower()})"
        ),
        "profile": angles[angle_id],
    }


def all_target_titles(angles: dict[str, dict] | None = None) -> list[str]:
    angles = angles or load_positioning()
    return list(dict.fromkeys(title for angle_id in ANGLE_IDS for title in angles[angle_id]["target_titles"]))


def archived_resume_options(project_root: str | Path) -> list[str]:
    """Relative paths of archived Reactive Resume JSON exports that can serve as a per-angle base CV."""
    root = Path(project_root).resolve()
    archive = data_dir() / "rxresume_archive"
    if not archive.is_dir():
        return []
    options = []
    for path in sorted(archive.rglob("*.json")):
        if path.name.endswith(".provenance.json") or path.name == "manifest.jsonl":
            continue
        try:
            options.append(str(path.resolve().relative_to(root)))
        except ValueError:
            options.append(str(path.resolve()))
    return options


def resolve_base_resume(angle: dict, project_root: str | Path) -> Path | None:
    """Return the angle's base CV JSON if configured, readable and inside the project or data folder."""
    raw = str(angle.get("base_resume_path") or "").strip()
    if not raw:
        return None
    root = Path(project_root).resolve()
    candidate = Path(raw).expanduser()
    candidate = (candidate if candidate.is_absolute() else root / candidate).resolve()
    allowed = (root, data_dir().resolve())
    if not any(candidate == base or base in candidate.parents for base in allowed):
        return None
    return candidate if candidate.is_file() else None


def brief_section(resolved: dict, language: str) -> str:
    """Markdown block added to the Claude brief for the chosen angle."""
    angle = resolved["profile"]
    german = language == "German"
    headline = angle["headline_de"] if german and angle.get("headline_de") else angle["headline_en"]
    pitch = angle["pitch_de"] if german and angle.get("pitch_de") else angle.get("pitch_en", "")
    configured_profiles = load_positioning()
    other_label = next(configured_profiles[key]["label"] for key in ANGLE_IDS if key != angle["id"])
    lines = [
        "## Positioning angle for this application",
        "",
        f"Use the **{angle['label']}** angle ({resolved['reason'] if resolved['source'] == 'manual' else 'detected from the posting: ' + resolved['reason']}).",
        "This changes framing, emphasis and ordering only. It never adds facts: every claim still needs a source in the master resume or verified profile, and the truth rules below take priority.",
        "",
        f"- **CV headline / title line:** {headline}",
        f"- **Typical roles for this angle:** {angle['for_roles']}",
    ]
    if pitch:
        lines.append(f"- **Candidate-approved pitch (keep its meaning):** {pitch}")
    lines += [
        f"- **Lead skills, in this order where the source supports them:** {', '.join(angle['lead_skills'])}",
        f"- **CV section order:** {' → '.join(angle['cv_section_order'])}",
        "",
        "**CV emphasis**",
        *[f"- {item}" for item in angle["cv_guidance"]],
        "",
        "**Motivation letter storyline**",
        *[f"- {item}" for item in angle["letter_guidance"]],
        "",
        f"**Posting phrases worth mirroring when truthful:** {', '.join(angle['keywords_to_mirror'])}",
    ]
    lines += [
        "",
        f"Keep the framing consistent with the selected profile. Mention the other configured profile ({other_label}) only when the posting clearly calls for both and the source documents support it.",
        "",
    ]
    return "\n".join(lines)
