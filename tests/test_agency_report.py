from __future__ import annotations

import csv
import io
import sys
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot import agency_report as agency  # noqa: E402
from application_autopilot import db  # noqa: E402

TODAY = date.today()


def job(job_id, status, applied_days_ago, changed_days_ago=0, company="Müller GmbH"):
    return {"id": job_id, "title": f"Analyst {job_id}", "company": f"{company} {job_id}", "location": "Berlin", "status": status,
            "status_updated_at": (TODAY - timedelta(days=changed_days_ago)).isoformat(), "url": f"https://jobs.example/{job_id}",
            "application_history": [{"applied_on": (TODAY - timedelta(days=applied_days_ago)).isoformat()}] if applied_days_ago is not None else []}


class AgencyReportTests(unittest.TestCase):
    def setUp(self):
        self.jobs = [
            job(1, "submitted_verified", 5),
            job(2, "rejected", 10, changed_days_ago=3),
            job(3, "interview", 20, changed_days_ago=8),
            job(4, "rejected", 60, changed_days_ago=50),  # outside the last 30 days
            job(5, "discovered", None),
        ]

    def test_period_counts_and_overall_totals(self):
        data = agency.activity(self.jobs, [], [agency.last_days(30, TODAY)])
        self.assertEqual([row["job_id"] for row in data["applications"]], [3, 2, 1])
        self.assertEqual([row["job_id"] for row in data["rejections"]], [2])
        self.assertEqual([row["job_id"] for row in data["interviews"]], [3])
        self.assertEqual(data["overall"]["applications"], 4)
        self.assertEqual(data["overall"]["rejections"], 2)
        self.assertEqual(data["overall"]["open"], 1)
        self.assertEqual(data["applications"][1]["result"], "Absage")

    def test_status_history_dates_win_over_the_last_change(self):
        events = [{"job_id": 3, "status": "screening", "changed_at": (TODAY - timedelta(days=15)).isoformat()},
                  {"job_id": 3, "status": "interview", "changed_at": (TODAY - timedelta(days=8)).isoformat()}]
        data = agency.activity(self.jobs, events, [agency.last_days(30, TODAY)], language="en")
        self.assertEqual(data["interviews"][0]["result"], "Phone interview")
        self.assertEqual(data["interviews"][0]["date"], (TODAY - timedelta(days=15)).isoformat())

    def test_months_selection(self):
        key = f"{TODAY.year:04d}-{TODAY.month:02d}"
        start, end = agency.month_range(key)
        self.assertEqual(start.day, 1)
        self.assertIn("2", agency.period_label([(start, end)], "de", months=[key]))

    def test_unticked_rows_and_sections_are_left_out(self):
        data = agency.activity(self.jobs, [], [agency.last_days(30, TODAY)])
        data["applications"][0]["include"] = False
        content = agency.build_content(data, {"language": "de", "name": "Max", "sections": ["overall", "applications"], "columns": ["date", "company"]})
        headings = [section["heading"] for section in content["sections"]]
        self.assertEqual(headings[0], "Gesamtübersicht seit Beginn der Suche")
        self.assertEqual(headings[1], "Bewerbungen im Zeitraum (2)")
        self.assertEqual(content["sections"][1]["table"]["headers"], ["Datum", "Arbeitgeber"])
        self.assertEqual(len(headings), 2)

    def test_pdf_and_word_files_open(self):
        from pypdf import PdfReader

        data = agency.activity(self.jobs * 20, [], [agency.last_days(30, TODAY)])
        content = agency.build_content(data, {"language": "de", "name": "Jörg Müller", "note": "Messe besucht", "columns": list(agency.COLUMNS)})
        reader = PdfReader(io.BytesIO(agency.to_pdf(content)))
        self.assertGreater(len(reader.pages), 1)
        text = reader.pages[0].extract_text()
        self.assertIn("Nachweis der Eigenbemühungen", text)
        self.assertIn("Jörg Müller", text)
        with zipfile.ZipFile(io.BytesIO(agency.to_docx(content))) as archive:
            document = archive.read("word/document.xml").decode()
        self.assertIn("Jörg Müller", document)
        self.assertIn("Messe besucht", document)

    def test_csv_exports_every_record(self):
        rows = list(csv.reader(io.StringIO(agency.jobs_csv(self.jobs).decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0][:3], ["id", "title", "company"])
        applications = list(csv.reader(io.StringIO(agency.applications_csv(self.jobs, delimiter=",").decode("utf-8-sig"))))
        self.assertEqual(len(applications), 5)

    def test_status_changes_are_dated(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = db.connect(directory)
            job_id, _ = db.upsert_job(connection, {"url": "https://jobs.example/a", "company": "A", "title": "B", "source": "manual", "source_key": "a"})
            db.update_status(connection, job_id, "interview")
            db.update_status(connection, job_id, "interview")
            db.update_status(connection, job_id, "rejected")
            self.assertEqual([row["status"] for row in db.list_status_events(connection)], ["interview", "rejected"])
            connection.close()


if __name__ == "__main__":
    unittest.main()
