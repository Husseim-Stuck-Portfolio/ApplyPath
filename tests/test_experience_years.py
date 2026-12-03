"""Years of experience asked for in a posting, versus other numbers of years."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot.fit_ranking import required_experience_years  # noqa: E402


def years(text: str) -> list[int]:
    return required_experience_years(text.casefold())


class ExperienceYearsTests(unittest.TestCase):
    def test_company_history_is_not_a_requirement(self) -> None:
        # Real posting: the company has existed for 40 years.
        self.assertEqual(years("Als Autodesk Platinum Partner vertreiben und entwickeln wir seit 40 Jahren individuelle Softwarelösungen."), [])
        self.assertEqual(years("Since 1985 and for 30 years we have built GIS software."), [])
        self.assertEqual(years("Seit über 25 Jahren Erfahrung im Markt."), [])

    def test_german_requirements(self) -> None:
        self.assertEqual(years("Du bringst mindestens 3 Jahre Berufserfahrung mit."), [3])
        self.assertEqual(years("Berufserfahrung von mindestens 5 Jahren im GIS-Umfeld."), [5])
        self.assertEqual(years("3-5 Jahre Erfahrung in der Geodatenverarbeitung."), [5])

    def test_english_requirements(self) -> None:
        self.assertEqual(years("5+ years of experience with PostGIS."), [5])
        self.assertEqual(years("At least 7 years' professional experience."), [7])
        self.assertEqual(years("Experience: 8 years in a similar role."), [8])

    def test_numbers_without_experience_are_ignored(self) -> None:
        self.assertEqual(years("Fixed-term contract for 2 years."), [])
        self.assertEqual(years("Our team grew 5 years in a row. We offer 30 days of holiday."), [])

    def test_implausible_values_are_ignored(self) -> None:
        self.assertEqual(years("Über 40 Jahre Erfahrung machen uns zum Marktführer."), [])


if __name__ == "__main__":
    unittest.main()
