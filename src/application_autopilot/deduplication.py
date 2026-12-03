from __future__ import annotations

import re
import unicodedata
from datetime import date


_GENDER_MARKERS = re.compile(
    r"\b(?:all genders|m\s*/\s*w\s*/\s*d|w\s*/\s*m\s*/\s*d|m\s*/\s*f\s*/\s*x|f\s*/\s*m\s*/\s*d|m\s*/\s*w\s*/\s*x)\b",
    re.I,
)
_LEGAL_SUFFIXES = {"ag", "co", "gmbh", "kg", "llc", "ltd", "limited", "inc", "incorporated", "corp", "corporation", "plc", "se", "bv"}


def normalized_identity(value: str, *, company: bool = False) -> str:
    text = _GENDER_MARKERS.sub(" ", str(value or ""))
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    tokens = re.findall(r"[a-z0-9]+", text.casefold())
    if company:
        while tokens and tokens[-1] in _LEGAL_SUFFIXES:
            tokens.pop()
    return " ".join(tokens)


def role_group_key(job: dict) -> tuple[str, str]:
    return (
        normalized_identity(str(job.get("company") or job.get("company_name") or ""), company=True),
        normalized_identity(str(job.get("title") or "")),
    )


def normalized_location(value: str) -> str:
    tokens = normalized_identity(value).split()
    ignored = {"germany", "deutschland", "de", "remote", "hybrid"}
    cleaned: list[str] = []
    for token in tokens:
        if token in ignored or (cleaned and cleaned[-1] == token):
            continue
        cleaned.append(token)
    return " ".join(cleaned)


def same_role(left: dict, right: dict) -> bool:
    left_company, left_title = role_group_key(left)
    right_company, right_title = role_group_key(right)
    if not left_company or not left_title or left_company != right_company or left_title != right_title:
        return False
    left_location = normalized_location(str(left.get("location") or ""))
    right_location = normalized_location(str(right.get("location") or ""))
    return not left_location or not right_location or left_location == right_location


def add_months(value: date, months: int = 6) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    last_day = (date(year + (month == 12), 1 if month == 12 else month + 1, 1) - date.resolution).day
    return date(year, month, min(value.day, last_day))
