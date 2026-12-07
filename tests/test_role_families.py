from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import search_preferences  # noqa: E402


class RoleFamilyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.previous = os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR")
        os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = self.directory.name

    def tearDown(self):
        if self.previous is None:
            os.environ.pop("APPLICATION_AUTOPILOT_DATA_DIR", None)
        else:
            os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = self.previous
        self.directory.cleanup()

    def ids(self):
        return [family["id"] for family in search_preferences.load_role_families()]

    def test_built_in_families_include_the_common_data_roles(self):
        self.assertTrue({"data-analytics", "data-engineering", "ai-engineer", "business-analyst"} <= set(self.ids()))
        self.assertIn("Data Analyst", search_preferences.family_terms(["data-analytics"]))

    def test_user_family_is_saved_for_future_searches_and_can_be_deleted(self):
        family_id = search_preferences.add_custom_family("Product Management", ["Product Manager", "Product Owner", "Product Manager"])
        self.assertIn(family_id, self.ids())
        self.assertEqual(search_preferences.family_terms([family_id]), ["Product Manager", "Product Owner"])
        self.assertNotEqual(search_preferences.add_custom_family("Product Management", ["PM"]), family_id)
        search_preferences.remove_family(family_id)
        self.assertNotIn(family_id, self.ids())

    def test_removed_built_in_family_can_be_brought_back(self):
        search_preferences.remove_family("gis-geodata")
        self.assertNotIn("gis-geodata", self.ids())
        self.assertEqual(search_preferences.restore_builtin_families(), 1)
        self.assertIn("gis-geodata", self.ids())

    def test_phrases_are_unique_whatever_their_case(self):
        from application_autopilot.search_preferences import unique_phrases

        self.assertEqual(unique_phrases(["Data Scientist", " data scientist ", "", "GIS Analyst", "Data scientist"]),
                         ["Data Scientist", "GIS Analyst"])

    def test_titles_follow_the_languages_of_the_countries_searched(self):
        from application_autopilot.search_preferences import family_languages, family_terms

        self.assertIsNone(family_languages([]))  # no country yet: every language
        self.assertEqual(family_languages(["de", "AT"]), {"en", "de", "any"})
        german = family_terms(["data-analytics"], family_languages(["DE"]))
        self.assertIn("Data Analyst", german)
        self.assertIn("Datenanalyst", german)
        self.assertNotIn("Analyste de données", german)
        self.assertIn("Analyste de données", family_terms(["data-analytics"]))

    def test_family_needs_a_name_and_a_title(self):
        with self.assertRaises(ValueError):
            search_preferences.add_custom_family("", ["Data Analyst"])
        with self.assertRaises(ValueError):
            search_preferences.add_custom_family("Analytics", [" "])


if __name__ == "__main__":
    unittest.main()
