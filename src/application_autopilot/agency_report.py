"""Exports from Reports & salary: CSV files of every record, and an activity report
for the Agentur für Arbeit / Jobcenter (proof of your own job search efforts).

The report starts with the overall picture (all applications so far), then the
chosen period: applications, rejections and interviews. It is written as PDF or
Word (.docx) without any extra library, so it works on every installation.
Nothing is sent anywhere: the files are only downloaded.
"""

from __future__ import annotations

import csv
import io
import zipfile
import zlib
from calendar import monthrange
from datetime import date, datetime, timedelta
from xml.sax.saxutils import escape as _xml

from application_autopilot.deduplication import normalized_location, role_group_key

APPLIED = {"submitted_verified", "submission_unknown"}
INTERVIEW_STATUSES = {"screening", "interview", "offer"}
RECENT_DAYS = 30  # applications of the last 30 days get their own shade
GHOST_DAYS = 30  # applied, still no reply after this many days: ghosted
REPLY_BUCKETS = ((7, "< 1"), (14, "1–2"), (28, "2–4"), (56, "4–8"), (None, "> 8"))  # days, label in weeks

TEXT = {
    "de": {
        "title": "Nachweis der Eigenbemühungen",
        "subtitle": "Bewerbungsaktivitäten für die Agentur für Arbeit",
        "name": "Name", "customer_number": "Kundennummer", "office": "Empfänger", "period": "Zeitraum", "created": "Erstellt am",
        "overall": "Gesamtübersicht seit Beginn der Suche",
        "overall_intro": "Alle in Hirondesk erfassten Bewerbungen seit Beginn der Stellensuche.",
        "summary": "Zusammenfassung des Zeitraums",
        "applications": "Bewerbungen im Zeitraum", "rejections": "Absagen im Zeitraum", "interviews": "Vorstellungsgespräche im Zeitraum",
        "metric": "Kennzahl", "count": "Anzahl",
        "m_applications": "Bewerbungen", "m_rejections": "Absagen", "m_interviews": "Vorstellungsgespräche / Interviews", "m_interview_roles": "Stellen mit Vorstellungsgespräch",
        "m_offers": "Angebote", "m_open": "Offen (noch keine Rückmeldung)", "m_companies": "Verschiedene Arbeitgeber",
        "none": "Keine Einträge in diesem Zeitraum.",
        "note": "Anmerkungen",
        "signature": "Ort, Datum und Unterschrift",
        "date_note": "Absagen und Gespräche sind mit dem Datum aufgeführt, an dem sie in Hirondesk eingetragen wurden.",
        "page": "Seite {page} von {pages}",
        "columns": {"date": "Datum", "company": "Arbeitgeber", "title": "Stelle", "location": "Ort", "channel": "Bewerbungsart",
                    "result": "Stand / Ergebnis", "link": "Link"},
        "results": {"submitted_verified": "Beworben, keine Rückmeldung", "submission_unknown": "Beworben, keine Rückmeldung",
                    "screening": "Telefoninterview", "interview": "Vorstellungsgespräch", "offer": "Angebot erhalten",
                    "rejected": "Absage", "not_interested": "Zurückgezogen", "closed": "Stelle besetzt / geschlossen"},
        "online": "Online",
        "figures": "Kennzahlen", "charts": "Verlauf und Ergebnisse",
        "f_applications": "Bewerbungen gesamt", "f_period": "Bewerbungen im Zeitraum", "f_companies": "Arbeitgeber",
        "f_per_week": "Bewerbungen pro Woche", "f_response": "Rückmeldequote", "f_interview": "Gesprächsquote",
        "f_since": "seit {start}", "f_response_note": "Absage, Gespräch oder Angebot", "f_interview_note": "inkl. Telefoninterviews",
        "chart_months": "Bewerbungen pro Monat (gesamte Suche)", "chart_outcomes": "Stand aller Bewerbungen",
        "chart_weeks": "Bewerbungen im Zeitraum pro Woche", "week": "KW",
        "f_ghosted": "Ohne Rückmeldung", "f_ghosted_note": "seit über 30 Tagen", "f_reply_days": "Tage bis zur Rückmeldung",
        "f_reply_note": "im Mittel (Median)", "f_interviews": "Gespräche gesamt", "f_interviews_note": "alle Runden, inkl. Telefoninterviews",
        "chart_sources": "Bewerbungen nach Quelle", "chart_interviews": "Vorstellungsgespräche pro Monat", "round": "Runde {number}",
        "m_interviews_held": "Vorstellungsgespräche geführt", "chart_reply": "Zeit bis zur Rückmeldung (Wochen)", "other": "Sonstige",
        "manual": "Direkt / manuell",
        "legend_recent": "in den letzten 30 Tagen beworben", "legend_rejected": "Absage", "legend_ghosted": "seit über 30 Tagen keine Rückmeldung",
        "outcomes": {"open": "Keine Rückmeldung", "rejected": "Absage", "interview": "Gespräch / Interview", "offer": "Angebot",
                     "withdrawn": "Zurückgezogen / besetzt"},
        "months": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"],
        "last_days": "Letzte {days} Tage ({start} bis {end})",
        "range": "{start} bis {end}",
    },
    "en": {
        "title": "Job search activity report",
        "subtitle": "Applications for the employment agency (Agentur für Arbeit)",
        "name": "Name", "customer_number": "Customer number", "office": "Recipient", "period": "Period", "created": "Created on",
        "overall": "Overall since the start of the search",
        "overall_intro": "All applications recorded in Hirondesk since the job search started.",
        "summary": "Summary of the period",
        "applications": "Applications in the period", "rejections": "Rejections in the period", "interviews": "Interviews in the period",
        "metric": "Metric", "count": "Count",
        "m_applications": "Applications", "m_rejections": "Rejections", "m_interviews": "Interviews (incl. phone screenings)", "m_interview_roles": "Roles with an interview",
        "m_offers": "Offers", "m_open": "Open (no reply yet)", "m_companies": "Different employers",
        "none": "No entries in this period.",
        "note": "Notes",
        "signature": "Place, date and signature",
        "date_note": "Rejections and interviews are listed with the date they were recorded in Hirondesk.",
        "page": "Page {page} of {pages}",
        "columns": {"date": "Date", "company": "Employer", "title": "Position", "location": "Location", "channel": "Application type",
                    "result": "Status / result", "link": "Link"},
        "results": {"submitted_verified": "Applied, no reply yet", "submission_unknown": "Applied, no reply yet",
                    "screening": "Phone interview", "interview": "Interview", "offer": "Offer received",
                    "rejected": "Rejected", "not_interested": "Withdrawn", "closed": "Position filled / closed"},
        "online": "Online",
        "figures": "Key figures", "charts": "Progress and outcomes",
        "f_applications": "Applications in total", "f_period": "Applications in the period", "f_companies": "Employers",
        "f_per_week": "Applications per week", "f_response": "Response rate", "f_interview": "Interview rate",
        "f_since": "since {start}", "f_response_note": "rejection, interview or offer", "f_interview_note": "incl. phone screenings",
        "chart_months": "Applications per month (whole search)", "chart_outcomes": "Where all applications stand",
        "chart_weeks": "Applications in the period per week", "week": "Wk",
        "f_ghosted": "Ghosted", "f_ghosted_note": "no reply for over 30 days", "f_reply_days": "Days to a reply",
        "f_reply_note": "typical (median)", "f_interviews": "Interviews in total", "f_interviews_note": "every round, incl. phone screenings",
        "chart_sources": "Applications by source", "chart_interviews": "Interviews per month", "round": "round {number}",
        "m_interviews_held": "Interviews held", "chart_reply": "Time to a reply (weeks)", "other": "Other",
        "manual": "Direct / manual",
        "legend_recent": "applied in the last 30 days", "legend_rejected": "rejected", "legend_ghosted": "no reply for over 30 days",
        "outcomes": {"open": "No reply yet", "rejected": "Rejected", "interview": "Interview", "offer": "Offer",
                     "withdrawn": "Withdrawn / filled"},
        "months": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
        "last_days": "Last {days} days ({start} to {end})",
        "range": "{start} to {end}",
    },
}
COLUMNS = ("date", "company", "title", "location", "channel", "result", "link")
DEFAULT_COLUMNS = ("date", "company", "title", "location", "channel", "result")
SECTIONS = ("overall", "summary", "figures", "charts", "applications", "rejections", "interviews")
MARKS = ("recent", "rejected", "ghosted")
MARK_FILLS = {"recent": "D6E6FA", "rejected": "F8D9D9"}  # light blue, light red; ghosted rows get a ghost
GHOST = "\U0001F47B"
COLUMN_WEIGHTS = {"date": 1.45, "company": 2.0, "title": 2.6, "location": 1.2, "channel": 1.6, "result": 1.8, "link": 2.6}


# ---------------------------------------------------------------- CSV exports
CSV_FIELDS = (
    "id", "title", "company", "location", "workplace_type", "employment_type", "status", "status_label", "channel",
    "first_seen_at", "last_seen_at", "published_at", "status_updated_at", "latest_applied_on", "applications_count",
    "application_dates", "reapply_after", "submission_evidence", "url", "canonical_url", "description_text",
)


def _csv_bytes(header: list[str], rows: list[list], delimiter: str) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")  # BOM so Excel reads umlauts correctly


def unique_applications(jobs: list[dict]) -> list[dict]:
    """Every application exactly once, oldest first, as {"job", "day", "item"}.

    Two things made the same application count more than once: a role saved twice (two postings of the same
    company and title) lists the application history of both, and one application recorded twice on the same
    day (imported from Reactive Resume and marked as applied by hand). A history row is counted only under the
    role it was recorded for, and the same role on the same day counts once.
    """
    ids = {int(job.get("id") or 0) for job in jobs}
    seen_rows: set[int] = set()
    seen_roles: dict[tuple, list[str]] = {}
    result = []
    for job in sorted(jobs, key=lambda item: int(item.get("id") or 0)):
        own_id = int(job.get("id") or 0)
        for item in job.get("application_history") or []:
            owner = int(item.get("job_id") or own_id)
            if owner != own_id and owner in ids:
                continue  # listed here because it is the same role; it counts under its own role
            row_id = item.get("id")
            if row_id is not None:
                if int(row_id) in seen_rows:
                    continue
                seen_rows.add(int(row_id))
            day = _day(item.get("applied_on"))
            if day is None:
                continue
            key = (role_group_key(job), day)
            location = normalized_location(str(job.get("location") or ""))
            locations = seen_roles.setdefault(key, [])
            if any(not seen or not location or seen == location for seen in locations):
                continue  # the same application, recorded twice
            locations.append(location)
            result.append({"job": job, "day": day, "item": item})
    result.sort(key=lambda entry: (entry["day"], int(entry["job"].get("id") or 0)))
    return result


def _application_days(jobs: list[dict]) -> dict[int, list[date]]:
    days: dict[int, list[date]] = {}
    for entry in unique_applications(jobs):
        days.setdefault(int(entry["job"].get("id") or 0), []).append(entry["day"])
    return days


def jobs_csv(jobs: list[dict], *, channels: dict[int, str] | None = None, status_labels: dict[str, str] | None = None,
             delimiter: str = ";") -> bytes:
    """Every saved role with all its fields, one row per role."""
    channels, status_labels = channels or {}, status_labels or {}
    rows = []
    applied = _application_days(jobs)
    for job in sorted(jobs, key=lambda item: int(item.get("id") or 0)):
        history = [day.isoformat() for day in applied.get(int(job.get("id") or 0), [])]
        values = {
            **{field: job.get(field, "") for field in CSV_FIELDS},
            "status_label": status_labels.get(str(job.get("status") or ""), str(job.get("status") or "")),
            "channel": channels.get(int(job.get("id") or 0), "Manual / imported"),
            "applications_count": len(history),
            "application_dates": ", ".join(history),
        }
        rows.append(["" if values[field] is None else values[field] for field in CSV_FIELDS])
    return _csv_bytes(list(CSV_FIELDS), rows, delimiter)


def applications_csv(jobs: list[dict], *, status_labels: dict[str, str] | None = None, delimiter: str = ";") -> bytes:
    """One row per application (a role you applied to twice, on different days, appears twice)."""
    status_labels = status_labels or {}
    rows = []
    for entry in unique_applications(jobs):
        job, item = entry["job"], entry["item"]
        rows.append([entry["day"].isoformat(), job.get("company", ""), job.get("title", ""), job.get("location", ""),
                     status_labels.get(str(job.get("status") or ""), str(job.get("status") or "")),
                     item.get("evidence_reference", ""), item.get("notes", ""), job.get("url", ""), job.get("id", "")])
    rows.sort(key=lambda row: (row[0], str(row[1])), reverse=True)
    return _csv_bytes(["applied_on", "company", "title", "location", "current_status", "evidence", "notes", "url", "job_id"], rows, delimiter)


POSITION_FIELDS = ("title", "company", "location", "workplace_type", "employment_type", "status", "latest_applied_on", "url")


def positions_csv(jobs: list[dict], *, status_labels: dict[str, str] | None = None, applied_only: bool = False,
                  fields: tuple[str, ...] | list[str] = POSITION_FIELDS, delimiter: str = ";") -> bytes:
    """A short table of the positions and their key facts, one row per role, without descriptions or internal fields."""
    status_labels = status_labels or {}
    applied = _application_days(jobs)
    rows = []
    for job in sorted(jobs, key=lambda item: (str(item.get("company") or "").casefold(), str(item.get("title") or "").casefold())):
        days = applied.get(int(job.get("id") or 0), [])
        if applied_only and not days:
            continue
        values = {**job, "status": status_labels.get(str(job.get("status") or ""), str(job.get("status") or "")),
                  "latest_applied_on": max(days).isoformat() if days else ""}
        rows.append(["" if values.get(field) is None else values.get(field, "") for field in fields])
    return _csv_bytes(list(fields), rows, delimiter)



def rows_csv(rows: list[dict], columns: list[str] | tuple[str, ...] = DEFAULT_COLUMNS, *, language: str = "de", delimiter: str = ";") -> bytes:
    """The reviewed report rows (positions in the period) as a CSV table with the report's column names; unticked rows left out."""
    headers = [TEXT[language]["columns"][column] for column in columns]
    return _csv_bytes(headers, [[row.get(column, "") for column in columns] for row in rows if row.get("include", True)], delimiter)


# ---------------------------------------------------------------- periods
def last_days(days: int, today: date | None = None) -> tuple[date, date]:
    today = today or date.today()
    return today - timedelta(days=max(1, int(days)) - 1), today


def month_range(key: str) -> tuple[date, date]:
    year, month = (int(part) for part in key.split("-"))
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def period_label(ranges: list[tuple[date, date]], language: str = "de", *, days: int | None = None, months: list[str] | None = None) -> str:
    text = TEXT[language]
    fmt = (lambda day: day.strftime("%d.%m.%Y")) if language == "de" else (lambda day: day.isoformat())
    if days and ranges:
        return text["last_days"].format(days=days, start=fmt(ranges[0][0]), end=fmt(ranges[0][1]))
    if months:
        return ", ".join(f"{text['months'][int(key[5:7]) - 1]} {key[:4]}" for key in sorted(months))
    return "; ".join(text["range"].format(start=fmt(start), end=fmt(end)) for start, end in ranges)


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _within(day: date | None, ranges: list[tuple[date, date]]) -> bool:
    return day is not None and any(start <= day <= end for start, end in ranges)


# ---------------------------------------------------------------- activity
def status_dates(job: dict, events: list[dict]) -> dict[str, date]:
    """The first date each status was reached. Uses the dated status history, and for older records
    (before the history was kept) the date of the last status change."""
    reached: dict[str, date] = {}
    for event in events:
        if int(event.get("job_id") or 0) == int(job.get("id") or 0):
            day = _day(event.get("changed_at"))
            if day and str(event.get("status")) not in reached:
                reached[str(event["status"])] = day
    status = str(job.get("status") or "")
    if status and status not in reached and _day(job.get("status_updated_at")):
        reached[status] = _day(job.get("status_updated_at"))
    return reached


def held_interviews(job: dict, rounds: list[dict], reached: dict[str, date], today: date | None = None) -> list[tuple[date | None, str]]:
    """The interviews a role had, as (date or None, status): the rounds recorded on the role card that took place, else one
    interview on the day the role first reached a screening, interview or offer stage."""
    today = today or date.today()
    held = [item for item in rounds if item.get("done") or item.get("outcome") or ((_day(item.get("date")) or today + timedelta(days=1)) <= today)]
    if held:
        return [(_day(item.get("date")), "interview") for item in held]
    stages = sorted((day, item) for item, day in reached.items() if item in INTERVIEW_STATUSES)
    return [stages[0]] if stages else []


def activity(jobs: list[dict], events: list[dict], ranges: list[tuple[date, date]], *, channels: dict[int, str] | None = None,
             language: str = "de", rounds: dict[int, list[dict]] | None = None) -> dict:
    """Rows for the report: applications, rejections and interviews in the period, plus overall totals.
    ``rounds`` are the interview rounds recorded on the role cards (role_marks), by job id."""
    text, channels, rounds = TEXT[language], channels or {}, rounds or {}

    def channel(job: dict) -> str:
        source = channels.get(int(job.get("id") or 0), "")
        return f"{text['online']} ({source})" if source and source.casefold() not in {"manual", "manual / imported"} else text["online"]

    today = date.today()

    def mark(job: dict, day: date, result_status: str) -> str:
        if result_status == "rejected":
            return "rejected"
        if day > today - timedelta(days=RECENT_DAYS):
            return "recent"
        latest = max(applied.get(int(job.get("id") or 0), [day]))
        return "ghosted" if result_status in APPLIED and latest <= today - timedelta(days=GHOST_DAYS) else ""

    def row(job: dict, day: date, result_status: str, marked: bool = False) -> dict:
        return {"include": True, "mark": mark(job, day, result_status) if marked else "", "date": day.strftime("%d.%m.%Y") if language == "de" else day.isoformat(), "sort": day.isoformat(),
                "company": str(job.get("company") or ""), "title": str(job.get("title") or ""), "location": str(job.get("location") or ""),
                "channel": channel(job), "result": text["results"].get(result_status, result_status), "link": str(job.get("url") or ""),
                "job_id": int(job.get("id") or 0)}

    applications, rejections, interviews = [], [], []
    applied = _application_days(jobs)
    totals = {"applications": sum(len(days) for days in applied.values()), "rejections": 0, "interviews": 0, "offers": 0, "open": 0,
              "withdrawn": 0, "responded": 0, "roles": 0, "current": {}, "companies": set(), "first": None,
              "ghosted": 0, "reply_days": [], "sources": {}, "interviews_held": 0, "interview_dates": []}
    for entry in unique_applications(jobs):
        source = channels.get(int(entry["job"].get("id") or 0), "")
        source = source if source and source.casefold() not in {"manual", "manual / imported"} else text["manual"]
        totals["sources"][source] = totals["sources"].get(source, 0) + 1
    counted_roles: set[tuple] = set()
    interviewed_roles: set[tuple] = set()
    for job in jobs:
        history = applied.get(int(job.get("id") or 0), [])
        reached = status_dates(job, events)
        status = str(job.get("status") or "")
        role = (role_group_key(job), normalized_location(str(job.get("location") or "")))
        had = held_interviews(job, rounds.get(int(job.get("id") or 0), []), reached)
        if had and role not in interviewed_roles:  # every interview once, also for a role saved twice
            interviewed_roles.add(role)
            totals["interviews_held"] += len(had)
            totals["interview_dates"] += [day for day, _item in had if day]
            numbered = len(had) > 1
            for number, (day, item) in enumerate(had, start=1):
                if _within(day, ranges):
                    entry = row(job, day, item)
                    if numbered:
                        entry["result"] += f" ({text['round'].format(number=number)})"
                    interviews.append(entry)
        if history and role not in counted_roles:  # a role saved twice counts once in the outcomes
            counted_roles.add(role)
            totals["roles"] += 1
            totals["companies"].add(role[0][0] or str(job.get("company") or "").casefold())
            totals["first"] = min(filter(None, [totals["first"], history[0]]))
            totals["open"] += status in APPLIED
            totals["rejections"] += status == "rejected"
            totals["interviews"] += bool(had)
            totals["offers"] += "offer" in reached
            totals["withdrawn"] += status in {"not_interested", "closed"}
            totals["ghosted"] += status in APPLIED and history[-1] <= date.today() - timedelta(days=GHOST_DAYS)
            replies = [day for item, day in reached.items() if item in INTERVIEW_STATUSES or item == "rejected"]
            if replies and min(replies) >= history[0]:
                before = [day for day in history if day <= min(replies)]
                totals["reply_days"].append((min(replies) - before[-1]).days)
            bucket = ("open" if status in APPLIED else "rejected" if status == "rejected" else "offer" if status == "offer"
                      else "interview" if status in INTERVIEW_STATUSES else "withdrawn" if status in {"not_interested", "closed"} else "")
            if bucket:
                totals["current"][bucket] = totals["current"].get(bucket, 0) + 1
            totals["responded"] += status == "rejected" or bool(had)
        for day in history:
            if _within(day, ranges):
                applications.append(row(job, day, status, marked=True))
        if status == "rejected" and _within(reached.get("rejected"), ranges):
            rejections.append(row(job, reached["rejected"], "rejected"))
    for rows in (applications, rejections, interviews):
        rows.sort(key=lambda item: (item["sort"], item["company"].casefold()))
    totals["companies"] = len(totals["companies"] - {""})
    span = (min(start for start, _end in ranges), max(end for _start, end in ranges)) if ranges else None
    return {"applications": applications, "rejections": rejections, "interviews": interviews, "overall": totals,
            "trend": {**_trend(applied, ranges, language), "interviews": _months(totals["interview_dates"], language, applied)}, "span": span}


def _months(days: list[date], language: str, applied: dict[int, list[date]] | None = None) -> list[tuple[str, int]]:
    """Counts per month, from the first month of the search (or of these dates) to this month, empty months included."""
    names = TEXT[language]["months"]
    starts = sorted(days) + sorted(day for values in (applied or {}).values() for day in values)
    if not days:
        return []
    first, last = min(starts), max(max(days), date.today())
    counts: dict[tuple[int, int], int] = {}
    for day in days:
        counts[(day.year, day.month)] = counts.get((day.year, day.month), 0) + 1
    result, year, month = [], first.year, first.month
    while (year, month) <= (last.year, last.month):
        result.append((f"{names[month - 1][:3]} {str(year)[2:]}", counts.get((year, month), 0)))
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
    return result


def _trend(applied: dict[int, list[date]], ranges: list[tuple[date, date]], language: str) -> dict:
    """Counts for the charts: applications per month over the whole search, and per week in the period."""
    text = TEXT[language]
    days = sorted(day for values in applied.values() for day in values)
    months: list[tuple[str, int]] = []
    if days:
        year, month = days[0].year, days[0].month
        last = (max(days[-1], max(end for _start, end in ranges)) if ranges else days[-1])
        counts: dict[tuple[int, int], int] = {}
        for day in days:
            counts[(day.year, day.month)] = counts.get((day.year, day.month), 0) + 1
        while (year, month) <= (last.year, last.month):
            months.append((f"{text['months'][month - 1][:3]} {str(year)[2:]}", counts.get((year, month), 0)))
            year, month = (year, month + 1) if month < 12 else (year + 1, 1)
    weeks: list[tuple[str, int]] = []
    if ranges:
        start, end = min(start for start, _end in ranges), max(end for _start, end in ranges)
        monday = start - timedelta(days=start.weekday())
        while monday <= end and len(weeks) < 60:
            sunday = monday + timedelta(days=6)
            count = sum(1 for day in days if monday <= day <= sunday and _within(day, ranges))
            weeks.append((f"{text['week']} {monday.isocalendar()[1]}", count))
            monday += timedelta(days=7)
    return {"months": months, "weeks": weeks}


def figures(data: dict, options: dict | None = None) -> list[tuple[str, str, str]]:
    """Key figures for the report: (label, value, note)."""
    options = options or {}
    text = TEXT[options.get("language", "de")]
    overall = data["overall"]
    roles = overall.get("roles") or 0
    first = overall.get("first")
    weeks = max(1.0, ((date.today() - first).days + 1) / 7) if first else 1.0
    percent = (lambda part: f"{round(100 * part / roles)} %" if roles else "–")
    period = len([item for item in data["applications"] if item.get("include", True)])
    fmt = (lambda day: day.strftime("%d.%m.%Y")) if options.get("language", "de") == "de" else (lambda day: day.isoformat())
    since = fmt(first) if first else ""
    span = data.get("span")
    period_note = f"{fmt(span[0])} – {fmt(span[1])}" if span else ""
    per_week = f"{overall['applications'] / weeks:.1f}"
    reply_days = sorted(overall.get("reply_days") or [])
    median = str(reply_days[len(reply_days) // 2]) if reply_days else "–"
    return [
        (text["f_applications"], str(overall["applications"]), text["f_since"].format(start=since) if since else ""),
        (text["f_period"], str(period), period_note),
        (text["f_companies"], str(overall["companies"]), ""),
        (text["f_per_week"], per_week.replace(".", ",") if options.get("language", "de") == "de" else per_week, ""),
        (text["f_response"], percent(overall.get("responded", 0)), text["f_response_note"]),
        (text["f_interview"], percent(overall["interviews"]), text["f_interview_note"]),
        (text["f_ghosted"], str(overall.get("ghosted", 0)), text["f_ghosted_note"]),
        (text["f_reply_days"], median, text["f_reply_note"]),
        (text["f_interviews"], str(overall.get("interviews_held", overall["interviews"])), text["f_interviews_note"]),
    ]


# ---------------------------------------------------------------- charts (PNG, drawn with Pillow, which Streamlit installs)
CHART_BLUE, CHART_TEXT, CHART_MUTED, CHART_GRID = (37, 125, 224), (25, 25, 25), (102, 102, 102), (226, 230, 234)
CHART_SCALE = 2  # drawn at twice the size so it stays sharp in print


_FONT_NAMES = ("Arial.ttf", "arial.ttf", "Helvetica.ttc", "DejaVuSans.ttf", "LiberationSans-Regular.ttf",
               "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")


def _font(size: int):
    """A system sans-serif with umlauts (Pillow looks in the system font folders); Pillow's own font otherwise."""
    from PIL import ImageFont

    for name in _FONT_NAMES:
        try:
            return ImageFont.truetype(name, size * CHART_SCALE)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size * CHART_SCALE)
    except TypeError:  # Pillow before 10.1: fixed bitmap font
        return ImageFont.load_default()


def _png(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def bar_chart_png(values: list[tuple[str, int]], width: int = 640, height: int = 180) -> bytes | None:
    """Vertical bars, one hue, value labels on top (every bar when there are few, else the highest only)."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    if not values:
        return None
    k = CHART_SCALE
    image = Image.new("RGB", (width * k, height * k), "white")
    draw = ImageDraw.Draw(image)
    label_font, value_font = _font(9), _font(9)
    left, right, top, bottom = 8 * k, 8 * k, 18 * k, 26 * k
    plot_h = height * k - top - bottom
    peak = max(count for _label, count in values) or 1
    draw.line([(left, height * k - bottom), (width * k - right, height * k - bottom)], fill=CHART_GRID, width=k)
    slot = (width * k - left - right) / len(values)
    bar = max(2 * k, min(36 * k, slot * 0.62))
    label_every = max(1, int(len(values) / max(1, (width * k - left - right) / (46 * k))) + (len(values) > 1 and slot < 46 * k))
    show_all = len(values) <= 16
    for index, (label, count) in enumerate(values):
        x = left + slot * index + (slot - bar) / 2
        bar_h = plot_h * count / peak
        if count:
            y0 = height * k - bottom - bar_h
            draw.rounded_rectangle([x, y0, x + bar, height * k - bottom], radius=min(4 * k, bar / 2, bar_h / 2), fill=CHART_BLUE)
            draw.rectangle([x, height * k - bottom - min(bar_h, 4 * k), x + bar, height * k - bottom], fill=CHART_BLUE)  # flat at the baseline
        if show_all or count == peak:
            text = str(count)
            draw.text((x + bar / 2, height * k - bottom - bar_h - 3 * k), text, fill=CHART_TEXT, font=value_font, anchor="md")
        if index % label_every == 0:
            draw.text((x + bar / 2, height * k - bottom + 6 * k), label, fill=CHART_MUTED, font=label_font, anchor="ma")
    return _png(image)


def outcome_chart_png(values: list[tuple[str, int]], width: int = 640) -> bytes | None:
    """Horizontal bars with the category written beside each bar and its count and share at the end."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    total = sum(count for _label, count in values)
    if not total:
        return None
    k = CHART_SCALE
    row_h, label_w = 26, 170
    height = row_h * len(values) + 8
    image = Image.new("RGB", (width * k, height * k), "white")
    draw = ImageDraw.Draw(image)
    font = _font(10)
    peak = max(count for _label, count in values) or 1
    plot_w = (width - label_w - 90) * k
    for index, (label, count) in enumerate(values):
        middle = (4 + row_h * index + row_h / 2) * k
        draw.text((label_w * k - 10 * k, middle), label, fill=CHART_TEXT, font=font, anchor="rm")
        bar_w = plot_w * count / peak
        if count:
            draw.rounded_rectangle([label_w * k, middle - 7 * k, label_w * k + bar_w, middle + 7 * k], radius=min(4 * k, bar_w / 2), fill=CHART_BLUE)
            draw.rectangle([label_w * k, middle - 7 * k, label_w * k + min(bar_w, 4 * k), middle + 7 * k], fill=CHART_BLUE)
        draw.text((label_w * k + bar_w + 8 * k, middle), f"{count}  ({round(100 * count / total)} %)", fill=CHART_MUTED, font=font, anchor="lm")
    draw.line([(label_w * k, 2 * k), (label_w * k, (height - 2) * k)], fill=CHART_GRID, width=k)
    return _png(image)


def _top(counts: dict[str, int], other: str, limit: int = 6) -> list[tuple[str, int]]:
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold()))
    if len(ranked) > limit:
        ranked = ranked[:limit - 1] + [(other, sum(count for _label, count in ranked[limit - 1:]))]
    return ranked


def _reply_buckets(days: list[int]) -> list[tuple[str, int]]:
    counts = [0] * len(REPLY_BUCKETS)
    for value in days:
        counts[next(index for index, (limit, _label) in enumerate(REPLY_BUCKETS) if limit is None or value < limit)] += 1
    return [(label, count) for (_limit, label), count in zip(REPLY_BUCKETS, counts)]


def charts(data: dict, language: str = "de") -> list[dict]:
    """The report's charts: {"title", "png", "width", "height"} (size in points at full text width)."""
    text = TEXT[language]
    result = []
    current = data["overall"].get("current") or {}
    for title, png in (
        (text["chart_months"], bar_chart_png(data.get("trend", {}).get("months") or [])),
        (text["chart_outcomes"], outcome_chart_png([(text["outcomes"][key], current.get(key, 0))
                                                     for key in ("open", "rejected", "interview", "offer", "withdrawn")])),
        (text["chart_weeks"], bar_chart_png(data.get("trend", {}).get("weeks") or []) if len(data.get("trend", {}).get("weeks") or []) > 1 else None),
        (text["chart_sources"], outcome_chart_png(_top(data["overall"].get("sources") or {}, text["other"]))),
        (text["chart_interviews"], bar_chart_png(data.get("trend", {}).get("interviews") or [])),
        (text["chart_reply"], bar_chart_png(_reply_buckets(data["overall"].get("reply_days") or []))
         if data["overall"].get("reply_days") else None),
    ):
        if png:
            from PIL import Image

            with Image.open(io.BytesIO(png)) as image:
                width, height = image.size
            result.append({"title": title, "png": png, "width": width / CHART_SCALE, "height": height / CHART_SCALE})
    return result


def build_content(data: dict, options: dict) -> dict:
    """The report as a neutral structure (title, details, sections with tables) for the PDF and Word writers."""
    language = options.get("language", "de")
    text = TEXT[language]
    columns = [column for column in COLUMNS if column in (options.get("columns") or DEFAULT_COLUMNS)]
    sections = options.get("sections") or SECTIONS
    included = {key: [item for item in data[key] if item.get("include", True)] for key in ("applications", "rejections", "interviews")}
    meta = [(text["name"], options.get("name", "")), (text["customer_number"], options.get("customer_number", "")),
            (text["office"], options.get("office", "")), (text["period"], options.get("period_label", "")),
            (text["created"], date.today().strftime("%d.%m.%Y") if language == "de" else date.today().isoformat())]
    content = {"title": options.get("title") or text["title"], "subtitle": options.get("subtitle", text["subtitle"]),
               "meta": [(label, str(value)) for label, value in meta if str(value or "").strip()], "sections": [],
               "footer": text["page"], "signature": text["signature"] if options.get("signature", True) else ""}
    overall = data["overall"]
    if "overall" in sections:
        content["sections"].append({"key": "overall", "heading": text["overall"], "paragraphs": [text["overall_intro"]], "table": {
            "headers": [text["metric"], text["count"]], "weights": [4, 1],
            "rows": [[text["m_applications"], overall["applications"]], [text["m_companies"], overall["companies"]],
                     [text["m_rejections"], overall["rejections"]], [text["m_interview_roles"], overall["interviews"]],
                     [text["m_interviews_held"], overall.get("interviews_held", overall["interviews"])],
                     [text["m_offers"], overall["offers"]], [text["m_open"], overall["open"]]]}})
    if "figures" in sections:
        content["sections"].append({"key": "figures", "heading": text["figures"], "paragraphs": [], "table": None,
                                    "figures": figures(data, {**options, "language": language})})
    if "charts" in sections:
        drawn = charts(data, language)
        if drawn:
            content["sections"].append({"key": "charts", "heading": text["charts"], "paragraphs": [], "table": None, "charts": drawn})
    if "summary" in sections:
        content["sections"].append({"key": "summary", "heading": text["summary"], "paragraphs": [], "table": {
            "headers": [text["metric"], text["count"]], "weights": [4, 1],
            "rows": [[text["m_applications"], len(included["applications"])], [text["m_rejections"], len(included["rejections"])],
                     [text["m_interviews"], len(included["interviews"])]]}})
    for key in ("applications", "rejections", "interviews"):
        if key not in sections:
            continue
        rows = included[key]
        content["sections"].append({
            "key": key, "heading": f"{text[key]} ({len(rows)})",
            "paragraphs": [] if rows else [text["none"]],
            "table": {"headers": [text["columns"][column] for column in columns], "weights": [COLUMN_WEIGHTS[column] for column in columns],
                      "rows": [[item.get(column, "") for column in columns] for item in rows],
                      "marks": [str(item.get("mark") or "") for item in rows],
                      "legend": [(kind, text[f"legend_{kind}"]) for kind in MARKS if any(item.get("mark") == kind for item in rows)]}
            if rows else None,
        })
    content["sections"].sort(key=lambda section: list(sections).index(section["key"]))  # in the order chosen
    notes = [line for line in str(options.get("note") or "").splitlines()]
    if any(line.strip() for line in notes):
        content["sections"].append({"key": "note", "heading": text["note"], "paragraphs": notes, "table": None})
    if any(key in sections for key in ("rejections", "interviews")):
        content["date_note"] = text["date_note"]
    return content


# ---------------------------------------------------------------- Word (.docx)
def _docx_run(value: str, *, bold: bool = False, size: int | None = None, color: str = "") -> str:
    props = ("<w:b/>" if bold else "") + (f'<w:color w:val="{color}"/>' if color else "") + (f'<w:sz w:val="{size * 2}"/>' if size else "")
    return f'<w:r>{f"<w:rPr>{props}</w:rPr>" if props else ""}<w:t xml:space="preserve">{_xml(value)}</w:t></w:r>'


def _docx_paragraph(value: str = "", *, bold: bool = False, size: int | None = None, color: str = "", after: int = 80) -> str:
    return f'<w:p><w:pPr><w:spacing w:after="{after}"/></w:pPr>{_docx_run(value, bold=bold, size=size, color=color) if value else ""}</w:p>'


def _docx_table(table: dict) -> str:
    total = sum(table["weights"]) or 1
    widths = [int(9600 * weight / total) for weight in table["weights"]]
    border = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="B8C4CE"/>' for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    grid = "".join(f'<w:gridCol w:w="{width}"/>' for width in widths)

    def cell(value: object, width: int, header: bool, fill: str = "", ghost: bool = False) -> str:
        fill = "E8EEF3" if header else fill
        shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
        return (f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>'
                f'<w:p><w:pPr><w:spacing w:after="0"/></w:pPr>{_docx_run(str(value), bold=header, size=9)}'
                f'{_docx_run(" " + GHOST, size=9) if ghost else ""}</w:p></w:tc>')

    marks = table.get("marks") or [""] * len(table["rows"])
    rows = [f'<w:tr><w:trPr><w:tblHeader/></w:trPr>{"".join(cell(value, width, True) for value, width in zip(table["headers"], widths))}</w:tr>']
    rows += [f'<w:tr>{"".join(cell(value, width, False, MARK_FILLS.get(mark, ""), mark == "ghosted" and index == 0) for index, (value, width) in enumerate(zip(row, widths)))}</w:tr>'
             for row, mark in zip(table["rows"], marks)]
    legend = ""
    if table.get("legend"):
        parts = []
        for kind, label in table["legend"]:
            swatch = (f'<w:r><w:rPr><w:sz w:val="16"/><w:shd w:val="clear" w:color="auto" w:fill="{MARK_FILLS[kind]}"/></w:rPr><w:t xml:space="preserve">      </w:t></w:r>'
                      if kind in MARK_FILLS else _docx_run(GHOST, size=8))
            parts.append(swatch + _docx_run(f" {label}     ", size=8, color="52606D"))
        legend = f'<w:p><w:pPr><w:spacing w:after="60"/></w:pPr>{"".join(parts)}</w:p>'
    return (legend + f'<w:tbl><w:tblPr><w:tblW w:w="9600" w:type="dxa"/><w:tblLayout w:type="fixed"/><w:tblBorders>{border}</w:tblBorders>'
            f'<w:tblCellMar><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            f'<w:tblGrid>{grid}</w:tblGrid>{"".join(rows)}</w:tbl>{_docx_paragraph(after=160)}')


def _docx_figures(items: list[tuple[str, str, str]]) -> str:
    """Key figures as tiles: a borderless table, three per row, big number over its label."""
    width = 9600 // 3
    cells = []
    for label, value, note in items:
        cells.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/><w:shd w:val="clear" w:color="auto" w:fill="F1F5F9"/></w:tcPr>'
                     f'<w:p><w:pPr><w:spacing w:before="80" w:after="0"/></w:pPr>{_docx_run(value, bold=True, size=20, color="1D5FB4")}</w:p>'
                     f'<w:p><w:pPr><w:spacing w:after="0"/></w:pPr>{_docx_run(label, bold=True, size=9)}</w:p>'
                     f'<w:p><w:pPr><w:spacing w:after="80"/></w:pPr>{_docx_run(note, size=8, color="666666") if note else ""}</w:p></w:tc>')
    while len(cells) % 3:
        cells.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/></w:tcPr><w:p/></w:tc>')
    rows = "".join(f'<w:tr>{"".join(cells[index:index + 3])}</w:tr>' for index in range(0, len(cells), 3))
    grid = f'<w:gridCol w:w="{width}"/>' * 3
    border = "".join(f'<w:{side} w:val="single" w:sz="18" w:space="0" w:color="FFFFFF"/>' for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    return (f'<w:tbl><w:tblPr><w:tblW w:w="9600" w:type="dxa"/><w:tblLayout w:type="fixed"/><w:tblBorders>{border}</w:tblBorders>'
            f'<w:tblCellMar><w:left w:w="140" w:type="dxa"/><w:right w:w="140" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            f'<w:tblGrid>{grid}</w:tblGrid>{rows}</w:tbl>{_docx_paragraph(after=160)}')


def _docx_image(relation: str, number: int, width_pt: float, height_pt: float) -> str:
    scale = min(1.0, 481.9 / width_pt)  # 17 cm text width
    cx, cy = int(width_pt * scale * 12700), int(height_pt * scale * 12700)
    return (f'<w:p><w:pPr><w:spacing w:after="160"/></w:pPr><w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{number}" name="Chart {number}"/>'
            f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>'
            f'<pic:nvPicPr><pic:cNvPr id="{number}" name="chart{number}.png"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{relation}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            f'</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')


def to_docx(content: dict) -> bytes:
    images: list[bytes] = []
    body = [_docx_paragraph(content["title"], bold=True, size=18, color="102A43", after=40)]
    if content.get("subtitle"):
        body.append(_docx_paragraph(content["subtitle"], size=11, color="52606D", after=200))
    for label, value in content["meta"]:
        body.append(f'<w:p><w:pPr><w:spacing w:after="20"/></w:pPr>{_docx_run(label + ": ", bold=True, size=10)}{_docx_run(value, size=10)}</w:p>')
    body.append(_docx_paragraph(after=120))
    for section in content["sections"]:
        body.append(_docx_paragraph(section["heading"], bold=True, size=13, color="102A43", after=80))
        body.extend(_docx_paragraph(line, size=10) for line in section["paragraphs"])
        if section.get("figures"):
            body.append(_docx_figures(section["figures"]))
        for chart in section.get("charts") or []:
            images.append(chart["png"])
            body.append(_docx_paragraph(chart["title"], bold=True, size=10, color="52606D", after=40))
            body.append(_docx_image(f"rIdImage{len(images)}", len(images), chart["width"], chart["height"]))
        if section.get("table"):
            body.append(_docx_table(section["table"]))
    if content.get("date_note"):
        body.append(_docx_paragraph(content["date_note"], size=8, color="52606D", after=240))
    if content.get("signature"):
        body.append(_docx_paragraph(after=480))
        body.append(_docx_paragraph("_" * 45, after=0))
        body.append(_docx_paragraph(content["signature"], size=9, color="52606D"))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body>'
                + "".join(body)
                + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
                  'w:header="567" w:footer="567" w:gutter="0"/></w:sectPr></w:body></w:document>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr>'
              '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="20"/><w:lang w:val="de-DE"/></w:rPr></w:rPrDefault>'
              '</w:docDefaults></w:styles>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         '<Default Extension="png" ContentType="image/png"/>'
                         '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                         '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
                         '</Types>')
        archive.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                         '</Relationships>')
        archive.writestr("word/_rels/document.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                         + "".join(f'<Relationship Id="rIdImage{number}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                                   f'Target="media/chart{number}.png"/>' for number in range(1, len(images) + 1))
                         + '</Relationships>')
        for number, png in enumerate(images, start=1):
            archive.writestr(f"word/media/chart{number}.png", png)
        archive.writestr("word/document.xml", document)
        archive.writestr("word/styles.xml", styles)
    return buffer.getvalue()


# ---------------------------------------------------------------- PDF
_HELVETICA = dict(zip(
    " !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~",
    [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
     278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667,
     611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833,
     556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584],
))
_HELVETICA.update({"Ä": 667, "Ö": 778, "Ü": 722, "ä": 556, "ö": 556, "ü": 556, "ß": 611, "é": 556, "è": 556, "à": 556})
PAGE_W, PAGE_H, MARGIN = 595.28, 841.89, 50.0


def _width(value: str, size: float, bold: bool = False) -> float:
    return sum(_HELVETICA.get(char, 556) for char in value) * size / 1000 * (1.05 if bold else 1.0)


def _wrap(value: str, size: float, width: float, bold: bool = False) -> list[str]:
    lines: list[str] = []
    for paragraph in str(value).split("\n"):
        line = ""
        for word in paragraph.split(" "):
            candidate = f"{line} {word}" if line else word
            if _width(candidate, size, bold) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
            while _width(word, size, bold) > width and len(word) > 1:  # a long link: cut it
                cut = max(1, int(len(word) * width / _width(word, size, bold)) - 1)
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return lines or [""]


def _pdf_text(value: str) -> str:
    encoded = value.encode("cp1252", errors="replace").decode("latin-1")
    return encoded.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class _PdfPages:
    def __init__(self) -> None:
        self.pages: list[list[str]] = []
        self.images: list[tuple[int, int, bytes]] = []  # (pixel width, pixel height, zlib-compressed RGB)
        self.new_page()

    def new_page(self) -> None:
        self.pages.append([])
        self.y = PAGE_H - MARGIN

    def text(self, x: float, y: float, value: str, size: float, bold: bool = False, gray: float = 0.0) -> None:
        self.pages[-1].append(f"{gray:.2f} g BT /{'F2' if bold else 'F1'} {size:.1f} Tf {x:.2f} {y:.2f} Td ({_pdf_text(value)}) Tj ET")

    def rect(self, x: float, y: float, w: float, h: float, fill: float | str | None = None) -> None:
        if isinstance(fill, str):  # hex colour
            red, green, blue = (int(fill[index:index + 2], 16) / 255 for index in (0, 2, 4))
            self.pages[-1].append(f"{red:.3f} {green:.3f} {blue:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f")
        elif fill is not None:
            self.pages[-1].append(f"{fill:.2f} g {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f")
        self.pages[-1].append(f"0.72 G 0.5 w {x:.2f} {y:.2f} {w:.2f} {h:.2f} re S")

    def ensure(self, height: float) -> bool:
        if self.y - height < MARGIN + 20:
            self.new_page()
            return True
        return False

    def paragraph(self, value: str, size: float = 10, bold: bool = False, gray: float = 0.0, after: float = 4) -> None:
        for line in _wrap(value, size, PAGE_W - 2 * MARGIN, bold):
            self.ensure(size * 1.35)
            self.y -= size * 1.35
            self.text(MARGIN, self.y, line, size, bold, gray)
        self.y -= after

    def figures(self, items: list[tuple[str, str, str]]) -> None:
        """Key figures as tiles, three per row: big number, label, small note."""
        gap, height = 8.0, 58.0
        width = (PAGE_W - 2 * MARGIN - 2 * gap) / 3
        for start in range(0, len(items), 3):
            self.ensure(height + gap)
            for column, (label, value, note) in enumerate(items[start:start + 3]):
                x = MARGIN + column * (width + gap)
                self.pages[-1].append(f"0.945 0.961 0.976 rg {x:.2f} {self.y - height:.2f} {width:.2f} {height:.2f} re f")
                self.pages[-1].append(f"0.114 0.373 0.706 rg BT /F2 20.0 Tf {x + 9:.2f} {self.y - 25:.2f} Td ({_pdf_text(value)}) Tj ET")
                self.text(x + 9, self.y - 39, _wrap(label, 8.5, width - 18, True)[0], 8.5, True, 0.1)
                if note:
                    self.text(x + 9, self.y - 50, _wrap(note, 7.5, width - 18)[0], 7.5, False, 0.4)
            self.y -= height + gap
        self.y -= 6

    def image(self, png: bytes, width: float, height: float, title: str = "") -> None:
        from PIL import Image

        scale = min(1.0, (PAGE_W - 2 * MARGIN) / width)
        width, height = width * scale, height * scale
        self.ensure(height + (16 if title else 0) + 6)
        if title:
            self.y -= 11
            self.text(MARGIN, self.y, title, 9.5, True, 0.32)
            self.y -= 5
        with Image.open(io.BytesIO(png)) as picture:
            rgb = picture.convert("RGB")
            self.images.append((rgb.width, rgb.height, zlib.compress(rgb.tobytes())))
        self.pages[-1].append(f"q {width:.2f} 0 0 {height:.2f} {MARGIN:.2f} {self.y - height:.2f} cm /Im{len(self.images)} Do Q")
        self.y -= height + 12

    def ghost(self, x: float, y: float, size: float = 8.0) -> None:
        """A small ghost (no reply): round head, wavy hem, two eyes. (x, y) is its bottom-left corner."""
        s = size
        hem = " ".join(f"{x + s * (1 - step / 6):.2f} {y + (s * 0.16 if step % 2 else 0):.2f} l" for step in range(1, 7))
        self.pages[-1].append(f"0.42 g {x:.2f} {y:.2f} m {x:.2f} {y + s * 0.6:.2f} l "
                              f"{x:.2f} {y + s * 1.27:.2f} {x + s:.2f} {y + s * 1.27:.2f} {x + s:.2f} {y + s * 0.6:.2f} c "
                              f"{x + s:.2f} {y:.2f} l {hem} h f")
        for eye in (0.3, 0.58):
            self.pages[-1].append(f"1 g {x + s * eye:.2f} {y + s * 0.58:.2f} {s * 0.13:.2f} {s * 0.2:.2f} re f")

    def legend(self, items: list[tuple[str, str]]) -> None:
        self.ensure(14)
        x, size = MARGIN, 7.5
        self.y -= 10
        for kind, label in items:
            if kind in MARK_FILLS:
                self.rect(x, self.y - 1, 14, 8, MARK_FILLS[kind])
            else:
                self.ghost(x + 3, self.y - 1, 8)
            self.text(x + 18, self.y, label, size, gray=0.32)
            x += 18 + _width(label, size) + 16
        self.y -= 6

    def table(self, table: dict) -> None:
        total = sum(table["weights"]) or 1
        widths = [(PAGE_W - 2 * MARGIN) * weight / total for weight in table["weights"]]
        size, pad = 8.5, 3.5
        if table.get("legend"):
            self.legend(table["legend"])

        def draw_row(values: list, header: bool, mark: str = "") -> None:
            cells = [_wrap(str(value), size, width - 2 * pad, header) for value, width in zip(values, widths)]
            height = max(len(lines) for lines in cells) * size * 1.3 + 2 * pad
            if self.ensure(height) and not header:
                draw_row(table["headers"], True)
            x = MARGIN
            for index, (lines, width) in enumerate(zip(cells, widths)):
                self.rect(x, self.y - height, width, height, 0.91 if header else MARK_FILLS.get(mark))
                line_y = self.y - pad - size
                for line in lines:
                    self.text(x + pad, line_y, line, size, header)
                    line_y -= size * 1.3
                if mark == "ghosted" and index == 0:
                    self.ghost(x + width - pad - 8, self.y - pad - size - 0.5, 8)
                x += width
            self.y -= height

        draw_row(table["headers"], True)
        for row, mark in zip(table["rows"], table.get("marks") or [""] * len(table["rows"])):
            draw_row(row, False, mark)
        self.y -= 12


def to_pdf(content: dict) -> bytes:
    pages = _PdfPages()
    pages.paragraph(content["title"], 18, True, after=2)
    if content.get("subtitle"):
        pages.paragraph(content["subtitle"], 11, gray=0.35, after=10)
    for label, value in content["meta"]:
        pages.paragraph(f"{label}: {value}", 10, after=0)
    pages.y -= 12
    for section in content["sections"]:
        first_chart = (section.get("charts") or [{}])[0]
        pages.ensure(60 + min(first_chart.get("height", 0) * min(1.0, (PAGE_W - 2 * MARGIN) / max(first_chart.get("width", 1), 1)), 400))
        pages.paragraph(section["heading"], 13, True, after=4)
        for line in section["paragraphs"]:
            pages.paragraph(line, 10, after=2)
        if section.get("figures"):
            pages.figures(section["figures"])
        for chart in section.get("charts") or []:
            pages.image(chart["png"], chart["width"], chart["height"], chart["title"])
        if section.get("table"):
            pages.table(section["table"])
        else:
            pages.y -= 8
    if content.get("date_note"):
        pages.paragraph(content["date_note"], 8, gray=0.35, after=10)
    if content.get("signature"):
        pages.ensure(70)
        pages.y -= 45
        pages.pages[-1].append(f"0 G 0.6 w {MARGIN:.2f} {pages.y:.2f} m {MARGIN + 240:.2f} {pages.y:.2f} l S")
        pages.y -= 4
        pages.paragraph(content["signature"], 9, gray=0.35)
    count = len(pages.pages)
    for number, page in enumerate(pages.pages, start=1):
        label = content.get("footer", "{page}/{pages}").format(page=number, pages=count)
        page.append(f"0.45 g BT /F1 8 Tf {PAGE_W - MARGIN - _width(label, 8):.2f} {MARGIN - 18:.2f} Td ({_pdf_text(label)}) Tj ET")
    objects: list[bytes] = []

    def add(value: str | bytes) -> int:
        objects.append(value.encode("latin-1") if isinstance(value, str) else value)
        return len(objects)

    add("")  # 1: catalog (filled below)
    add("")  # 2: page tree (filled below)
    font = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    info = add(f"<< /Producer (Hirondesk) /Title ({_pdf_text(content['title'])}) /CreationDate (D:{datetime.now().strftime('%Y%m%d%H%M%S')}) >>")
    pictures = [add(b"<< /Type /XObject /Subtype /Image /Width " + str(width).encode() + b" /Height " + str(height).encode()
                    + b" /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length " + str(len(data)).encode()
                    + b" >>\nstream\n" + data + b"\nendstream") for width, height, data in pages.images]
    xobjects = f" /XObject << {' '.join(f'/Im{index} {ref} 0 R' for index, ref in enumerate(pictures, start=1))} >>" if pictures else ""
    kids = []
    for page in pages.pages:
        stream = "\n".join(page).encode("latin-1")
        content_id = add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
        kids.append(add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                        f"/Resources << /Font << /F1 {font} 0 R /F2 {bold} 0 R >>{xobjects} >> /Contents {content_id} 0 R >>"))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(f'{kid} 0 R' for kid in kids)}] /Count {len(kids)} >>".encode()
    output = io.BytesIO()
    output.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(output.tell())
        output.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = output.tell()
    output.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    output.write("".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode())
    output.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return output.getvalue()
