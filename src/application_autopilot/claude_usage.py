"""Claude usage tracking for the dashboard header.

Three local sources, no credentials and no network:

1. **Exact plan limits (opt-in).** Claude Code passes ``rate_limits.five_hour``
   and ``rate_limits.seven_day`` (``used_percentage`` 0–100, ``resets_at`` epoch
   seconds) to a configured status-line command for Pro/Max subscribers. The
   tiny bridge in ``claude_statusline.py`` stores the latest values in
   ``claude_rate_limits.json``. They refresh whenever an interactive Claude
   Code session updates its status line.
2. **Interactive Claude Code transcripts** (``~/.claude/projects/**/*.jsonl``):
   token usage per assistant message, used for "today" and for an estimate of
   the current 5-hour window when exact limits are unavailable.
3. **Autopilot's own headless calls** (``claude -p`` runs with session
   persistence off, so they are not in transcripts). Each call's usage
   envelope is appended to ``claude_calls.jsonl``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

RATE_LIMIT_FILE = "claude_rate_limits.json"
CALL_LOG_FILE = "claude_calls.jsonl"
SESSION_HOURS = 5
LIMIT_PATTERN = re.compile(r"(usage limit|rate limit|limit reached|hit your limit|out of (?:extra )?usage|5-hour limit|weekly limit)", re.IGNORECASE)
RESET_PATTERN = re.compile(r"resets?\s+(?:at\s+|on\s+)?([0-9]{1,2}(?::[0-9]{2})?\s*(?:am|pm)?(?:\s*\([^)]{1,40}\))?|[A-Z][a-z]{2,8}\s+[0-9]{1,2}(?:,?\s*[0-9]{1,2}(?::[0-9]{2})?\s*(?:am|pm)?)?)", re.IGNORECASE)


def _data_dir(directory=None) -> Path:
    if directory:
        return Path(directory).expanduser()
    configured = os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR")
    return Path(configured).expanduser() if configured else Path.cwd() / ".application-autopilot"


def _append_private(path: Path, line: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
        stream.write(line + "\n")


def limit_details(text: str) -> dict | None:
    """Recognise a plan-limit message and pull out its reset wording."""
    if not text or not LIMIT_PATTERN.search(text):
        return None
    reset = RESET_PATTERN.search(text)
    return {"message": " ".join(text.split())[:300], "resets_text": reset.group(1).strip() if reset else ""}


def record_call(operation: str, envelope: dict | None = None, *, ok: bool = True, error: str = "", directory=None) -> dict:
    envelope = envelope if isinstance(envelope, dict) else {}
    usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    entry = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "operation": operation[:80],
        "ok": bool(ok),
        "model": str(envelope.get("model") or ""),
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
        "cache_creation_input_tokens": int(usage.get("cache_creation_input_tokens") or 0),
        "cache_read_input_tokens": int(usage.get("cache_read_input_tokens") or 0),
        "cost_usd": float(envelope.get("total_cost_usd") or 0.0),
        "duration_ms": int(envelope.get("duration_ms") or 0),
        "turns": int(envelope.get("num_turns") or 0),
    }
    text = error or (str(envelope.get("result") or "") if envelope.get("is_error") else "")
    limit = limit_details(text)
    if error:
        entry["error"] = " ".join(error.split())[:300]
    if limit:
        entry["limit"] = limit
    try:
        _append_private(_data_dir(directory) / CALL_LOG_FILE, json.dumps(entry, ensure_ascii=False))
    except OSError:
        pass
    return entry


def load_calls(since: datetime, directory=None) -> list[dict]:
    path = _data_dir(directory) / CALL_LOG_FILE
    rows = []
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                    stamp = datetime.fromisoformat(str(item["at"]))
                except (ValueError, KeyError, json.JSONDecodeError):
                    continue
                if stamp >= since:
                    item["_at"] = stamp
                    rows.append(item)
    except OSError:
        return []
    return rows


def claude_config_dirs() -> list[Path]:
    candidates: list[Path] = []
    configured = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if configured:
        candidates.extend(Path(part).expanduser() for part in configured.split(",") if part.strip())
    candidates.extend([Path.home() / ".claude", Path.home() / ".config" / "claude"])
    result = []
    for path in candidates:
        if path.is_dir() and path not in result:
            result.append(path)
    return result


def transcript_usage(since: datetime, roots: list[Path] | None = None) -> list[dict]:
    """Token usage of assistant messages in Claude Code transcripts since ``since`` (UTC)."""
    roots = claude_config_dirs() if roots is None else roots
    cutoff = since.timestamp() - 3600
    seen: set[tuple] = set()
    rows: list[dict] = []
    for root in roots:
        projects = root / "projects"
        if not projects.is_dir():
            continue
        for path in projects.rglob("*.jsonl"):
            try:
                if path.stat().st_mtime < cutoff:
                    continue
                stream = path.open(encoding="utf-8", errors="replace")
            except OSError:
                continue
            with stream:
                for line in stream:
                    if '"usage"' not in line or '"assistant"' not in line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    message = item.get("message") if isinstance(item.get("message"), dict) else {}
                    usage = message.get("usage") if isinstance(message.get("usage"), dict) else None
                    if item.get("type") != "assistant" or not usage:
                        continue
                    try:
                        stamp = datetime.fromisoformat(str(item.get("timestamp")).replace("Z", "+00:00"))
                    except ValueError:
                        continue
                    if stamp.tzinfo is None:
                        stamp = stamp.replace(tzinfo=timezone.utc)
                    if stamp < since:
                        continue
                    key = (message.get("id"), item.get("requestId"))
                    if key != (None, None):
                        if key in seen:
                            continue
                        seen.add(key)
                    rows.append({
                        "_at": stamp,
                        "model": str(message.get("model") or ""),
                        "input_tokens": int(usage.get("input_tokens") or 0),
                        "output_tokens": int(usage.get("output_tokens") or 0),
                        "cache_creation_input_tokens": int(usage.get("cache_creation_input_tokens") or 0),
                        "cache_read_input_tokens": int(usage.get("cache_read_input_tokens") or 0),
                        "source": "claude_code",
                    })
    return rows


def _total(row: dict) -> int:
    return sum(int(row.get(key) or 0) for key in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))


# Raw token counts are dominated by cheap cache re-reads. For percentages we weight
# token types by their relative compute cost (the same ratios as API list prices),
# which tracks plan limits far better than the raw sum.
USAGE_WEIGHTS = {"input_tokens": 1.0, "output_tokens": 5.0, "cache_creation_input_tokens": 1.25, "cache_read_input_tokens": 0.1}


def _weighted(row: dict) -> float:
    return sum(float(row.get(key) or 0) * weight for key, weight in USAGE_WEIGHTS.items())


def session_blocks(rows: list[dict], hours: int = SESSION_HOURS) -> list[dict]:
    """Group usage into 5-hour windows the way Claude's session limit counts them:
    a window starts at the hour of the first request and lasts five hours."""
    blocks: list[dict] = []
    current = None
    for row in sorted(rows, key=lambda item: item["_at"]):
        stamp = row["_at"]
        if current is None or stamp >= current["end"]:
            start = stamp.replace(minute=0, second=0, microsecond=0)
            current = {"start": start, "end": start + timedelta(hours=hours), "tokens": 0, "weighted": 0.0, "requests": 0}
            blocks.append(current)
        current["tokens"] += _total(row)
        current["weighted"] += _weighted(row)
        current["requests"] += 1
    return blocks


def read_rate_limits(directory=None) -> dict:
    try:
        return json.loads((_data_dir(directory) / RATE_LIMIT_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


RATE_HISTORY_FILE = "claude_rate_history.jsonl"


def _append_history(folder: Path, record: dict) -> None:
    """Keep a compact history of weekly readings so today's share of the week can be measured."""
    seven = record.get("seven_day") or {}
    if seven.get("used_percentage") is None:
        return
    path = folder / RATE_HISTORY_FILE
    entry = {"at": record["captured_at"], "pct": float(seven["used_percentage"]), "resets_at": seven.get("resets_at")}
    lines: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        last = json.loads(lines[-1]) if lines else {}
        if last.get("pct") == entry["pct"] and last.get("resets_at") == entry["resets_at"]:
            return
    except (OSError, json.JSONDecodeError):
        lines = []
    if len(lines) > 3000:
        _write_private(path, "\n".join(lines[-1500:]) + "\n")
    _append_private(path, json.dumps(entry))


def _write_private(path: Path, text: str) -> None:
    temp = path.with_suffix(".tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.replace(temp, path)


def weekly_points_today(day_start: datetime, directory=None) -> float | None:
    """Percentage points of the weekly limit used since ``day_start`` (local midnight for "today"), from status-line readings."""
    try:
        rows = [json.loads(line) for line in (_data_dir(directory) / RATE_HISTORY_FILE).read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, json.JSONDecodeError):
        return None
    start = day_start.timestamp()
    today = [row for row in rows if float(row.get("at") or 0) >= start]
    if not today:
        return None
    before = [row for row in rows if float(row.get("at") or 0) < start]
    previous = before[-1] if before else None
    points = 0.0
    for row in today:
        if previous and previous.get("resets_at") == row.get("resets_at"):
            points += max(0.0, float(row["pct"]) - float(previous["pct"]))
        elif previous is None:
            points += 0.0  # first reading ever: no baseline yet
        else:
            points += float(row["pct"])  # the weekly window reset in between
        previous = row
    return points


def write_rate_limits(payload: dict, directory=None) -> None:
    limits = payload.get("rate_limits") if isinstance(payload.get("rate_limits"), dict) else None
    if not limits:
        return
    model = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    record = {
        "captured_at": int(time.time()),
        "model": str(model.get("display_name") or model.get("id") or ""),
        **{name: {"used_percentage": window.get("used_percentage"), "resets_at": window.get("resets_at")}
           for name, window in limits.items() if isinstance(window, dict) and name in {"five_hour", "seven_day", "spend_limit"}},
    }
    folder = _data_dir(directory)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _append_history(folder, record)
    target = folder / RATE_LIMIT_FILE
    temp = target.with_suffix(".tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(record, stream)
    os.replace(temp, target)


def usage_summary(now: datetime | None = None, directory=None, roots: list[Path] | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    local_now = now.astimezone()
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    history_start = now - timedelta(days=29)
    transcripts = transcript_usage(history_start, roots)
    calls = [dict(row, source="autopilot") for row in load_calls(history_start, directory)]
    rows = transcripts + [row for row in calls if _total(row)]

    today_rows = [row for row in rows if row["_at"] >= day_start]
    today_calls = [row for row in calls if row["_at"] >= day_start]
    today_weighted = sum(_weighted(row) for row in today_rows)
    daily: dict[str, float] = {}
    for row in rows:
        key = row["_at"].astimezone().date().isoformat()
        daily[key] = daily.get(key, 0.0) + _weighted(row)
    today_key = local_now.date().isoformat()
    earlier_days = {key: value for key, value in daily.items() if key != today_key and value > 0}
    busiest_day = max(earlier_days.values(), default=0.0)
    weekly_points = weekly_points_today(day_start, directory)
    percent, basis = None, ""
    if weekly_points is not None:
        percent, basis = round(100 * weekly_points / (100 / 7)), "even_daily_share"
    elif busiest_day:
        percent, basis = round(100 * today_weighted / busiest_day), "busiest_day"
    four_weeks_start = (local_now - timedelta(days=27)).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    four_week_rows = [row for row in rows if row["_at"] >= four_weeks_start]
    four_week_weighted = sum(_weighted(row) for row in four_week_rows)
    four_week_points = weekly_points_today(four_weeks_start, directory)
    active_days = len({row["_at"].astimezone().date() for row in four_week_rows})
    if four_week_points is not None:
        four_weeks = {"percent": round(100 * four_week_points / 400), "basis": "weekly_limits", "points": four_week_points}
    elif busiest_day:
        four_weeks = {"percent": round(100 * four_week_weighted / (28 * max(busiest_day, today_weighted))), "basis": "busiest_day_pace"}
    else:
        four_weeks = {"percent": None, "basis": ""}
    four_weeks.update({"active_days": active_days, "tokens": sum(_total(row) for row in four_week_rows),
                       "requests": len(four_week_rows), "weighted": round(four_week_weighted)})
    today = {
        "percent": percent,
        "percent_basis": basis,
        "weekly_points": weekly_points,
        "weighted": round(today_weighted),
        "busiest_day_weighted": round(busiest_day),
        "days_of_history": len(earlier_days),
        "input_tokens": sum(int(row.get("input_tokens") or 0) for row in today_rows),
        "cache_creation_input_tokens": sum(int(row.get("cache_creation_input_tokens") or 0) for row in today_rows),
        "cache_read_input_tokens": sum(int(row.get("cache_read_input_tokens") or 0) for row in today_rows),
        "tokens": sum(_total(row) for row in today_rows),
        "output_tokens": sum(int(row.get("output_tokens") or 0) for row in today_rows),
        "requests": len([row for row in today_rows if row.get("source") == "claude_code"]) + len(today_calls),
        "autopilot_calls": len(today_calls),
        "autopilot_cost_usd": round(sum(float(row.get("cost_usd") or 0) for row in today_calls), 4),
    }

    blocks = session_blocks(rows)
    active = blocks[-1] if blocks and now < blocks[-1]["end"] else None
    previous_peak = max((block["weighted"] for block in blocks if block is not active), default=0)
    session = {"source": "none"}
    if active:
        session = {
            "source": "estimate",
            "tokens": active["tokens"],
            "requests": active["requests"],
            "start": active["start"].timestamp(),
            "resets_at": active["end"].timestamp(),
            "peak_tokens": previous_peak,
            "used_percentage": round(100 * active["weighted"] / previous_peak) if previous_peak else None,
        }

    limits = read_rate_limits(directory)
    weekly = None
    five = limits.get("five_hour") if isinstance(limits.get("five_hour"), dict) else None
    if five and five.get("resets_at"):
        resets_at = float(five["resets_at"])
        if resets_at > now.timestamp():
            session = {**session, "source": "claude_code", "used_percentage": five.get("used_percentage"), "resets_at": resets_at, "as_of": limits.get("captured_at")}
        else:
            session = {**session, "exact_window_reset": resets_at, "as_of": limits.get("captured_at")}
    seven = limits.get("seven_day") if isinstance(limits.get("seven_day"), dict) else None
    if seven and seven.get("resets_at") and float(seven["resets_at"]) > now.timestamp():
        weekly = {"used_percentage": seven.get("used_percentage"), "resets_at": float(seven["resets_at"]), "as_of": limits.get("captured_at")}

    limit_hit = None
    for row in reversed(calls):
        if row.get("limit") and row["_at"] >= now - timedelta(hours=SESSION_HOURS):
            limit_hit = {**row["limit"], "at": row["_at"].timestamp()}
            break
    return {
        "today": today,
        "four_weeks": four_weeks,
        "session": session,
        "weekly": weekly,
        "limit_hit": limit_hit,
        "bridge_connected": bool(limits),
        "transcripts_found": bool(claude_config_dirs()) if roots is None else bool(roots),
    }


# ----------------------------------------------------------------- status-line bridge setup
def settings_path() -> Path:
    configured = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    base = Path(configured.split(",")[0]).expanduser() if configured else Path.home() / ".claude"
    return base / "settings.json"


def bridge_command(python_executable: str, data_dir: str | Path) -> str:
    return f"{shlex.quote(str(python_executable))} -m application_autopilot.claude_statusline --data-dir {shlex.quote(str(data_dir))}"


def statusline_state(path: Path | None = None) -> dict:
    path = path or settings_path()
    try:
        settings = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        return {"path": str(path), "readable": False, "command": "", "ours": False}
    status = settings.get("statusLine") if isinstance(settings.get("statusLine"), dict) else {}
    command = str(status.get("command") or "")
    return {"path": str(path), "readable": True, "command": command, "ours": "application_autopilot.claude_statusline" in command}


def install_statusline(python_executable: str, data_dir: str | Path, *, keep_existing: bool = False, path: Path | None = None) -> str:
    """Add the bridge to Claude Code's settings.json after an explicit user click.

    Other settings are preserved and a timestamped backup is written. An existing
    status line is only replaced when ``keep_existing`` wraps it (it keeps showing).
    """
    path = path or settings_path()
    try:
        settings = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON; fix it before connecting.") from exc
    if not isinstance(settings, dict):
        raise ValueError(f"{path} does not contain a JSON object.")
    command = bridge_command(python_executable, data_dir)
    existing = settings.get("statusLine") if isinstance(settings.get("statusLine"), dict) else None
    existing_command = str(existing.get("command") or "") if existing else ""
    if existing_command and "application_autopilot.claude_statusline" in existing_command:
        return "Already connected."
    if existing_command:
        if not keep_existing:
            raise ValueError("Claude Code already has a status line. Choose the option that keeps it.")
        command += " --chain " + shlex.quote(existing_command)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        backup = path.with_name(f"settings.json.autopilot-backup-{datetime.now().strftime('%Y%m%dT%H%M%S')}")
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    new_status = dict(existing or {})
    new_status.update({"type": "command", "command": command})
    new_status.setdefault("padding", 0)
    settings["statusLine"] = new_status
    temp = path.with_suffix(".autopilot-tmp")
    temp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, path)
    return "Connected. Exact limits appear after your next message in an interactive Claude Code session."
