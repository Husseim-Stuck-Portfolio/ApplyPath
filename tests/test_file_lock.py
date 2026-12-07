"""Cross-platform file locks: these run on macOS, Linux and Windows in CI."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import file_lock  # noqa: E402


class FileLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "test.lock"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_second_holder_is_refused_without_blocking(self) -> None:
        with open(self.path, "a+") as first, open(self.path, "a+") as second:
            file_lock.lock(first, blocking=False)
            with self.assertRaises(BlockingIOError):
                file_lock.lock(second, blocking=False)
            file_lock.unlock(first)
            file_lock.lock(second, blocking=False)  # free again
            file_lock.unlock(second)

    def test_blocking_lock_waits_for_release(self) -> None:
        events: list[str] = []
        with open(self.path, "a+") as first:
            file_lock.lock(first)

            def waiter() -> None:
                with open(self.path, "a+") as second:
                    file_lock.lock(second)
                    events.append("acquired")
                    file_lock.unlock(second)

            thread = threading.Thread(target=waiter)
            thread.start()
            time.sleep(0.3)
            self.assertEqual(events, [])  # still waiting
            file_lock.unlock(first)
            thread.join(timeout=5)
        self.assertEqual(events, ["acquired"])

    def test_closing_the_file_releases_the_lock(self) -> None:
        with open(self.path, "a+") as first:
            file_lock.lock(first)
        with open(self.path, "a+") as second:
            file_lock.lock(second, blocking=False)
            file_lock.unlock(second)

    def test_terminate_process_group_stops_a_child(self) -> None:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            file_lock.terminate_process_group(process.pid)
            self.assertIsNotNone(process.wait(timeout=10))
        finally:
            if process.poll() is None:
                process.kill()

    def test_process_alive_follows_a_child(self) -> None:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.assertTrue(file_lock.process_alive(process.pid))
        finally:
            process.kill()
            process.wait(timeout=10)
        self.assertFalse(file_lock.process_alive(process.pid))
        self.assertFalse(file_lock.process_alive(0))

    def test_no_signal_zero_checks_left(self) -> None:
        # On Windows os.kill(pid, 0) sends Ctrl+C to the console and stops Hirondesk itself.
        source = Path(__file__).resolve().parents[1] / "src" / "application_autopilot"
        offenders = [path.name for path in source.glob("*.py") if path.name != "file_lock.py" and "os.kill(" in path.read_text(encoding="utf-8")]
        self.assertEqual(offenders, [])

    def test_modules_that_used_fcntl_import_everywhere(self) -> None:
        from application_autopilot import apply_session, autopilot_chrome, command_runner, draft_queue, tracker_pull  # noqa: F401


if __name__ == "__main__":
    unittest.main()
