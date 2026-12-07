from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot import application_answers as answers  # noqa: E402
from application_autopilot import community_questions as community  # noqa: E402


class QuestionDeletionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.dir = self.directory.name

    def tearDown(self):
        self.directory.cleanup()

    def _questions(self):
        return [item["question"] for item in answers.load_answer_catalog(self.dir)["answers"]]

    def test_deleted_question_and_its_translation_never_come_back(self):
        entry = answers.save_pending_question("Why do you want to work with us?", language="English", data_dir=self.dir)
        self.assertEqual(len(answers.load_answer_catalog(self.dir)["answers"]), 2)  # with its German companion
        self.assertEqual(answers.delete_questions_permanently([entry["id"]], self.dir), 2)
        self.assertEqual(self._questions(), [])
        again = answers.save_pending_question("Why do you want to work with us?", language="English", data_dir=self.dir)
        self.assertTrue(again.get("blocked"))
        self.assertEqual(self._questions(), [])
        self.assertEqual(community.add_to_library([{"text": "Why do you want to work with us?", "language": "English"}], self.dir), 0)
        self.assertEqual(community.new_questions([{"text": "why do you want to work with us", "language": "English"}], self.dir), [])
        self.assertEqual(self._questions(), [])

    def test_restore_lets_deleted_questions_be_added_again(self):
        entry = answers.save_pending_question("What is your notice period?", language="Other", data_dir=self.dir)
        answers.delete_questions_permanently([entry["id"]], self.dir)
        self.assertEqual(answers.restore_deleted_questions(self.dir), 1)
        self.assertFalse(answers.save_pending_question("What is your notice period?", language="Other", data_dir=self.dir).get("blocked"))
        self.assertEqual(self._questions(), ["What is your notice period?"])

    def test_questions_shorter_than_five_characters_are_not_added(self):
        self.assertTrue(answers.save_pending_question("PLZ", language="Other", data_dir=self.dir).get("blocked"))
        self.assertTrue(answers.save_pending_question(" ? ", language="Other", data_dir=self.dir).get("blocked"))
        self.assertEqual(answers.save_observed_answers({"Ort": "Berlin"}, data_dir=self.dir), [])
        self.assertEqual(community.add_to_library([{"text": "Age", "language": "English"}], self.dir), 0)
        self.assertEqual(self._questions(), [])

    def test_existing_short_questions_are_removed_but_approved_answers_stay(self):
        catalog = answers.load_answer_catalog(self.dir)
        catalog["answers"] = [
            {"id": "a", "question": "Ort", "language": "Other"},
            {"id": "b", "question": "City", "answer": "Berlin", "approved_for_reuse": True, "language": "Other"},
            {"id": "c", "question": "Where are you based?", "language": "Other"},
        ]
        answers.save_answer_catalog(catalog, self.dir)
        self.assertEqual(answers.remove_short_questions(self.dir), 1)
        self.assertEqual(sorted(self._questions()), ["City", "Where are you based?"])
        self.assertEqual(answers.remove_short_questions(self.dir), 0)

    def test_deleted_list_survives_other_saves(self):
        entry = answers.save_pending_question("Do you need a visa?", language="Other", data_dir=self.dir)
        answers.delete_questions_permanently([entry["id"]], self.dir)
        catalog = answers.load_answer_catalog(self.dir)
        catalog.pop("deleted_questions")  # a caller that rebuilds the catalog without the list
        answers.save_answer_catalog(catalog, self.dir)
        self.assertEqual(answers.load_answer_catalog(self.dir)["deleted_questions"], ["do you need a visa"])


if __name__ == "__main__":
    unittest.main()
