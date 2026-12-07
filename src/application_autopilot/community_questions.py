"""Share interview and application *questions* with the Hirondesk community, and get theirs.

Only question wording, language and category are ever sent: never answers, aliases,
employers, dates, links, notes or profile data (``community_contributions`` builds that
question-only payload and blocks e-mail addresses, phone numbers, paths and links).

The shared list lives in a Supabase project run by the Hirondesk creators. Users need no
account: the app uses the project's public (publishable) key, and the database only lets
that key *add* pending questions and *read* approved ones (see community/supabase_setup.sql).
A weekly GitHub Action copies approved questions into data/questions/public_seed.json, so
every new release ships them too; ``add_bundled_questions`` loads that file.

Nothing here runs by itself: the user presses Share or Get community questions.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from application_autopilot.community_contributions import build_question_contribution

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = PROJECT_ROOT / "data" / "community.json"
SEED_FILE = PROJECT_ROOT / "data" / "questions" / "public_seed.json"
TABLE = "community_questions"
TIMEOUT_SECONDS = 20
SLEEPING_MESSAGE = (
    "The community server is taking a break right now (free servers pause after a week without use, "
    "and the Hirondesk team wakes it up again). Nothing was lost: your questions are still on this computer. "
    "Please try again later."
)


class CommunityError(RuntimeError):
    pass


def configuration() -> tuple[str, str]:
    """Supabase URL and publishable key: from the environment, else data/community.json. ('', '') when not set up."""
    try:
        stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        stored = {}
    # APPLYPATH_* are the names from before the rename to Hirondesk; existing .env files keep working.
    url = (os.environ.get("HIRONDESK_COMMUNITY_URL") or os.environ.get("APPLYPATH_COMMUNITY_URL")
           or str(stored.get("supabase_url") or "")).strip().rstrip("/")
    key = (os.environ.get("HIRONDESK_COMMUNITY_KEY") or os.environ.get("APPLYPATH_COMMUNITY_KEY")
           or str(stored.get("publishable_key") or "")).strip()
    if url:
        parsed = urlsplit(url)
        local_test = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}  # a local Supabase for development
        if (parsed.scheme != "https" and not local_test) or not parsed.hostname or parsed.username or parsed.password:
            return "", ""
    return url, key


def is_configured() -> bool:
    url, key = configuration()
    return bool(url and key)


def _headers(key: str) -> dict[str, str]:
    headers = {"apikey": key, "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "Hirondesk"}
    if key.startswith("eyJ"):  # a legacy "anon" JWT also goes in Authorization; new sb_publishable_ keys do not
        headers["Authorization"] = "Bearer " + key
    return headers


def _request(method: str, path: str, body=None, extra_headers: dict | None = None) -> tuple[int, bytes]:
    url, key = configuration()
    if not (url and key):
        raise CommunityError("Community sharing is not set up in this copy of Hirondesk yet.")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(f"{url}/rest/v1/{path}", data=data, method=method, headers=_headers(key) | (extra_headers or {}))
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read(5_000_001)
    except HTTPError as exc:
        if exc.code in {502, 503, 504, 520, 521, 522, 523, 540, 544}:
            raise CommunityError(SLEEPING_MESSAGE) from None
        return exc.code, exc.read(10_000) if exc.fp else b""
    except (URLError, TimeoutError, OSError):
        raise CommunityError(SLEEPING_MESSAGE + " If your internet connection is off, connect and try again.") from None


def share_questions(entries: list[dict]) -> dict:
    """Send the selected questions (wording, language, category only). Returns counts."""
    payload = [question for start in range(0, len(entries), 50) for question in build_question_contribution(entries[start:start + 50])["questions"]]
    result = {"shared": 0, "already_known": 0}
    for question in payload:
        status, body = _request("POST", TABLE, {"text": question["text"], "language": question["language"], "category": question["category"]},
                                {"Prefer": "return=minimal"})
        if status in {200, 201, 204}:
            result["shared"] += 1
        elif status == 409:
            result["already_known"] += 1
        else:
            raise CommunityError(f"The community server refused the questions (HTTP {status}). Nothing personal was sent; try again later.")
    return result


def fetch_questions(limit: int = 2000) -> list[dict]:
    """Approved community questions (the database returns approved ones only)."""
    status, body = _request("GET", f"{TABLE}?select=id,text,language,category&status=eq.approved&order=id.asc&limit={int(limit)}")
    if status != 200:
        raise CommunityError(f"Could not read the community questions (HTTP {status}). Try again later.")
    try:
        rows = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CommunityError("The community server sent an unreadable answer. Try again later.") from None
    return [row for row in rows if isinstance(row, dict) and str(row.get("text") or "").strip()] if isinstance(rows, list) else []


def bundled_questions() -> list[dict]:
    try:
        payload = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = payload.get("questions", []) if isinstance(payload, dict) else []
    return [{"text": row.get("text"), "language": row.get("language"), "category": row.get("category")}
            for row in rows if isinstance(row, dict) and str(row.get("text") or "").strip()]


def add_to_library(questions: list[dict], data_dir=None) -> int:
    """Add community questions to the private library as unanswered questions. Returns how many were new."""
    from application_autopilot.application_answers import load_answer_catalog, save_pending_question

    known = {str(item.get("id")) for item in load_answer_catalog(data_dir)["answers"]}
    added = 0
    for row in questions:
        try:
            entry = save_pending_question(str(row["text"]), category=str(row.get("category") or "Other"), source="community",
                                          language=str(row.get("language") or ""), data_dir=data_dir)
        except (KeyError, ValueError):
            continue
        if entry.get("blocked"):
            continue
        if str(entry.get("id")) not in known:
            known.add(str(entry.get("id")))
            added += 1
    return added


CHECK_FILE = "community_check.json"
CHECK_EVERY_DAYS = 7


def new_questions(questions: list[dict], data_dir=None) -> list[dict]:
    """Community questions whose wording (in that language) is not in the private library yet."""
    from application_autopilot.application_answers import is_blocked_question, load_answer_catalog, normalize_answer_language, normalize_question

    catalog = load_answer_catalog(data_dir)
    known = set()
    for item in catalog["answers"]:
        language = normalize_answer_language(item.get("language"))
        for text in [item.get("question"), *(item.get("aliases") or [])]:
            known.add((normalize_question(text), language))
    return [row for row in questions
            if (normalize_question(row.get("text")), normalize_answer_language(row.get("language"))) not in known
            and not is_blocked_question(row.get("text"), catalog)]


def weekly_check(data_dir=None, force: bool = False) -> dict:
    """How many approved community questions are not in the library yet. Asks the server at most once a week
    (or when forced); otherwise returns the stored result. Never raises: errors are returned in the result."""
    from datetime import datetime, timedelta, timezone

    from application_autopilot.private_store import load_json, save_json

    stored = load_json(CHECK_FILE, {}, data_dir) or {}
    now = datetime.now(timezone.utc)
    try:
        last = datetime.fromisoformat(str(stored.get("checked_at") or ""))
    except ValueError:
        last = None
    if not is_configured():
        return {"configured": False, "new": 0, "checked_at": "", "error": ""}
    if not force and last and now - last < timedelta(days=CHECK_EVERY_DAYS):
        # the library may have changed since (questions added): keep the stored count, never above it
        return {"configured": True, "new": int(stored.get("new") or 0), "checked_at": stored["checked_at"], "error": ""}
    try:
        count = len(new_questions(fetch_questions(), data_dir))
    except CommunityError as exc:
        return {"configured": True, "new": int(stored.get("new") or 0), "checked_at": str(stored.get("checked_at") or ""), "error": str(exc)}
    result = {"checked_at": now.isoformat(timespec="seconds"), "new": count}
    save_json(CHECK_FILE, result, data_dir)
    return {"configured": True, **result, "error": ""}


def reset_check(data_dir=None) -> None:
    """After the community's questions were added: nothing is waiting until the next weekly check."""
    from datetime import datetime, timezone

    from application_autopilot.private_store import save_json

    save_json(CHECK_FILE, {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "new": 0}, data_dir)


def add_bundled_questions(data_dir=None) -> int:
    """Questions that ship with this release (data/questions/public_seed.json), added once per new question."""
    from application_autopilot.private_store import load_json, save_json

    seen = set(load_json("community_seed_seen.json", [], data_dir) or [])
    fresh = [row for row in bundled_questions() if f"{row['language']}|{row['text']}" not in seen]
    if not fresh:
        return 0
    added = add_to_library(fresh, data_dir)
    save_json("community_seed_seen.json", sorted(seen | {f"{row['language']}|{row['text']}" for row in fresh}), data_dir)
    return added
