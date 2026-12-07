"""Update check: versions, release list, daily cache and the notes of missed releases. No network."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import update  # noqa: E402


def release(tag, notes="", draft=False, prerelease=False):
    return {"tag_name": tag, "name": f"ApplyPath {tag}", "body": notes, "html_url": f"https://example.com/{tag}",
            "published_at": "2026-12-04T10:00:00Z", "draft": draft, "prerelease": prerelease}


class VersionTests(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertEqual(update.parse_version("v1.2.3"), (1, 2, 3))
        self.assertLess(update.parse_version("v1.0.11"), update.parse_version("v1.1.1"))
        self.assertLess(update.parse_version("v0.9.0"), update.parse_version("v0.10.0"))

    def test_odd_tags_are_never_offered(self):
        for tag in ("v1.2.1a", "1.2.1", "v1.2", "release-1", "", None):
            self.assertIsNone(update.parse_version(tag), tag)

    def test_release_list_drops_drafts_prereleases_and_odd_tags(self):
        payload = [release("v0.1.0"), release("v0.3.0", draft=True), release("v0.2.1-beta"), release("v0.2.0", prerelease=True),
                   release("v0.10.0"), release("v0.2.0"), "junk"]
        self.assertEqual([item["tag"] for item in update.clean_releases(payload)], ["v0.10.0", "v0.2.0", "v0.1.0"])
        self.assertEqual(update.clean_releases({"message": "rate limited"}), [])


class MissedReleaseTests(unittest.TestCase):
    RELEASES = update.clean_releases([release("v0.3.0", "Three"), release("v0.2.0", "Two"), release("v0.1.0", "One")])

    def test_everything_newer_than_installed_newest_first(self):
        self.assertEqual([item["tag"] for item in update.missed_releases("v0.1.0", self.RELEASES)], ["v0.3.0", "v0.2.0"])
        self.assertEqual(update.missed_releases("v0.3.0", self.RELEASES), [])
        self.assertEqual(update.missed_releases(None, self.RELEASES), [])  # development copy

    def test_whats_new_shows_every_missed_release(self):
        several = update.whats_new(update.missed_releases("v0.1.0", self.RELEASES))
        self.assertLess(several.index("ApplyPath v0.3.0"), several.index("ApplyPath v0.2.0"))
        self.assertIn("Three", several)
        self.assertIn("Two", several)
        self.assertNotIn("One", several)
        self.assertEqual(update.whats_new(update.missed_releases("v0.2.0", self.RELEASES)), "Three")  # one: its notes alone

    def test_note_headings_stay_below_release_titles(self):
        notes = update.clean_releases([release("v0.2.0", "## New\n- a\n### Fixed\n- b #3"), release("v0.1.1", "x")])
        text = update.whats_new(notes)
        self.assertIn("#### ApplyPath v0.2.0", text)
        self.assertIn("\n##### New", text)
        self.assertIn("\n##### Fixed", text)
        self.assertIn("- b #3", text)


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.calls = 0

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self):
        self.calls += 1
        return update.clean_releases([release("v0.2.0", "New")])

    def offline(self):
        self.calls += 1
        raise OSError("no network")

    def test_asks_github_at_most_once_a_day(self):
        first = update.check(self.dir, now=1000, fetch=self.fetch)
        self.assertEqual(first["releases"][0]["tag"], "v0.2.0")
        update.check(self.dir, now=1000 + 3600, fetch=self.fetch)
        self.assertEqual(self.calls, 1)
        update.check(self.dir, now=1000 + update.CHECK_INTERVAL + 1, fetch=self.fetch)
        self.assertEqual(self.calls, 2)

    def test_check_now_forces_a_request(self):
        update.check(self.dir, now=1000, fetch=self.fetch)
        update.check(self.dir, now=1001, force=True, fetch=self.fetch)
        self.assertEqual(self.calls, 2)

    def test_offline_keeps_the_last_answer_and_notes_the_error(self):
        update.check(self.dir, now=1000, fetch=self.fetch)
        state = update.check(self.dir, now=1000 + update.CHECK_INTERVAL + 1, fetch=self.offline)
        self.assertEqual(state["releases"][0]["tag"], "v0.2.0")
        self.assertIn("Could not reach GitHub", state["error"])
        self.assertEqual(update.cached(self.dir)["releases"][0]["tag"], "v0.2.0")

    def test_first_check_offline_does_not_raise(self):
        state = update.check(self.dir, now=1000, fetch=self.offline)
        self.assertEqual(state["releases"], [])
        self.assertTrue(state["error"])

    def test_cache_in_an_older_format_is_fetched_again_at_once(self):
        (self.dir / update.CACHE_FILE).write_text(json.dumps({"format": 0, "checked_at": 1000, "releases": [{"tag": "v9.9.9"}]}))
        state = update.check(self.dir, now=1001, fetch=self.fetch)
        self.assertEqual(self.calls, 1)
        self.assertEqual(state["releases"][0]["tag"], "v0.2.0")

    def test_clock_set_back_asks_again(self):
        update.check(self.dir, now=10_000, fetch=self.fetch)
        update.check(self.dir, now=5_000, fetch=self.fetch)
        self.assertEqual(self.calls, 2)

    def test_damaged_cache_is_ignored(self):
        (self.dir / update.CACHE_FILE).write_text("{not json")
        self.assertEqual(update.cached(self.dir)["releases"], [])
        update.check(self.dir, now=1000, fetch=self.fetch)
        self.assertEqual(self.calls, 1)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class InstalledVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        environment = {key: value for key, value in os.environ.items() if key != update.FAKE_VERSION_VARIABLE}
        self.env = mock.patch.dict(os.environ, environment, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args], cwd=self.dir, check=True, capture_output=True)

    def test_release_tag_development_copy_and_plain_folder(self):
        self.assertEqual(update.installed_version(self.dir), update.code_version())  # no Git: a release ZIP
        self.git("init", "-q")
        (self.dir / "file.txt").write_text("one")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "one")
        self.git("tag", "v0.1.0")
        self.assertEqual(update.installed_version(self.dir), "v0.1.0")
        (self.dir / "file.txt").write_text("two")
        self.git("commit", "-q", "-am", "two")
        self.assertIsNone(update.installed_version(self.dir))  # past the tag: development copy
        self.git("tag", "v0.2.0b")
        self.assertIsNone(update.installed_version(self.dir))

    def test_fake_version_for_testing_the_banner(self):
        with mock.patch.dict(os.environ, {update.FAKE_VERSION_VARIABLE: "v0.0.1"}):
            self.assertEqual(update.installed_version(self.dir), "v0.0.1")
        with mock.patch.dict(os.environ, {update.FAKE_VERSION_VARIABLE: "old"}):
            self.assertIsNone(update.installed_version(self.dir))


class VersionConsistencyTests(unittest.TestCase):
    """A ZIP copy knows its version only from the code, so every release must bump it."""

    def test_code_pyproject_and_changelog_agree(self):
        root = Path(__file__).resolve().parents[1]
        code = update.code_version().lstrip("v")
        pyproject = re.search(r'^version = "([^"]+)"', (root / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
        released = re.search(r"^## (\d+\.\d+\.\d+)", (root / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1)
        self.assertEqual(pyproject, code, "pyproject.toml and src/application_autopilot/__init__.py must have the same version")
        self.assertEqual(released, code, "the newest version in CHANGELOG.md must be the version in the code")


if __name__ == "__main__":
    unittest.main()
