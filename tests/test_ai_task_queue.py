from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import ai_task_queue as queue  # noqa: E402


class AiTaskQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": self.directory.name})
        self.env.start()

    def tearDown(self):
        if queue._WORKER:
            queue._WORKER.join(5)
        self.env.stop()
        self.directory.cleanup()

    def wait(self):
        for _ in range(100):
            if not (queue._WORKER and queue._WORKER.is_alive()):
                return
            time.sleep(0.05)

    def test_any_number_of_questions_is_sent_in_batches_of_ten_without_duplicates(self):
        batches = []
        with mock.patch.object(queue, "_draft", lambda batch, root, data_dir=None: batches.append([item["entry_id"] for item in batch])):
            self.assertEqual(queue.enqueue("answer_draft", [f"q{i}" for i in range(23)]), 23)
            self.assertEqual(queue.enqueue("answer_draft", ["q1", "q2"]), 0)  # already waiting
            self.assertTrue(queue.ensure_worker(Path(".")))
            self.wait()
        self.assertEqual([len(batch) for batch in batches], [10, 10, 3])
        summary = queue.status()["answer_draft"]
        self.assertEqual((summary["pending"], summary["done"]), (0, 23))
        queue.clear("answer_draft")
        self.assertEqual(queue.status()["answer_draft"]["done"], 0)

    def test_a_failed_batch_is_reported_and_the_queue_goes_on(self):
        calls = []

        def flaky(batch, data_dir=None):
            calls.append(len(batch))
            if len(calls) == 1:
                raise RuntimeError("provider busy")

        with mock.patch.object(queue, "_translate", flaky):
            queue.enqueue("translate_german", [f"g{i}" for i in range(12)])
            queue.ensure_worker(Path("."))
            self.wait()
        summary = queue.status()["translate_german"]
        self.assertEqual((summary["failed"], summary["done"]), (10, 2))
        self.assertIn("provider busy", summary["errors"])

    def test_a_batch_interrupted_by_a_restart_is_sent_again(self):
        queue.enqueue("answer_draft", ["a", "b"])
        queue._next_batch()  # marked running, then the dashboard "stopped"
        sent = []
        with mock.patch.object(queue, "_draft", lambda batch, root, data_dir=None: sent.extend(item["entry_id"] for item in batch)):
            queue.ensure_worker(Path("."))
            self.wait()
        self.assertEqual(sorted(sent), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
