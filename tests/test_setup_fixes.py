"""Tests for the setup fixes: confirmation prompts, Reactive Resume key fallback,
.env loading and the doctor command.

Run from the repository root:  python -m unittest discover -s tests
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import application_runner, config, doctor, rxresume  # noqa: E402


class ConfirmPhraseTests(unittest.TestCase):
    def ask(self, answers):
        with mock.patch("builtins.input", side_effect=answers), redirect_stdout(io.StringIO()) as out:
            return application_runner._confirm_phrase("Type APPLY 231: ", "APPLY 231"), out.getvalue()

    def test_exact_only(self):
        self.assertTrue(self.ask(["APPLY 231"])[0])
        self.assertTrue(self.ask(["  APPLY 231  "])[0])
        accepted, output = self.ask(["Apply 231", "APPLY 231"])
        self.assertTrue(accepted)
        self.assertIn("case-sensitive", output)
        self.assertFalse(self.ask(["apply  231", "apply 231"])[0])
        self.assertFalse(self.ask(["CANCEL"])[0])
        self.assertFalse(self.ask(["APPLY 232"])[0])


class RxResumeFallbackTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"RXRESUME_API_KEY": "read", "RXRESUME_WRITE_API_KEY": "write"}, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_falls_back_on_401(self):
        def fake(client):
            if client._api_key == "read":
                raise rxresume.RxResumeError("Reactive Resume returned HTTP 401 for a read-only request.")
            return [{"id": "a"}]
        with mock.patch.object(rxresume.RxResumeClient, "list_applications", fake):
            items, scope = rxresume.list_applications_with_fallback()
        self.assertEqual(items, [{"id": "a"}])
        self.assertIn("GET requests only", scope)

    def test_both_rejected(self):
        def fake(client):
            raise rxresume.RxResumeError("Reactive Resume returned HTTP 401 for a read-only request.")
        with mock.patch.object(rxresume.RxResumeClient, "list_applications", fake):
            with self.assertRaises(rxresume.RxResumeError) as caught:
                rxresume.list_applications_with_fallback()
        self.assertIn("rejected both", str(caught.exception))

    def test_other_errors_pass_through(self):
        def fake(client):
            raise rxresume.RxResumeError("Could not reach Reactive Resume: offline")
        with mock.patch.object(rxresume.RxResumeClient, "list_applications", fake):
            with self.assertRaises(rxresume.RxResumeError) as caught:
                rxresume.list_applications_with_fallback()
        self.assertIn("offline", str(caught.exception))


class EnvLoadingTests(unittest.TestCase):
    def test_project_root_fallback_and_overrides(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as elsewhere:
            env_file = Path(root) / ".env"
            env_file.write_text("RXRESUME_API_KEY=from-file\nAutopilot job tracking='tracker'\nlRXRESUME_BASE_URL=https://rxresu.me\n")
            previous = os.getcwd()
            os.chdir(elsewhere)
            try:
                with mock.patch.object(config, "PROJECT_ROOT", Path(root)), mock.patch.dict(os.environ, {"RXRESUME_API_KEY": "stale-shell-value"}, clear=False), \
                        mock.patch.dict(config.LOADED_ENV, {"path": "", "loaded": [], "shell_overrides": [], "unknown_names": []}):
                    os.environ.pop("RXRESUME_WRITE_API_KEY", None)
                    config.load_local_environment()
                    self.assertEqual(config.LOADED_ENV["path"], str(env_file))
                    self.assertEqual(os.environ["RXRESUME_WRITE_API_KEY"], "tracker")
                    self.assertEqual(os.environ["RXRESUME_API_KEY"], "stale-shell-value")
                    self.assertIn("RXRESUME_API_KEY", config.LOADED_ENV["shell_overrides"])
                    self.assertIn("lRXRESUME_BASE_URL", config.LOADED_ENV["unknown_names"])
                    report = doctor.Report()
                    with redirect_stdout(io.StringIO()) as out:
                        doctor.check_env(report)
                    text = out.getvalue()
                    self.assertIn("did you mean `RXRESUME_BASE_URL`", text)
                    self.assertIn("shell value wins", text)
                    self.assertNotIn("stale-shell-value", text)
                    self.assertNotIn("tracker'", text)
            finally:
                os.chdir(previous)
                os.environ.pop("RXRESUME_WRITE_API_KEY", None)


class OptionalIntegrationDoctorTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {}, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_missing_env_and_integrations_are_not_local_setup_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            missing_env = Path(directory) / ".env"
            report = doctor.Report()
            with mock.patch.dict(doctor.LOADED_ENV, {"path": str(missing_env), "shell_overrides": [], "unknown_names": []}, clear=False), \
                    mock.patch.object(doctor, "_http_get", side_effect=AssertionError("unconfigured integration should not make a request")), \
                    redirect_stdout(io.StringIO()) as out:
                doctor.check_env(report)
                doctor.check_rxresume(report)
            text = out.getvalue()
            self.assertEqual(report.failures, 0)
            self.assertIn("local-only use does not require one", text)
            self.assertIn("Reactive Resume keys are needed only", text)

    def test_old_cloud_settings_are_reported_as_unused_not_as_typos(self):
        with tempfile.TemporaryDirectory() as directory:
            missing_env = Path(directory) / ".env"
            report = doctor.Report()
            with mock.patch.dict(doctor.LOADED_ENV, {"path": str(missing_env), "shell_overrides": [], "unknown_names": [],
                                                     "retired_names": ["APPLICATION_AUTOPILOT_API_URL"]}, clear=False), \
                    redirect_stdout(io.StringIO()) as out:
                doctor.check_env(report)
        self.assertEqual((report.failures, report.warnings), (0, 0))
        self.assertIn("APPLICATION_AUTOPILOT_API_URL` in .env is no longer used", out.getvalue())

    def test_ai_off_by_default_is_not_a_doctor_warning(self):
        report = doctor.Report()
        with mock.patch("application_autopilot.ai_provider.selected_ai_provider", return_value="manual"), \
                mock.patch("application_autopilot.ai_provider.provider_status", return_value=(False, "AI features are off by default.")), \
                redirect_stdout(io.StringIO()) as out:
            doctor.check_ai_provider(report)
        self.assertEqual(report.warnings, 0)
        self.assertIn("AI features are off", out.getvalue())


class DoctorJobTests(unittest.TestCase):
    def test_job_report(self):
        from application_autopilot.db import connect, update_status, upsert_job

        with tempfile.TemporaryDirectory() as directory:
            connection = connect(directory)
            with connection:
                job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "k", "company": "Example Company", "title": "Project Coordinator",
                                                    "url": "https://example.com/1", "description_text": "x"})
                update_status(connection, job_id, "ready_for_review")
            connection.close()
            report = doctor.Report()
            with redirect_stdout(io.StringIO()) as out:
                doctor.check_job(report, job_id, directory)
            self.assertIn("allows an application run", out.getvalue())
            self.assertIn(f"apply queue {job_id}", out.getvalue())


if __name__ == "__main__":
    unittest.main()
