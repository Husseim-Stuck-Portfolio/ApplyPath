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
from calendar import monthrange
from datetime import date, datetime, timedelta
from xml.sax.saxutils import escape as _xml

APPLIED = {"submitted_verified", "submission_unknown"}
INTERVIEW_STATUSES = {"screening", "interview", "offer"}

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
        "m_applications": "Bewerbungen", "m_rejections": "Absagen", "m_interviews": "Vorstellungsgespräche / Interviews",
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
        "m_applications": "Applications", "m_rejections": "Rejections", "m_interviews": "Interviews (incl. phone screenings)",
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
        "months": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
        "last_days": "Last {days} days ({start} to {end})",
        "range": "{start} to {end}",
    },
}
COLUMNS = ("date", "company", "title", "location", "channel", "result", "link")
DEFAULT_COLUMNS = ("date", "company", "title", "location", "channel", "result")
SECTIONS = ("overall", "summary", "applications", "rejections", "interviews")
COLUMN_WEIGHTS = {"date": 1.0, "company": 2.0, "title": 2.6, "location": 1.4, "channel": 1.4, "result": 1.8, "link": 2.6}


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


def jobs_csv(jobs: list[dict], *, channels: dict[int, str] | None = None, status_labels: dict[str, str] | None = None,
             delimiter: str = ";") -> bytes:
    """Every saved role with all its fields, one row per role."""
    channels, status_labels = channels or {}, status_labels or {}
    rows = []
    for job in sorted(jobs, key=lambda item: int(item.get("id") or 0)):
        history = sorted(str(item.get("applied_on") or "")[:10] for item in job.get("application_history") or [])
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
    """One row per application (a role you applied to twice appears twice)."""
    status_labels = status_labels or {}
    rows = []
    for job in jobs:
        for item in job.get("application_history") or []:
            rows.append([str(item.get("applied_on") or "")[:10], job.get("company", ""), job.get("title", ""), job.get("location", ""),
                         status_labels.get(str(job.get("status") or ""), str(job.get("status") or "")),
                         item.get("evidence_reference", ""), item.get("notes", ""), job.get("url", ""), job.get("id", "")])
    rows.sort(key=lambda row: (row[0], str(row[1])), reverse=True)
    return _csv_bytes(["applied_on", "company", "title", "location", "current_status", "evidence", "notes", "url", "job_id"], rows, delimiter)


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


def activity(jobs: list[dict], events: list[dict], ranges: list[tuple[date, date]], *, channels: dict[int, str] | None = None,
             language: str = "de") -> dict:
    """Rows for the report: applications, rejections and interviews in the period, plus overall totals."""
    text, channels = TEXT[language], channels or {}

    def channel(job: dict) -> str:
        source = channels.get(int(job.get("id") or 0), "")
        return f"{text['online']} ({source})" if source and source.casefold() not in {"manual", "manual / imported"} else text["online"]

    def row(job: dict, day: date, result_status: str) -> dict:
        return {"include": True, "date": day.strftime("%d.%m.%Y") if language == "de" else day.isoformat(), "sort": day.isoformat(),
                "company": str(job.get("company") or ""), "title": str(job.get("title") or ""), "location": str(job.get("location") or ""),
                "channel": channel(job), "result": text["results"].get(result_status, result_status), "link": str(job.get("url") or ""),
                "job_id": int(job.get("id") or 0)}

    applications, rejections, interviews = [], [], []
    totals = {"applications": 0, "rejections": 0, "interviews": 0, "offers": 0, "open": 0, "companies": set()}
    for job in jobs:
        history = [_day(item.get("applied_on")) for item in job.get("application_history") or []]
        history = [day for day in history if day]
        reached = status_dates(job, events)
        status = str(job.get("status") or "")
        if history:
            totals["applications"] += len(history)
            totals["companies"].add(str(job.get("company") or "").casefold())
            totals["open"] += status in APPLIED
        if status == "rejected":
            totals["rejections"] += 1
        if any(item in reached for item in INTERVIEW_STATUSES):
            totals["interviews"] += 1
        totals["offers"] += "offer" in reached
        for day in history:
            if _within(day, ranges):
                applications.append(row(job, day, status))
        if status == "rejected" and _within(reached.get("rejected"), ranges):
            rejections.append(row(job, reached["rejected"], "rejected"))
        interview_days = sorted((day, item) for item, day in reached.items() if item in INTERVIEW_STATUSES and _within(day, ranges))
        if interview_days:
            day, item = interview_days[0]
            interviews.append(row(job, day, item))
    for rows in (applications, rejections, interviews):
        rows.sort(key=lambda item: (item["sort"], item["company"].casefold()))
    totals["companies"] = len(totals["companies"] - {""})
    return {"applications": applications, "rejections": rejections, "interviews": interviews, "overall": totals}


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
        content["sections"].append({"heading": text["overall"], "paragraphs": [text["overall_intro"]], "table": {
            "headers": [text["metric"], text["count"]], "weights": [4, 1],
            "rows": [[text["m_applications"], overall["applications"]], [text["m_companies"], overall["companies"]],
                     [text["m_rejections"], overall["rejections"]], [text["m_interviews"], overall["interviews"]],
                     [text["m_offers"], overall["offers"]], [text["m_open"], overall["open"]]]}})
    if "summary" in sections:
        content["sections"].append({"heading": text["summary"], "paragraphs": [], "table": {
            "headers": [text["metric"], text["count"]], "weights": [4, 1],
            "rows": [[text["m_applications"], len(included["applications"])], [text["m_rejections"], len(included["rejections"])],
                     [text["m_interviews"], len(included["interviews"])]]}})
    for key in ("applications", "rejections", "interviews"):
        if key not in sections:
            continue
        rows = included[key]
        content["sections"].append({
            "heading": f"{text[key]} ({len(rows)})",
            "paragraphs": [] if rows else [text["none"]],
            "table": {"headers": [text["columns"][column] for column in columns], "weights": [COLUMN_WEIGHTS[column] for column in columns],
                      "rows": [[item.get(column, "") for column in columns] for item in rows]} if rows else None,
        })
    notes = [line for line in str(options.get("note") or "").splitlines()]
    if any(line.strip() for line in notes):
        content["sections"].append({"heading": text["note"], "paragraphs": notes, "table": None})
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

    def cell(value: object, width: int, header: bool) -> str:
        shade = '<w:shd w:val="clear" w:color="auto" w:fill="E8EEF3"/>' if header else ""
        return (f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>'
                f'<w:p><w:pPr><w:spacing w:after="0"/></w:pPr>{_docx_run(str(value), bold=header, size=9)}</w:p></w:tc>')

    rows = [f'<w:tr><w:trPr><w:tblHeader/></w:trPr>{"".join(cell(value, width, True) for value, width in zip(table["headers"], widths))}</w:tr>']
    rows += [f'<w:tr>{"".join(cell(value, width, False) for value, width in zip(row, widths))}</w:tr>' for row in table["rows"]]
    return (f'<w:tbl><w:tblPr><w:tblW w:w="9600" w:type="dxa"/><w:tblBorders>{border}</w:tblBorders>'
            f'<w:tblCellMar><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            f'<w:tblGrid>{grid}</w:tblGrid>{"".join(rows)}</w:tbl>{_docx_paragraph(after=160)}')


def to_docx(content: dict) -> bytes:
    body = [_docx_paragraph(content["title"], bold=True, size=18, color="102A43", after=40)]
    if content.get("subtitle"):
        body.append(_docx_paragraph(content["subtitle"], size=11, color="52606D", after=200))
    for label, value in content["meta"]:
        body.append(f'<w:p><w:pPr><w:spacing w:after="20"/></w:pPr>{_docx_run(label + ": ", bold=True, size=10)}{_docx_run(value, size=10)}</w:p>')
    body.append(_docx_paragraph(after=120))
    for section in content["sections"]:
        body.append(_docx_paragraph(section["heading"], bold=True, size=13, color="102A43", after=80))
        body.extend(_docx_paragraph(line, size=10) for line in section["paragraphs"])
        if section.get("table"):
            body.append(_docx_table(section["table"]))
    if content.get("date_note"):
        body.append(_docx_paragraph(content["date_note"], size=8, color="52606D", after=240))
    if content.get("signature"):
        body.append(_docx_paragraph(after=480))
        body.append(_docx_paragraph("_" * 45, after=0))
        body.append(_docx_paragraph(content["signature"], size=9, color="52606D"))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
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
                         '</Relationships>')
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
        self.new_page()

    def new_page(self) -> None:
        self.pages.append([])
        self.y = PAGE_H - MARGIN

    def text(self, x: float, y: float, value: str, size: float, bold: bool = False, gray: float = 0.0) -> None:
        self.pages[-1].append(f"{gray:.2f} g BT /{'F2' if bold else 'F1'} {size:.1f} Tf {x:.2f} {y:.2f} Td ({_pdf_text(value)}) Tj ET")

    def rect(self, x: float, y: float, w: float, h: float, fill: float | None = None) -> None:
        if fill is not None:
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

    def table(self, table: dict) -> None:
        total = sum(table["weights"]) or 1
        widths = [(PAGE_W - 2 * MARGIN) * weight / total for weight in table["weights"]]
        size, pad = 8.5, 3.5

        def draw_row(values: list, header: bool) -> None:
            cells = [_wrap(str(value), size, width - 2 * pad, header) for value, width in zip(values, widths)]
            height = max(len(lines) for lines in cells) * size * 1.3 + 2 * pad
            if self.ensure(height) and not header:
                draw_row(table["headers"], True)
            x = MARGIN
            for lines, width in zip(cells, widths):
                self.rect(x, self.y - height, width, height, 0.91 if header else None)
                line_y = self.y - pad - size
                for line in lines:
                    self.text(x + pad, line_y, line, size, header)
                    line_y -= size * 1.3
                x += width
            self.y -= height

        draw_row(table["headers"], True)
        for row in table["rows"]:
            draw_row(row, False)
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
        pages.ensure(60)
        pages.paragraph(section["heading"], 13, True, after=4)
        for line in section["paragraphs"]:
            pages.paragraph(line, 10, after=2)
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
    kids = []
    for page in pages.pages:
        stream = "\n".join(page).encode("latin-1")
        content_id = add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
        kids.append(add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                        f"/Resources << /Font << /F1 {font} 0 R /F2 {bold} 0 R >> >> /Contents {content_id} 0 R >>"))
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
