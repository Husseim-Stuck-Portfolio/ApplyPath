"""Stars and interview markers for roles (private, local).

* **Star** a role you are very excited about: it gets a ⭐, a light orange card and
  always sorts to the top of every list (then by review-priority score).
* **Interview**: mark that an interview is coming, even when the date is not known
  yet ("date to be confirmed"). Several rounds per role are fine. Dated rounds feed
  the interview calendar, the .ics export, reminders and the thank-you follow-ups.

Stored in ``role_marks.json`` in the private data folder; nothing is synced.
"""

from __future__ import annotations

import copy
import re
import uuid
from datetime import date, datetime, timedelta, timezone

from application_autopilot.private_store import data_dir, load_json, save_json

MARKS_FILE = "role_marks.json"
INTERVIEW_STAGES = ("Recruiter screen", "Hiring manager", "Technical / case", "Take-home task", "Team / culture", "Final", "Other")
INTERVIEW_FORMATS = ("Video call", "Phone", "On-site", "Not known yet")
INTERVIEW_OUTCOMES = ("", "Waiting", "Passed · next round", "Offer", "Rejected", "Withdrew")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


_CACHE: dict[str, tuple[tuple[int, int, int], dict]] = {}


def load_marks(directory=None) -> dict[str, dict]:
    """All marks; cached on the file's modification time because every role card asks."""
    path = data_dir(directory) / MARKS_FILE
    try:
        info = path.stat()
        stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
    except OSError:
        stamp = (-1, -1, -1)
    cached = _CACHE.get(str(path))
    if cached and cached[0] == stamp:
        return copy.deepcopy(cached[1])
    value = load_json(MARKS_FILE, {}, directory)
    clean: dict[str, dict] = {}
    for key, item in value.items():
        if not isinstance(item, dict) or not str(key).isdigit():
            continue
        interviews = [entry for entry in item.get("interviews", []) if isinstance(entry, dict) and entry.get("id")]
        clean[str(int(key))] = {"starred": bool(item.get("starred")), "starred_at": str(item.get("starred_at") or ""), "interviews": interviews,
                                "company": str(item.get("company") or "")}
    _CACHE[str(path)] = (stamp, copy.deepcopy(clean))
    return clean


def _save(marks: dict[str, dict], directory=None) -> None:
    save_json(MARKS_FILE, {key: value for key, value in marks.items() if value.get("starred") or value.get("interviews")}, directory)


# ------------------------------------------------------------------ stars
def starred_ids(directory=None, marks: dict | None = None) -> set[int]:
    marks = load_marks(directory) if marks is None else marks
    return {int(key) for key, value in marks.items() if value.get("starred")}


def set_star(job_id: int, starred: bool, directory=None) -> bool:
    marks = load_marks(directory)
    entry = marks.setdefault(str(int(job_id)), {"starred": False, "starred_at": "", "interviews": []})
    entry["starred"] = bool(starred)
    entry["starred_at"] = _now() if starred else ""
    _save(marks, directory)
    return entry["starred"]


def toggle_star(job_id: int, directory=None) -> bool:
    return set_star(job_id, int(job_id) not in starred_ids(directory), directory)


def stars_first(jobs: list[dict], directory=None, starred: set[int] | None = None) -> list[dict]:
    """Starred roles first; otherwise keeps the incoming order (stable)."""
    starred = starred_ids(directory) if starred is None else starred
    return sorted(jobs, key=lambda job: 0 if int(job.get("id") or 0) in starred else 1)


# ------------------------------------------------------------------ interviews
def interviews_for(job_id: int, marks: dict | None = None, directory=None) -> list[dict]:
    marks = load_marks(directory) if marks is None else marks
    return list((marks.get(str(int(job_id))) or {}).get("interviews", []))


def add_interview(job_id: int, *, on: str = "", at: str = "", stage: str = "", format: str = "", with_whom: str = "",
                  note: str = "", done: bool = False, questions: str = "", feedback: str = "", rating: int = 0, company: str = "", directory=None,
                  rx_id: str = "") -> dict:
    """Record an expected, scheduled or past interview. ``on`` may be empty: the date is not known yet.

    ``rx_id`` links it to an interview in Reactive Resume (synced from the phone app), so a later sync updates it instead of adding it twice.
    """
    if on and _day(on) is None:
        raise ValueError("The interview date must be YYYY-MM-DD, or leave it empty when it is not known yet.")
    marks = load_marks(directory)
    entry = marks.setdefault(str(int(job_id)), {"starred": False, "starred_at": "", "interviews": []})
    if company:
        entry["company"] = str(company)[:160]
    interview = {
        "id": uuid.uuid4().hex[:10], "date": str(on or "")[:10], "time": str(at or "")[:5],
        "stage": stage if stage in INTERVIEW_STAGES else (stage[:60] or "Other"), "format": format if format in INTERVIEW_FORMATS else "Not known yet",
        "with": " ".join(str(with_whom or "").split())[:160], "note": str(note or "").strip()[:1500],
        "questions": str(questions or "").strip()[:4000], "feedback": str(feedback or "").strip()[:1500], "rating": max(0, min(5, int(rating or 0))),
        "outcome": "", "done": bool(done), "created_at": _now(), "updated_at": _now(),
    }
    if rx_id:
        interview["rx_id"] = str(rx_id)[:80]
    entry["interviews"].append(interview)
    _save(marks, directory)
    return interview


def update_interview(job_id: int, interview_id: str, directory=None, **changes) -> dict:
    marks = load_marks(directory)
    items = (marks.get(str(int(job_id))) or {}).get("interviews", [])
    target = next((item for item in items if item.get("id") == interview_id), None)
    if target is None:
        raise ValueError("That interview no longer exists.")
    if "date" in changes and changes["date"] and _day(changes["date"]) is None:
        raise ValueError("The interview date must be YYYY-MM-DD.")
    allowed = {"date", "time", "stage", "format", "with", "note", "outcome", "done", "questions", "feedback", "rating", "rx_id"}
    target.update({key: value for key, value in changes.items() if key in allowed})
    target["updated_at"] = _now()
    _save(marks, directory)
    return target


def log_past_interviews(job_id: int, count: int, *, dates: list[str] | None = None, with_whom: str = "", stage: str = "Other",
                        note: str = "", company: str = "", directory=None) -> list[dict]:
    """Record interviews that already happened (e.g. "3 interviews with Anna and the team"). Dates are optional, one per round."""
    count = max(1, min(15, int(count)))
    dates = [str(item).strip()[:10] for item in (dates or []) if str(item).strip()]
    for item in dates:
        if _day(item) is None:
            raise ValueError(f"“{item}” is not a date (YYYY-MM-DD).")
    people = [part.strip() for part in re.split(r"[;,\n]| and | und ", with_whom or "") if part.strip()]
    created = []
    for index in range(count):
        created.append(add_interview(job_id, on=dates[index] if index < len(dates) else "", stage=stage,
                                     with_whom=people[index] if len(people) == count else ", ".join(people), note=note, done=True,
                                     company=company, directory=directory))
    return created


def held_interviews(rounds: list[dict], today: date | None = None) -> list[dict]:
    """The rounds that took place: marked done, with an outcome, or dated today or earlier."""
    today = today or date.today()
    return [item for item in rounds
            if item.get("done") or item.get("outcome") or ((_day(item.get("date")) or today + timedelta(days=1)) <= today)]


def set_interviews_had(job_id: int, count: int, *, on: str = "", company: str = "", directory=None) -> int:
    """The quick "interviews you had" count on a role card. A higher count adds rounds that took place (dated ``on``,
    or undated); a lower count removes only rounds added this way, never ones you described. Returns the new count."""
    count = max(0, min(30, int(count)))
    held = held_interviews(interviews_for(job_id, directory=directory))
    if count > len(held):
        created = log_past_interviews(job_id, count - len(held), dates=[on] * (count - len(held)) if on else None,
                                      note="Added with the interview count", company=company, directory=directory)
        marks = load_marks(directory)
        ids = {item["id"] for item in created}
        for item in marks[str(int(job_id))]["interviews"]:
            if item["id"] in ids:
                item["quick"] = True
        _save(marks, directory)
    elif count < len(held):
        quick = [item for item in held if item.get("quick")]
        for item in sorted(quick, key=lambda entry: entry.get("created_at", ""), reverse=True)[:len(held) - count]:
            remove_interview(job_id, item["id"], directory)
    return len(held_interviews(interviews_for(job_id, directory=directory)))


_COMPANY_NOISE = re.compile(r"\b(gmbh|ag|se|kg|co|inc|ltd|llc|plc|bv|sarl|s\.a\.|ug|haftungsbeschränkt|group|holding|germany|deutschland)\b\.?", re.I)


def company_key(company: object) -> str:
    """"Acme GmbH" and "ACME Group" count as one company."""
    text = _COMPANY_NOISE.sub(" ", str(company or "").casefold())
    return " ".join(re.sub(r"[^a-z0-9äöüß ]+", " ", text).split())


def rejected_after_interview(job: dict, marks: dict) -> bool:
    rounds = (marks.get(str(job.get("id"))) or {}).get("interviews", [])
    return bool(rounds) and (str(job.get("status") or "") == "rejected" or any(item.get("outcome") == "Rejected" for item in rounds))


def interview_history(jobs: list[dict], marks: dict | None = None, today: date | None = None) -> list[dict]:
    """One row per company you interviewed with (or have an interview coming), newest first."""
    marks = load_marks() if marks is None else marks
    today = today or date.today()
    by_id = {int(job.get("id") or 0): job for job in jobs}
    companies: dict[str, dict] = {}
    for key, value in marks.items():
        job = by_id.get(int(key))
        rounds = value.get("interviews", [])
        if job is None or not rounds:
            continue
        company = companies.setdefault(company_key(job.get("company")) or f"job-{key}", {
            "company": str(job.get("company") or "Company not listed"), "roles": [], "job_ids": [], "rounds": 0, "done": 0, "upcoming": 0,
            "dates": [], "people": [], "outcomes": [], "rejected_after_interview": False, "offer": False, "starred": False,
        })
        company["roles"].append(str(job.get("title") or ""))
        company["job_ids"].append(int(key))
        company["starred"] = company["starred"] or bool(value.get("starred"))
        company["rejected_after_interview"] = company["rejected_after_interview"] or rejected_after_interview(job, marks)
        company["offer"] = company["offer"] or str(job.get("status") or "") == "offer" or any(item.get("outcome") == "Offer" for item in rounds)
        for item in rounds:
            company["rounds"] += 1
            day = _day(item.get("date"))
            happened = bool(item.get("done") or item.get("outcome") or (day and day < today))
            company["done"] += happened
            company["upcoming"] += not happened
            if day:
                company["dates"].append(day.isoformat())
            company["people"] += [person.strip() for person in re.split(r"[;,]", item.get("with") or "") if person.strip()]
            if item.get("outcome"):
                company["outcomes"].append(item["outcome"])
    rows = []
    for company in companies.values():
        company["dates"] = sorted(set(company["dates"]))
        company["people"] = list(dict.fromkeys(company["people"]))
        company["last_date"] = company["dates"][-1] if company["dates"] else ""
        company["status"] = ("Offer" if company["offer"] else "Rejected after interview" if company["rejected_after_interview"]
                             else "Upcoming" if company["upcoming"] else company["outcomes"][-1] if company["outcomes"] else "Waiting")
        rows.append(company)
    rows.sort(key=lambda row: (row["last_date"] or "0000"), reverse=True)
    return rows


def interview_stats(history: list[dict]) -> dict:
    companies = len(history)
    rounds = sum(row["rounds"] for row in history)
    done = sum(row["done"] for row in history)
    return {"companies": companies, "rounds": rounds, "done": done, "upcoming": sum(row["upcoming"] for row in history),
            "roles": sum(len(row["roles"]) for row in history), "offers": sum(row["offer"] for row in history),
            "rejected_after_interview": sum(row["rejected_after_interview"] for row in history),
            "average_rounds": round(done / companies, 1) if companies else 0}


def interviewed_before(company: str, marks: dict, exclude_job_id: int | None = None) -> list[dict]:
    """Rounds at the same company on other roles, from the company name saved with each interview (no job list needed)."""
    key = company_key(company)
    if not key:
        return []
    rounds = []
    for job_id, value in marks.items():
        if int(job_id) == exclude_job_id or company_key(value.get("company")) != key:
            continue
        rounds += [{**item, "job_id": int(job_id)} for item in value.get("interviews", [])]
    return sorted(rounds, key=lambda item: item.get("date") or "9999")


def company_history(company: str, jobs: list[dict], marks: dict | None = None, exclude_job_id: int | None = None) -> list[dict]:
    """Every interview round you had at this company (any role), oldest first."""
    marks = load_marks() if marks is None else marks
    key = company_key(company)
    if not key:
        return []
    rounds = []
    for job in jobs:
        if company_key(job.get("company")) != key or int(job.get("id") or 0) == exclude_job_id:
            continue
        for item in (marks.get(str(job.get("id"))) or {}).get("interviews", []):
            rounds.append({**item, "job_id": int(job["id"]), "title": str(job.get("title") or "")})
    return sorted(rounds, key=lambda item: item.get("date") or "9999")


def remove_interview(job_id: int, interview_id: str, directory=None) -> None:
    marks = load_marks(directory)
    entry = marks.get(str(int(job_id)))
    if not entry:
        return
    entry["interviews"] = [item for item in entry.get("interviews", []) if item.get("id") != interview_id]
    _save(marks, directory)


def interview_state(item: dict, today: date | None = None) -> tuple[str, str]:
    """(label, tone) for one interview."""
    today = today or date.today()
    if item.get("outcome") in {"Rejected", "Withdrew"}:
        return item["outcome"], "grey"
    if item.get("done") or item.get("outcome"):
        return "Done" + (f" · {item['outcome']}" if item.get("outcome") else ""), "green"
    day = _day(item.get("date"))
    if day is None:
        return "Date to be confirmed", "yellow"
    delta = (day - today).days
    if delta < 0:
        return f"Was on {day.isoformat()} · record how it went", "red"
    if delta == 0:
        return "Today" + (f" {item['time']}" if item.get("time") else ""), "violet"
    if delta == 1:
        return "Tomorrow" + (f" {item['time']}" if item.get("time") else ""), "violet"
    return f"In {delta} days · {day.strftime('%a %d %b')}", "blue"


def open_interview(job_id: int, marks: dict | None = None) -> dict | None:
    """The next interview that is not done (dated ones first)."""
    items = [item for item in interviews_for(job_id, marks) if not item.get("done") and not item.get("outcome")]
    items.sort(key=lambda item: (item.get("date") == "", item.get("date") or "", item.get("time") or ""))
    return items[0] if items else None


def interview_rows(jobs: list[dict], marks: dict | None = None, today: date | None = None) -> list[dict]:
    """One row per recorded interview with its role, sorted: overdue → upcoming by date → date unknown → done."""
    marks = load_marks() if marks is None else marks
    today = today or date.today()
    by_id = {int(job.get("id") or 0): job for job in jobs}
    rows = []
    for key, value in marks.items():
        job = by_id.get(int(key))
        if job is None:
            continue
        for item in value.get("interviews", []):
            label, tone = interview_state(item, today)
            day = _day(item.get("date"))
            open_ = not item.get("done") and not item.get("outcome")
            group = 0 if open_ and day and day < today else 1 if open_ and day else 2 if open_ else 3
            rows.append({**item, "job_id": int(key), "title": str(job.get("title") or ""), "company": str(job.get("company") or ""),
                         "state": label, "tone": tone, "open": open_, "group": group, "starred": bool(value.get("starred"))})
    rows.sort(key=lambda row: (row["group"], row.get("date") or "9999", row.get("time") or "", not row["starred"]))
    return rows


def needs_thank_you(rows: list[dict], log: dict[str, list[dict]], today: date | None = None) -> list[dict]:
    """Interviews that took place in the last 7 days with no thank-you recorded after them."""
    today = today or date.today()
    due = []
    for row in rows:
        day = _day(row.get("date"))
        if not day or day > today or (today - day).days > 7:
            continue
        sent = [_day(item.get("sent_on")) for item in log.get(str(row["job_id"]), []) if item.get("kind") == "thank_you"]
        if not any(value and value >= day for value in sent):
            due.append(row)
    return due


def _ics_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_calendar(rows: list[dict]) -> str:
    """An .ics file with every dated, open interview (60 minutes when a time is known, else all day)."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Hirondesk//Interviews//EN", "CALSCALE:GREGORIAN"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for row in rows:
        day = _day(row.get("date"))
        if not day or not row.get("open"):
            continue
        summary = f"Interview · {row['company']} · {row['title']}" + (f" ({row['stage']})" if row.get("stage") else "")
        lines += ["BEGIN:VEVENT", f"UID:{row['id']}-{row['job_id']}@application-autopilot", f"DTSTAMP:{stamp}"]
        if row.get("time") and len(row["time"]) == 5:
            start = datetime.combine(day, datetime.strptime(row["time"], "%H:%M").time())
            lines += [f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}", f"DTEND:{(start + timedelta(hours=1)).strftime('%Y%m%dT%H%M%S')}"]
        else:
            lines += [f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}"]
        description = " · ".join(part for part in (row.get("format"), f"with {row['with']}" if row.get("with") else "", row.get("note")) if part)
        lines += [f"SUMMARY:{_ics_escape(summary)}", f"DESCRIPTION:{_ics_escape(description)}",
                  "BEGIN:VALARM", "TRIGGER:-PT60M", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_escape(summary)}", "END:VALARM", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
