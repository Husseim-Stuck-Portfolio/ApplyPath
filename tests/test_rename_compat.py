"""Hirondesk was called ApplyPath: the old names that installations and .env files may still use keep working."""

from __future__ import annotations

import os
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot import command_runner, community_questions, connections, update  # noqa: E402


class RenameCompatibilityTests(unittest.TestCase):
    def test_both_commands_are_installed(self):
        scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
        for name in ("hirondesk", "applypath", "application-autopilot"):
            self.assertEqual(scripts[name], "application_autopilot.cli:main", name)

    def test_dashboard_accepts_old_and_new_command_names(self):
        for line in ("hirondesk doctor", "applypath doctor"):
            self.assertEqual(command_runner.command_lines(line), [line])

    def test_update_check_uses_the_renamed_repository(self):
        self.assertEqual(update.REPOSITORY, "Husseim-Stuck-Portfolio/Hirondesk")

    def test_old_ai_key_name_in_env_still_works(self):
        with mock.patch.dict(os.environ, {"HIRONDESK_AI_API_KEY": "", "APPLYPATH_AI_API_KEY": "old-key"}), \
                mock.patch.object(connections, "_read_local_store", return_value=({}, {})), \
                mock.patch.object(connections, "stored_api_key", return_value=None):
            self.assertEqual(connections.provider_api_key("openai_compatible"), "old-key")
            self.assertEqual(connections.provider_key_source("openai_compatible"), ".env")
        with mock.patch.dict(os.environ, {"HIRONDESK_AI_API_KEY": "new-key", "APPLYPATH_AI_API_KEY": "old-key"}), \
                mock.patch.object(connections, "_read_local_store", return_value=({}, {})), \
                mock.patch.object(connections, "stored_api_key", return_value=None):
            self.assertEqual(connections.provider_api_key("openai_compatible"), "new-key")

    def test_old_community_variable_names_still_work(self):
        old = {"HIRONDESK_COMMUNITY_URL": "", "HIRONDESK_COMMUNITY_KEY": "",
               "APPLYPATH_COMMUNITY_URL": "https://old.supabase.example", "APPLYPATH_COMMUNITY_KEY": "old-key"}
        with mock.patch.dict(os.environ, old), mock.patch.object(community_questions, "CONFIG_FILE", ROOT / "missing.json"):
            self.assertEqual(community_questions.configuration(), ("https://old.supabase.example", "old-key"))
        new = {**old, "HIRONDESK_COMMUNITY_URL": "https://new.supabase.example", "HIRONDESK_COMMUNITY_KEY": "new-key"}
        with mock.patch.dict(os.environ, new), mock.patch.object(community_questions, "CONFIG_FILE", ROOT / "missing.json"):
            self.assertEqual(community_questions.configuration(), ("https://new.supabase.example", "new-key"))

    def test_old_launcher_stays_ignored_by_git(self):
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("Hirondesk.command", ignored)
        self.assertIn("ApplyPath.command", ignored)


if __name__ == "__main__":
    unittest.main()
