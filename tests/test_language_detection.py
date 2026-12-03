"""Language requirements in job postings: German wording, accents and compounds."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot.matching import match_job  # noqa: E402

EVIDENCE = {"available": True, "searchable_terms": [], "skills": [], "education": [],
            "confirmed_experience": [], "confirmed_languages": ["French", "German C1"]}


def _languages(description: str) -> dict[str, dict]:
    job = {"title": "GIS Analyst", "description_text": description}
    result = match_job(job, EVIDENCE, [])
    return {item["language"]: item for item in result["language_requirements"]}


class LanguageRequirementTests(unittest.TestCase):
    def test_german_compound_and_accent_are_detected(self) -> None:
        found = _languages("Französischkenntnisse vorteilhaft.")
        self.assertIn("French", found)
        self.assertEqual(found["French"]["posting_language"], "Preferred language in posting")

    def test_german_language_names(self) -> None:
        found = _languages("Sehr gute Deutschkenntnisse sind erforderlich. Englischkenntnisse von Vorteil.")
        self.assertEqual(found["German"]["posting_language"], "Required language in posting")
        self.assertEqual(found["English"]["posting_language"], "Preferred language in posting")

    def test_french_written_in_french_and_english(self) -> None:
        self.assertIn("French", _languages("Langue : français courant."))
        self.assertIn("French", _languages("French is a plus."))

    def test_stated_level_and_candidate_level(self) -> None:
        found = _languages("Deutsch auf C1-Niveau.")
        self.assertEqual(found["German"]["stated_level"], "C1")
        self.assertTrue(found["German"]["confirmed_level_recorded"])

    def test_each_language_keeps_its_own_clause(self) -> None:
        # Real posting line: "vorteilhaft" applies to French only; each language gets its own level.
        found = _languages("Sehr gute Deutsch- und gute Englischkenntnisse, französisch Kenntnisse vorteilhaft")
        self.assertEqual(found["German"]["posting_language"], "Mentioned in posting")
        self.assertEqual(found["German"]["stated_level"], "sehr gute")
        self.assertEqual(found["English"]["posting_language"], "Mentioned in posting")
        self.assertEqual(found["English"]["stated_level"], "gute")
        self.assertEqual(found["French"]["posting_language"], "Preferred language in posting")

    def test_level_belongs_to_the_nearest_language(self) -> None:
        found = _languages("Englisch fließend und Deutsch Grundkenntnisse.")
        self.assertEqual(found["English"]["stated_level"], "fließend")
        self.assertEqual(found["German"]["stated_level"], "grundkenntnisse")
        found = _languages("Deutsch und Englisch fließend.")
        self.assertEqual(found["German"]["stated_level"], "fließend")

    def test_marker_before_a_list_applies_to_every_language(self) -> None:
        found = _languages("You need German, English and French.")
        self.assertEqual({item["posting_language"] for item in found.values()}, {"Required language in posting"})
        found = _languages("Erforderlich: Deutsch, Englisch.")
        self.assertEqual(found["English"]["posting_language"], "Required language in posting")

    def test_no_false_positive(self) -> None:
        self.assertEqual(_languages("Erfahrung mit QGIS und PostGIS."), {})


if __name__ == "__main__":
    unittest.main()
