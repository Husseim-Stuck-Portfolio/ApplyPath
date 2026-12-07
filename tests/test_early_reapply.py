from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import application_runner  # noqa: E402
from application_autopilot.db import allow_early_reapply, connect, early_reapply_allowed, record_application, upsert_job  # noqa: E402


class EarlyReapplyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": self.directory.name})
        self.env.start()
        connection = connect()
        with connection:
            self.job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "a", "company": "Acme", "title": "Data Analyst",
                                                     "location": "Berlin", "url": "https://example.com/jobs/1"})
            self.earlier = (date.today() - timedelta(days=100)).isoformat()
            record_application(connection, self.job_id, self.earlier, confirmed=True)
        connection.close()

    def tearDown(self):
        self.env.stop()
        self.directory.cleanup()

    def test_applying_again_within_six_months_needs_your_confirmation_once(self):
        connection = connect()
        try:
            with self.assertRaises(ValueError):
                with connection:
                    record_application(connection, self.job_id, date.today().isoformat(), confirmed=True)
            with connection:
                allow_early_reapply(connection, self.job_id)
                self.assertTrue(record_application(connection, self.job_id, date.today().isoformat(), confirmed=True))
            # the confirmation is used up by that application
            self.assertFalse(early_reapply_allowed(connection, self.job_id))
        finally:
            connection.close()

    def test_terminal_run_asks_before_applying_again(self):
        job = {"id": self.job_id, "company": "Acme", "title": "Data Analyst", "location": "Berlin"}
        history = [{"company": "Acme", "title": "Data Analyst", "location": "Berlin", "applied_on": self.earlier}]
        directory = Path(self.directory.name)
        with mock.patch("builtins.input", return_value="no"), self.assertRaises(ValueError):
            application_runner._confirm_early_reapply(job, history, directory)
        with self.assertRaises(ValueError):
            application_runner._application_round(job, history)
        with mock.patch("builtins.input", return_value=f"REAPPLY {self.job_id}"):
            self.assertTrue(application_runner._confirm_early_reapply(job, history, directory))
        self.assertEqual(application_runner._application_round(job, history, allow_early=True), 2)
        connection = connect()
        try:
            self.assertTrue(early_reapply_allowed(connection, self.job_id))
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
