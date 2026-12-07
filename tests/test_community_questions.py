from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from application_autopilot import community_questions as community  # noqa: E402
from application_autopilot.application_answers import load_answer_catalog  # noqa: E402
import sync_community_questions  # noqa: E402


class FakeResponse:
    def __init__(self, status=201, body=b""):
        self.status, self._body = status, body

    def read(self, *_):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class CommunityQuestionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "APPLICATION_AUTOPILOT_DATA_DIR": self.directory.name,
            "HIRONDESK_COMMUNITY_URL": "https://project.supabase.example",
            "HIRONDESK_COMMUNITY_KEY": "sb_publishable_test",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.directory.cleanup()

    def test_sharing_sends_only_question_wording_language_and_category(self):
        sent = []

        def fake_urlopen(request, timeout):
            sent.append((request.full_url, request.headers, json.loads(request.data)))
            return FakeResponse(201)

        entry = {"id": "x", "question": "What is your notice period?", "answer": "Three months, at Acme", "language": "English",
                 "category": "Availability and notice", "aliases": ["When can you start?"], "company": "Acme"}
        with mock.patch.object(community, "urlopen", fake_urlopen):
            result = community.share_questions([entry])
        self.assertEqual(result["shared"], 1)
        url, headers, body = sent[0]
        self.assertTrue(url.endswith("/rest/v1/community_questions"))
        self.assertEqual(body, {"text": "What is your notice period?", "language": "English", "category": "Availability and notice"})
        self.assertNotIn("Authorization", headers)  # a publishable key goes only in the apikey header

    def test_paused_or_unreachable_server_gives_a_friendly_message(self):
        with mock.patch.object(community, "urlopen", side_effect=URLError("no route")):
            with self.assertRaises(community.CommunityError) as caught:
                community.fetch_questions()
        self.assertIn("taking a break", str(caught.exception))

    def test_not_configured_is_reported_and_sends_nothing(self):
        with mock.patch.dict(os.environ, {"HIRONDESK_COMMUNITY_URL": "", "HIRONDESK_COMMUNITY_KEY": ""}), \
                mock.patch.object(community, "CONFIG_FILE", Path(self.directory.name) / "missing.json"), \
                mock.patch.object(community, "urlopen", side_effect=AssertionError("no request")):
            self.assertFalse(community.is_configured())
            with self.assertRaises(community.CommunityError):
                community.fetch_questions()

    def test_community_questions_join_the_library_unanswered_once(self):
        rows = [{"id": 1, "text": "Why do you want to work here?", "language": "English", "category": "Motivation and role fit"}]
        self.assertEqual(community.add_to_library(rows), 1)
        self.assertEqual(community.add_to_library(rows), 0)
        entry = next(item for item in load_answer_catalog()["answers"] if item["question"] == "Why do you want to work here?")
        self.assertEqual(entry["answer"], "")
        self.assertFalse(entry["approved_for_reuse"])

    def test_weekly_check_counts_questions_not_in_the_library_and_waits_a_week(self):
        rows = [{"id": 1, "text": "Why this role?", "language": "en", "category": "Motivation"},
                {"id": 2, "text": "Wie hoch ist Ihre Gehaltsvorstellung?", "language": "de", "category": "Salary"}]
        calls = []

        def fake_urlopen(request, timeout=None):
            calls.append(request.full_url)
            return FakeResponse(200, json.dumps(rows).encode())

        with mock.patch.object(community, "urlopen", fake_urlopen):
            first = community.weekly_check(self.directory.name)
            again = community.weekly_check(self.directory.name)
            self.assertEqual(first["new"], 2)
            self.assertEqual(again["new"], 2)
            self.assertEqual(len(calls), 1)  # second call within the week uses the stored result
            community.add_to_library(rows[:1], self.directory.name)
            forced = community.weekly_check(self.directory.name, force=True)
        self.assertEqual(forced["new"], 1)
        self.assertEqual(len(calls), 2)
        community.reset_check(self.directory.name)
        self.assertEqual(community.weekly_check(self.directory.name)["new"], 0)

    def test_weekly_job_merges_new_approved_questions_without_duplicates(self):
        existing = {"schema_version": 1, "questions": [{"id": "community-1", "text": "Why us?", "language": "English",
                                                         "category": "Other", "source": "community", "aliases": []}]}
        merged, added = sync_community_questions.merge(existing, [
            {"id": 1, "text": "why us?", "language": "English", "category": "Other"},
            {"id": 2, "text": "Wann können Sie anfangen?", "language": "German", "category": "Availability and notice"},
            {"id": 3, "text": "Secret?", "language": "English", "category": "my private label"},
        ])
        self.assertEqual(added, 2)
        self.assertEqual([item["id"] for item in merged["questions"]], ["community-1", "community-2", "community-3"])
        self.assertEqual(merged["questions"][2]["category"], "Other")


if __name__ == "__main__":
    unittest.main()
