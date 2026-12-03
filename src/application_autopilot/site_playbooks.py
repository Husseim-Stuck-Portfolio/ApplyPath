"""Learned, per-website playbooks for application obstacles.

When the browser helper meets a cookie banner, a sign-in wall, a CAPTCHA or an
unexpected dialog, it documents the event in ``site_events.jsonl``. When the
user chooses what to do and ticks "remember", the choice is stored in
``site_playbooks.json`` and applied automatically the next time on that site.

Safety limits that learning never overrides:
* buttons that submit or send an application are never clicked from a rule;
* buttons that accept terms, privacy policies or data-processing consent are
  never clicked from a rule (cookie banners are the only consent exception,
  and the default cookie choice is "only necessary");
* CAPTCHAs, passwords and one-time codes are always left to the user.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from application_autopilot.private_store import data_dir, load_json, save_json

PLAYBOOK_FILE = "site_playbooks.json"
EVENTS_FILE = "site_events.jsonl"
DEFAULTS = {"cookies": "reject", "login": "ask", "google_email": "", "browser": "chrome"}
COOKIE_CHOICES = ("reject", "accept", "ask")
LOGIN_CHOICES = ("google", "manual", "ask")
REJECT_PATTERN = re.compile(r"(reject|decline|deny|refuse|only (necessary|essential|required)|necessary only|essential only|use necessary|ablehnen|alle ablehnen|nur (notwendige|essenzielle|erforderliche)|verweigern|rechazar)", re.I)
ACCEPT_PATTERN = re.compile(r"(accept|agree|allow( all)?|got it|i understand|ok(ay)?\b|akzeptieren|zustimmen|alle (akzeptieren|zulassen)|einverstanden|verstanden|aceptar)", re.I)
SETTINGS_PATTERN = re.compile(r"(settings|preferences|customi[sz]e|manage|einstellungen|anpassen|details)", re.I)
SUBMIT_PATTERN = re.compile(r"(submit|send( application)?|apply|bewerbung (absenden|senden|abschicken)|absenden|jetzt bewerben|enviar|postular)", re.I)
LEGAL_PATTERN = re.compile(r"(terms|conditions|agb|nutzungsbedingungen|privacy policy|datenschutzerklärung|einwillig|consent to (the )?processing|data processing)", re.I)
STOP_WORDS = {"this", "that", "with", "your", "you", "and", "the", "for", "our", "are", "wir", "und", "die", "der", "das", "sie", "ihre", "ihr", "mit", "von", "auf", "für", "wird", "werden", "have", "will", "from"}


def site_key(url_or_host: str) -> str:
    host = urlsplit(url_or_host).hostname if "://" in url_or_host else url_or_host
    host = (host or "").casefold().strip(".")
    return host[4:] if host.startswith("www.") else host


def load_playbooks(directory=None) -> dict:
    value = load_json(PLAYBOOK_FILE, {}, directory)
    defaults = {**DEFAULTS, **(value.get("defaults") if isinstance(value.get("defaults"), dict) else {})}
    sites = value.get("sites") if isinstance(value.get("sites"), dict) else {}
    return {"defaults": defaults, "sites": sites}


def save_playbooks(playbooks: dict, directory=None) -> None:
    save_json(PLAYBOOK_FILE, {"defaults": playbooks.get("defaults", DEFAULTS), "sites": playbooks.get("sites", {})}, directory)


def site_rules(host: str, directory=None) -> dict:
    playbooks = load_playbooks(directory)
    rules = dict(playbooks["sites"].get(site_key(host), {}))
    rules.setdefault("dialogs", [])
    return {"defaults": playbooks["defaults"], **rules}


def set_site_rule(host: str, kind: str, value: str, directory=None) -> None:
    if kind == "cookies" and value not in COOKIE_CHOICES:
        raise ValueError("Cookie rule must be reject, accept or ask.")
    if kind == "login" and value not in LOGIN_CHOICES:
        raise ValueError("Sign-in rule must be google, manual or ask.")
    playbooks = load_playbooks(directory)
    site = playbooks["sites"].setdefault(site_key(host), {})
    site[kind] = value
    site["updated_at"] = _now()
    save_playbooks(playbooks, directory)


def set_defaults(values: dict, directory=None) -> None:
    playbooks = load_playbooks(directory)
    for key in DEFAULTS:
        if key in values:
            playbooks["defaults"][key] = str(values[key]).strip()
    save_playbooks(playbooks, directory)


def forget_site(host: str, directory=None) -> None:
    playbooks = load_playbooks(directory)
    playbooks["sites"].pop(site_key(host), None)
    save_playbooks(playbooks, directory)


def signature(text: str) -> list[str]:
    words = [word for word in re.findall(r"[a-zäöüß]{4,}", text.casefold()) if word not in STOP_WORDS]
    return sorted(dict.fromkeys(words))[:20]


def clickable_from_rule(label: str, *, cookie_context: bool = False) -> bool:
    """Labels that may be clicked automatically from a remembered rule."""
    if SUBMIT_PATTERN.search(label):
        return False
    if LEGAL_PATTERN.search(label) and not cookie_context:
        return False
    return True


def add_dialog_rule(host: str, text: str, button: str, directory=None) -> bool:
    if not clickable_from_rule(button):
        return False
    playbooks = load_playbooks(directory)
    site = playbooks["sites"].setdefault(site_key(host), {})
    rules = [rule for rule in site.get("dialogs", []) if rule.get("button") != button or set(rule.get("signature", [])) != set(signature(text))]
    rules.append({"signature": signature(text), "button": button[:120], "learned_at": _now()})
    site["dialogs"] = rules[-20:]
    site["updated_at"] = _now()
    save_playbooks(playbooks, directory)
    return True


def match_dialog_rule(host: str, text: str, buttons: list[str], directory=None) -> str | None:
    words = set(signature(text))
    for rule in reversed(site_rules(host, directory).get("dialogs", [])):
        stored = set(rule.get("signature", []))
        if not stored or rule.get("button") not in buttons:
            continue
        overlap = len(words & stored) / max(1, len(words | stored))
        if overlap >= 0.5 and clickable_from_rule(rule["button"]):
            return rule["button"]
    return None


def classify_cookie_button(label: str) -> str:
    if REJECT_PATTERN.search(label):
        return "reject"
    if SETTINGS_PATTERN.search(label):
        return "settings"
    if ACCEPT_PATTERN.search(label):
        return "accept"
    return "other"


def record_event(host: str, kind: str, detail: str = "", outcome: str = "", directory=None) -> None:
    """Document every eventuality so the user (and the helper) can learn from it."""
    folder = data_dir(directory)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = {"at": _now(), "site": site_key(host), "kind": kind, "detail": " ".join(str(detail).split())[:300], "outcome": outcome[:200]}
    path = folder / EVENTS_FILE
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    playbooks = load_playbooks(directory)
    site = playbooks["sites"].setdefault(site_key(host), {})
    site["events"] = int(site.get("events") or 0) + 1
    site["last_seen"] = entry["at"]
    seen = site.setdefault("seen", [])
    if kind not in seen:
        seen.append(kind)
    save_playbooks(playbooks, directory)


def recent_events(limit: int = 50, directory=None) -> list[dict]:
    try:
        lines = (data_dir(directory) / EVENTS_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in reversed(lines[-limit:]):
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
