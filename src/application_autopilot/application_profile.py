from __future__ import annotations

import json
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


PROFILE_SCHEMA_VERSION = 1
PROFILE_FIELDS = (
    ("full_name", "Full name"),
    ("first_name", "First name"),
    ("last_name", "Last name"),
    ("email", "Email"),
    ("phone", "Phone"),
    ("street_address", "Street address"),
    ("city", "City"),
    ("region", "State / region"),
    ("country", "Country"),
    ("postal_code", "Postal code"),
    ("linkedin_url", "LinkedIn profile URL"),
    ("portfolio_url", "Portfolio URL"),
    ("website_url", "Personal website URL"),
    ("github_url", "GitHub profile URL"),
)
URL_FIELDS = ("linkedin_url", "portfolio_url", "website_url", "github_url")
MAX_CUSTOM_FIELDS = 20


class ApplicationProfileError(ValueError):
    pass


def profile_path(data_dir: str | Path | None = None) -> Path:
    directory = Path(data_dir).expanduser() if data_dir else Path.cwd() / ".application-autopilot"
    return directory / "application_profile.json"


def _secure_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass


def load_application_profile(data_dir: str | Path | None = None) -> dict[str, str]:
    path = profile_path(data_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ApplicationProfileError("The local application profile could not be read. Run `apply profile setup` to repair it.") from None
    fields = data.get("fields") if isinstance(data, dict) else None
    if not isinstance(fields, dict):
        raise ApplicationProfileError("The local application profile has an unsupported format. Run `apply profile setup` to repair it.")
    return {
        key: value.strip()
        for key, value in fields.items()
        if key in {field for field, _ in PROFILE_FIELDS} and isinstance(value, str) and value.strip()
    }


def load_custom_contact_fields(data_dir: str | Path | None = None) -> list[dict[str, str]]:
    """Extra label/value pairs the user keeps for copy-paste. They are never auto-filled."""
    try:
        data = json.loads(profile_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = data.get("custom_fields") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [
        {"label": str(item.get("label") or "").strip()[:80], "value": str(item.get("value") or "").strip()[:500]}
        for item in items
        if isinstance(item, dict) and str(item.get("label") or "").strip() and str(item.get("value") or "").strip()
    ][:MAX_CUSTOM_FIELDS]


def save_application_profile(fields: dict[str, str], data_dir: str | Path | None = None, custom_fields: list[dict] | None = None) -> Path:
    """Save contact fields. ``custom_fields=None`` keeps the existing extra fields."""
    if custom_fields is None:
        custom_fields = load_custom_contact_fields(data_dir)
    clean_custom = []
    seen_labels: set[str] = set()
    for item in custom_fields:
        label = " ".join(str(item.get("label") or "").split())[:80]
        value = str(item.get("value") or "").strip()[:500]
        if not label and not value:
            continue
        if not label or not value:
            raise ApplicationProfileError("Every extra contact field needs both a label and a value.")
        if label.casefold() in seen_labels:
            raise ApplicationProfileError(f"The extra field “{label}” appears twice.")
        seen_labels.add(label.casefold())
        clean_custom.append({"label": label, "value": value})
    if len(clean_custom) > MAX_CUSTOM_FIELDS:
        raise ApplicationProfileError(f"Keep at most {MAX_CUSTOM_FIELDS} extra contact fields.")
    allowed = {field for field, _ in PROFILE_FIELDS}
    cleaned: dict[str, str] = {}
    for key, value in fields.items():
        if key not in allowed or not isinstance(value, str):
            continue
        value = value.strip()
        if value:
            cleaned[key] = value[:500]
    if "email" in cleaned and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", cleaned["email"]):
        raise ApplicationProfileError("The email address does not look valid; it was not saved.")
    for key in URL_FIELDS:
        value = cleaned.get(key)
        if value:
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise ApplicationProfileError(f"{key.replace('_', ' ').title()} must be an http or https URL without embedded credentials.")

    target = profile_path(data_dir)
    _secure_directory(target.parent)
    payload = {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "fields": cleaned,
        "custom_fields": clean_custom,
    }
    descriptor, temp_name = tempfile.mkstemp(prefix=".application-profile-", dir=target.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        target.chmod(0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return target
