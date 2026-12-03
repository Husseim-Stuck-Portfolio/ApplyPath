"""Saved for later: postings you found but are not ready to decide on.

A posting saved for later is stored in your local job database (so nothing is lost and
duplicate checks still see it) and marked in ``saved_for_later.json``. While it is
there it is hidden from Discover results, Rank & triage, Match, Pipeline and the other
working lists; the "Saved for later" page lists them with when you saved them, how old
the posting is, an optional reminder date and your note. From there you move them back
into the pipeline (New or Shortlist), drop them (Not interested) or delete them.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from application_autopilot.private_store import load_json, save_json

LATER_FILE = "saved_for_later.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def load(directory=None) -> dict[str, dict]:
    value = load_json(LATER_FILE, {}, directory)
    return {str(int(key)): item for key, item in value.items() if str(key).isdigit() and isinstance(item, dict)}


def parked_ids(directory=None, entries: dict | None = None) -> set[int]:
    return {int(key) for key in (load(directory) if entries is None else entries)}


def park(job_ids: list[int], *, reason: str = "", note: str = "", revisit_on: str = "", directory=None) -> int:
    """Save these jobs for later. Returns how many were newly saved (already saved ones keep their date)."""
    if revisit_on and _day(revisit_on) is None:
        raise ValueError("The reminder date must be YYYY-MM-DD.")
    entries = load(directory)
    added = 0
    for job_id in {int(item) for item in job_ids if int(item) > 0}:
        entry = entries.get(str(job_id))
        if entry is None:
            entries[str(job_id)] = {"saved_at": _now(), "reason": reason[:120], "note": note.strip()[:1000], "revisit_on": revisit_on[:10]}
            added += 1
        else:
            if note.strip():
                entry["note"] = note.strip()[:1000]
            if revisit_on:
                entry["revisit_on"] = revisit_on[:10]
    save_json(LATER_FILE, entries, directory)
    return added


def unpark(job_ids: list[int], directory=None) -> int:
    entries = load(directory)
    removed = 0
    for job_id in job_ids:
        removed += entries.pop(str(int(job_id)), None) is not None
    save_json(LATER_FILE, entries, directory)
    return removed


def update(job_id: int, *, note: str | None = None, revisit_on: str | None = None, directory=None) -> dict:
    entries = load(directory)
    entry = entries.get(str(int(job_id)))
    if entry is None:
        raise ValueError("That posting is no longer saved for later.")
    if revisit_on is not None:
        if revisit_on and _day(revisit_on) is None:
            raise ValueError("The reminder date must be YYYY-MM-DD.")
        entry["revisit_on"] = revisit_on[:10]
    if note is not None:
        entry["note"] = note.strip()[:1000]
    save_json(LATER_FILE, entries, directory)
    return entry


def due(entries: dict[str, dict], today: date | None = None) -> set[int]:
    """Saved postings whose reminder date has come."""
    today = today or date.today()
    return {int(key) for key, item in entries.items() if (day := _day(item.get("revisit_on"))) and day <= today}


def ages(entry: dict, job: dict, today: date | None = None) -> dict:
    """Days since you saved it and since the employer posted it (older postings may be filled)."""
    today = today or date.today()
    saved = _day(entry.get("saved_at"))
    posted = _day(job.get("published_at"))
    return {"saved_days": (today - saved).days if saved else None, "posted_days": (today - posted).days if posted else None}
