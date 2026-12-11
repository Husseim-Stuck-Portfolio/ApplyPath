from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot.community_contributions import (  # noqa: E402
    CommunityContributionError, build_question_contribution, shareable_wording,
)


class ShortQuestionTests(unittest.TestCase):
    def test_blank_and_too_short_questions_are_left_out(self):
        # Before the fix one of these stopped the whole share with "A selected question is blank or too short."
        entries = [{"question": "Why do you want to work here?", "language": "English"}, {"question": "  "}, {"question": "a?"},
                   {"question": "Warum diese Stelle?", "language": "German"}]
        document = build_question_contribution(entries)
        self.assertEqual([item["text"] for item in document["questions"]], ["Why do you want to work here?", "Warum diese Stelle?"])

    def test_only_short_questions_give_a_clear_message(self):
        with self.assertRaises(CommunityContributionError) as raised:
            build_question_contribution([{"question": ""}, {"question": "ok"}])
        self.assertIn("too short", str(raised.exception))

    def test_shareable_wording(self):
        self.assertEqual(shareable_wording({"question": "  Your   notice period? "}), "Your notice period?")
        self.assertEqual(shareable_wording({"question": "no"}), "")


if __name__ == "__main__":
    unittest.main()
