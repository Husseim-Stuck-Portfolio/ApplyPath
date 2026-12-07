from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot.candidate_skills import load_skill_overrides, save_skill_overrides  # noqa: E402


class SkillAddTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": self.directory.name})
        self.env.start()
        from application_autopilot import web
        self.web = web

    def tearDown(self):
        self.env.stop()
        self.directory.cleanup()

    def test_plus_adds_a_skill_once_and_undoes_an_earlier_removal(self):
        save_skill_overrides({"added": [], "removed": ["Jira"]})
        self.assertTrue(self.web.add_skill_to_master_cv(" Jira ", "Jira"))
        self.assertFalse(self.web.add_skill_to_master_cv("jira"))
        overrides = load_skill_overrides()
        self.assertEqual(overrides["added"], [{"english": "Jira", "german": "Jira"}])
        self.assertEqual(overrides["removed"], [])
        self.assertFalse(self.web.add_skill_to_master_cv("   "))


if __name__ == "__main__":
    unittest.main()
