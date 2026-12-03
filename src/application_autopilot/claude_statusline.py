"""Claude Code status-line bridge.

Configured (only after the user clicks "Connect" in the dashboard) as Claude
Code's ``statusLine`` command. Claude Code pipes session JSON to stdin; this
script saves only the ``rate_limits`` windows and model name to the private
data folder and prints a short status line. With ``--chain CMD`` the user's
previous status-line command still runs and its output is shown instead.

It must stay fast and must never fail loudly, so every error is swallowed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime


def _line(payload: dict) -> str:
    model = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    parts = [f"[{model.get('display_name') or 'Claude'}]"]
    limits = payload.get("rate_limits") if isinstance(payload.get("rate_limits"), dict) else {}
    for name, label in (("five_hour", "session"), ("seven_day", "week")):
        window = limits.get(name) if isinstance(limits.get(name), dict) else None
        if not window or window.get("used_percentage") is None:
            continue
        text = f"{label} {round(float(window['used_percentage']))}%"
        if window.get("resets_at"):
            reset = datetime.fromtimestamp(float(window["resets_at"]))
            text += f" ↻{reset.strftime('%H:%M') if name == 'five_hour' else reset.strftime('%a %H:%M')}"
        parts.append(text)
    return " · ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--chain", default="")
    args, _ = parser.parse_known_args(argv)
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    try:
        from application_autopilot.claude_usage import write_rate_limits

        write_rate_limits(payload, args.data_dir or None)
    except Exception:
        pass
    if args.chain:
        try:
            completed = subprocess.run(args.chain, shell=True, input=raw, capture_output=True, text=True, timeout=10, check=False)
            sys.stdout.write(completed.stdout)
            return 0
        except Exception:
            pass
    try:
        print(_line(payload if isinstance(payload, dict) else {}))
    except Exception:
        print("[Claude]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
