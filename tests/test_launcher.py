"""A second launch reopens the running dashboard instead of starting another one."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import launcher  # noqa: E402


class Health(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        ok = self.path == "/_stcore/health"
        self.send_response(200 if ok else 404)
        self.end_headers()
        self.wfile.write(b"ok" if ok else b"")

    def log_message(self, *args):
        pass


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.server = HTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_nothing_recorded(self):
        self.assertIsNone(launcher.running_url(self.dir))

    def test_running_dashboard_is_found(self):
        import os

        launcher.record(self.dir, os.getpid(), self.url)
        self.assertEqual(launcher.running_url(self.dir), self.url)

    def test_stopped_dashboard_is_not_reused(self):
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait()
        launcher.record(self.dir, process.pid, self.url)
        self.assertIsNone(launcher.running_url(self.dir))

    def test_only_a_local_address_is_opened(self):
        import os

        launcher.record(self.dir, os.getpid(), self.url.replace("127.0.0.1", "example.com"))
        self.assertIsNone(launcher.running_url(self.dir))

    def test_damaged_record_is_ignored(self):
        (self.dir / launcher.DASHBOARD_FILE).write_text("{not json")
        self.assertIsNone(launcher.running_url(self.dir))
        (self.dir / launcher.DASHBOARD_FILE).write_text(json.dumps({"pid": "x"}))
        self.assertIsNone(launcher.running_url(self.dir))

    def test_data_folder_matches_the_dashboard(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": ""}):
            self.assertEqual(launcher.data_dir(Path("/project")), Path("/project") / ".application-autopilot")
        with mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": str(self.dir)}):
            self.assertEqual(launcher.data_dir(Path("/project")), self.dir)


if __name__ == "__main__":
    unittest.main()
