"""Private import of a user's Reactive Resume JSON export."""

from __future__ import annotations

import json
from pathlib import Path

from application_autopilot.private_store import load_json, save_json

MAX_RESUME_BYTES = 15 * 1024 * 1024
RESUME_FILE = "master_resume.json"
PROFILE_FILE = "candidate_profile.json"


def import_resume_json(content: bytes, data_dir: str | Path | None = None) -> dict:
    """Validate and save a resume export in the owner-only local data folder."""
    if not content or len(content) > MAX_RESUME_BYTES:
        raise ValueError("Choose a non-empty JSON resume export under 15 MB.")
    try:
        resume = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("This file is not valid UTF-8 JSON.") from None
    if not isinstance(resume, dict):
        raise ValueError("The resume export must contain a JSON object.")
    sections = resume.get("sections")
    if not isinstance(sections, dict) or not sections:
        raise ValueError("Use a Reactive Resume JSON export with at least one resume section.")
    has_content = bool(resume.get("summary")) or any(
        isinstance(section, dict) and isinstance(section.get("items"), list) and section["items"]
        for section in sections.values()
    )
    if not has_content:
        raise ValueError("The resume export has no summary or section entries to review.")

    resume_path = save_json(RESUME_FILE, resume, data_dir)
    profile = load_json(PROFILE_FILE, {}, data_dir)
    if not isinstance(profile, dict):
        profile = {}
    sources = profile.get("sources") if isinstance(profile.get("sources"), dict) else {}
    sources["master_resume"] = {"path": RESUME_FILE, "document_name": "Master CV"}
    profile["sources"] = sources
    extracted_roles = []
    for section_key, section in sections.items():
        if not isinstance(section, dict) or not any(marker in f"{section_key} {section.get('name', '')}".casefold() for marker in ("experience", "employment", "work history")):
            continue
        items = section.get("items") if isinstance(section.get("items"), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or item.get("position") or item.get("role") or item.get("name") or "").strip()[:200]
            if not title:
                continue
            extracted_roles.append({
                "source_title": title,
                "title": title,
                "company": str(item.get("company") or "").strip()[:200],
                "start_date": str(item.get("startDate") or item.get("start_date") or "").strip()[:100],
                "end_date": str(item.get("endDate") or item.get("end_date") or "").strip()[:100],
                "location": str(item.get("location") or "").strip()[:200],
                "verification_state": "needs_review",
            })
    # Replacing a CV must also clear experience extracted from an older CV.
    profile["experience"] = extracted_roles
    save_json(PROFILE_FILE, profile, data_dir)
    return {"resume_path": resume_path, "document_name": "Master CV"}
