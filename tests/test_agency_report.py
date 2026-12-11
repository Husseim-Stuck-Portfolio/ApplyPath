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

    def test_an_application_counts_once(self):
        # As the dashboard loads them: a role saved twice lists the history of both postings, and one
        # application was recorded twice on the same day (imported, then marked as applied by hand).
        day = (TODAY - timedelta(days=4)).isoformat()
        earlier = (TODAY - timedelta(days=40)).isoformat()
        shared = [{"id": 11, "job_id": 1, "applied_on": day, "evidence_reference": "Imported from Reactive Resume"},
                  {"id": 12, "job_id": 1, "applied_on": day, "evidence_reference": "Marked as applied"},
                  {"id": 13, "job_id": 2, "applied_on": earlier, "evidence_reference": "Marked as applied"}]
        jobs = [{"id": 1, "title": "Data Analyst (m/w/d)", "company": "Beispiel GmbH", "location": "Berlin", "status": "submitted_verified",
                 "application_history": list(shared)},
                {"id": 2, "title": "Data Analyst", "company": "Beispiel", "location": "Berlin", "status": "rejected",
                 "status_updated_at": TODAY.isoformat(), "application_history": list(shared)},
                {"id": 3, "title": "Data Engineer", "company": "Andere AG", "location": "", "status": "submitted_verified",
                 "application_history": [{"id": 14, "job_id": 3, "applied_on": day}]}]
        self.assertEqual(sum(len(job["application_history"]) for job in jobs), 7)  # what the report counted before
        self.assertEqual(len(agency.unique_applications(jobs)), 3)
        data = agency.activity(jobs, [], [agency.last_days(30, TODAY)])
        self.assertEqual(data["overall"]["applications"], 3)
        self.assertEqual(sorted(row["job_id"] for row in data["applications"]), [1, 3])
        self.assertEqual(data["overall"]["roles"], 2)  # the role saved twice counts once in the outcomes
        applications = list(csv.reader(io.StringIO(agency.applications_csv(jobs, delimiter=",").decode("utf-8-sig"))))
        self.assertEqual(len(applications), 4)
        roles = list(csv.DictReader(io.StringIO(agency.jobs_csv(jobs, delimiter=",").decode("utf-8-sig"))))
        self.assertEqual([row["applications_count"] for row in roles], ["1", "1", "1"])

    def test_figures_and_charts_are_in_both_files(self):
        data = agency.activity(self.jobs, [], [agency.last_days(30, TODAY)], language="en")
        labels = [label for label, _value, _note in agency.figures(data, {"language": "en"})]
        self.assertIn("Response rate", labels)
        content = agency.build_content(data, {"language": "en", "sections": ["charts", "figures", "applications"]})
        self.assertEqual([section["key"] for section in content["sections"]], ["charts", "figures", "applications"])
        self.assertTrue(content["sections"][0]["charts"])
        with zipfile.ZipFile(io.BytesIO(agency.to_docx(content))) as archive:
            self.assertTrue(any(name.startswith("word/media/chart") for name in archive.namelist()))
            self.assertIn("Response rate", archive.read("word/document.xml").decode())
        self.assertIn(b"/Subtype /Image", agency.to_pdf(content))

    def test_recent_rejected_and_ghosted_applications_are_marked(self):
        jobs = self.jobs + [job(6, "submitted_verified", 45)]  # applied 45 days ago, no reply: ghosted
        data = agency.activity(jobs, [], [agency.last_days(60, TODAY)])
        marks = {row["job_id"]: row["mark"] for row in data["applications"]}
        self.assertEqual(marks, {1: "recent", 2: "rejected", 3: "recent", 6: "ghosted"})
        self.assertEqual(data["overall"]["ghosted"], 1)
        content = agency.build_content(data, {"language": "en", "sections": ["applications"]})
        table = content["sections"][0]["table"]
        self.assertEqual([kind for kind, _label in table["legend"]], ["recent", "rejected", "ghosted"])
        with zipfile.ZipFile(io.BytesIO(agency.to_docx(content))) as archive:
            document = archive.read("word/document.xml").decode()
        self.assertIn(agency.MARK_FILLS["recent"], document)
        self.assertIn(agency.MARK_FILLS["rejected"], document)
        self.assertIn(agency.GHOST, document)
        self.assertGreater(len(agency.to_pdf(content)), 1000)

    def test_more_figures_and_charts(self):
        events = [{"job_id": 2, "status": "rejected", "changed_at": (TODAY - timedelta(days=3)).isoformat()}]
        data = agency.activity(self.jobs, events, [agency.last_days(30, TODAY)], channels={1: "LinkedIn", 2: "manual"}, language="en")
        self.assertEqual(data["overall"]["reply_days"][0], 7)  # applied 10 days ago, rejected 3 days ago
        self.assertEqual(data["overall"]["sources"]["LinkedIn"], 1)
        labels = [label for label, _value, _note in agency.figures(data, {"language": "en"})]
        self.assertEqual(len(labels), 9)
        self.assertIn("Days to a reply", labels)
        titles = [chart["title"] for chart in agency.charts(data, "en")]
        self.assertIn("Applications by source", titles)
        self.assertIn("Time to a reply (weeks)", titles)
        self.assertEqual(agency.SECTIONS[:4], ("overall", "summary", "figures", "charts"))  # stats follow the summary

    def test_interviews_recorded_on_the_card_count_every_round(self):
        def on(days):
            return (TODAY - timedelta(days=days)).isoformat()
        rounds = {3: [{"id": "a", "date": on(25), "done": True}, {"id": "b", "date": on(12), "done": True},
                      {"id": "c", "date": "", "done": True}, {"id": "d", "date": (TODAY + timedelta(days=5)).isoformat()}],
                  1: [{"id": "e", "date": on(2), "done": True}]}
        data = agency.activity(self.jobs, [], [agency.last_days(30, TODAY)], language="en", rounds=rounds)
        self.assertEqual(data["overall"]["interviews_held"], 4)  # 3 had for role 3 (the coming one is not counted), 1 for role 1
        self.assertEqual(data["overall"]["interviews"], 2)  # roles with an interview
        self.assertEqual(sorted(row["result"] for row in data["interviews"]),
                         ["Interview", "Interview (round 1)", "Interview (round 2)"])
        self.assertEqual(sum(count for _label, count in data["trend"]["interviews"]), 3)  # the undated round has no month
        labels = dict((label, value) for label, value, _note in agency.figures(data, {"language": "en"}))
        self.assertEqual(labels["Interviews in total"], "4")
        self.assertIn("Interviews per month", [chart["title"] for chart in agency.charts(data, "en")])

    def test_interviews_had_count_on_the_card(self):
        from application_autopilot import role_marks

        with tempfile.TemporaryDirectory() as directory:
            described = role_marks.add_interview(7, on=TODAY.isoformat(), stage="Final", done=True, directory=directory)
            self.assertEqual(role_marks.set_interviews_had(7, 3, on=TODAY.isoformat(), directory=directory), 3)
            self.assertEqual(role_marks.set_interviews_had(7, 0, directory=directory), 1)  # the described round stays
            self.assertEqual([item["id"] for item in role_marks.interviews_for(7, directory=directory)], [described["id"]])

    def test_positions_csv(self):
        rows = list(csv.reader(io.StringIO(agency.positions_csv(self.jobs, applied_only=True).decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(rows[0], list(agency.POSITION_FIELDS))
        self.assertEqual(len(rows), 5)  # the role never applied to is left out
        self.assertEqual(len(agency.positions_csv(self.jobs).decode("utf-8-sig").splitlines()), 6)
        data = agency.activity(self.jobs, [], [agency.last_days(30, TODAY)])
        data["applications"][0]["include"] = False
        table = list(csv.reader(io.StringIO(agency.rows_csv(data["applications"], ["date", "company"]).decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(table[0], ["Datum", "Arbeitgeber"])
        self.assertEqual(len(table), 3)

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
