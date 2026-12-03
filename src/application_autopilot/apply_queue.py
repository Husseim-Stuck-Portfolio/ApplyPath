"""Ordered "Apply now" queue of roles whose reviewed CV and letter are ready.

The order is the user's; it is stored privately in ``apply_queue.json``. Roles
become eligible when :func:`draft_queue.document_state` reports ``ready`` and
the role is not applied, rejected or closed. Newly ready roles are appended at
the end; roles that stop being eligible drop out automatically.
"""

from __future__ import annotations

import shlex
from pathlib import Path

from application_autopilot.private_store import load_json, save_json

APPLY_QUEUE_FILE = "apply_queue.json"
NOT_APPLICABLE = {"submitted_verified", "submission_unknown", "screening", "interview", "offer", "rejected", "not_interested", "closed"}


def load_order(directory=None) -> list[int]:
    value = load_json(APPLY_QUEUE_FILE, {}, directory)
    order = value.get("order", []) if isinstance(value, dict) else []
    result: list[int] = []
    for item in order:
        try:
            job_id = int(item)
        except (TypeError, ValueError):
            continue
        if job_id not in result:
            result.append(job_id)
    return result


def save_order(order: list[int], directory=None) -> None:
    save_json(APPLY_QUEUE_FILE, {"order": [int(job_id) for job_id in dict.fromkeys(order)]}, directory)


def ready_jobs(jobs: list[dict], states: dict[int, dict]) -> list[dict]:
    return [
        job for job in jobs
        if states.get(int(job["id"]), {}).get("state") == "ready"
        and str(job.get("status") or "") not in NOT_APPLICABLE
        and str(job.get("url") or "").strip()
    ]


def ordered_ready(jobs: list[dict], states: dict[int, dict], directory=None, scores: dict[int, int] | None = None) -> list[dict]:
    """Ready jobs in the saved order; new ones are appended highest score first
    (oldest readiness first when no scores are given). Manual moves are kept."""
    eligible = {int(job["id"]): job for job in ready_jobs(jobs, states)}
    order = [job_id for job_id in load_order(directory) if job_id in eligible]
    newcomers = sorted(
        (job_id for job_id in eligible if job_id not in order),
        key=lambda job_id: (-(scores or {}).get(job_id, 0), states[job_id]["documents"].get("updated") or 0),
    )
    final = order + newcomers
    if final != load_order(directory):
        save_order(final, directory)
    return [eligible[job_id] for job_id in final]


def move(job_id: int, offset: int, directory=None) -> None:
    order = load_order(directory)
    if job_id not in order:
        return
    index = order.index(job_id)
    target = max(0, min(len(order) - 1, index + offset))
    order.insert(target, order.pop(index))
    save_order(order, directory)


def sort_by_score(scores: dict[int, int], directory=None) -> None:
    """Reset the saved order to highest score first."""
    order = load_order(directory)
    save_order(sorted(order, key=lambda job_id: -scores.get(job_id, 0)), directory)


def move_to_top(job_ids: list[int], directory=None) -> None:
    order = load_order(directory)
    chosen = [job_id for job_id in order if job_id in set(job_ids)]
    save_order(chosen + [job_id for job_id in order if job_id not in set(job_ids)], directory)


def queue_command(job_ids: list[int], data_dir: str | Path | None = None) -> str:
    prefix = "application-autopilot"
    if data_dir:
        prefix += f" --data-dir {shlex.quote(str(data_dir))}"
    return f"{prefix} apply queue " + " ".join(str(int(job_id)) for job_id in job_ids)


# ------------------------------------------------------------------ direct application links
LINKS_FILE = "application_links.json"


def load_links(directory=None) -> dict[int, str]:
    value = load_json(LINKS_FILE, {}, directory)
    links = value.get("links", {}) if isinstance(value, dict) else {}
    result: dict[int, str] = {}
    for key, url in links.items():
        try:
            result[int(key)] = str(url)
        except (TypeError, ValueError):
            continue
    return result


def link_for(job_id: int, directory=None) -> str:
    return load_links(directory).get(int(job_id), "")


def validate_link(url: str) -> str:
    """A public https address, or ValueError with a plain explanation."""
    from urllib.parse import urlsplit

    url = str(url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or "." not in parts.hostname or parts.username or parts.password:
        raise ValueError("Paste the full https:// address of the company's application page.")
    return url


def save_link(job_id: int, url: str, directory=None) -> str:
    """Store (or with an empty url, remove) the direct application page for a role."""
    links = load_links(directory)
    if str(url or "").strip():
        links[int(job_id)] = validate_link(url)
    else:
        links.pop(int(job_id), None)
    save_json(LINKS_FILE, {"links": {str(key): value for key, value in links.items()}}, directory)
    return links.get(int(job_id), "")
