"""Offline place lookup: translated names, country-limited suggestions, matching job locations."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import location_search as places  # noqa: E402


def find(name: str, kind: str = "city", country: str = "DE") -> dict:
    for place in places.load_places():
        if place.get("kind") == kind and place.get("country_code") == country and place.get("name") == name:
            return place
    raise AssertionError(f"{name} ({kind}, {country}) not in the gazetteer")


def matches(location: str, selected: list[dict], radius: dict[str, int] | None = None, description: str = "") -> bool:
    job = {"location": location, "description_text": description}
    return places.matches_selected_places(job, selected, radius_by_id=radius or {}, include_description=bool(description))


class PlaceSuggestionTests(unittest.TestCase):
    def labels(self, countries: tuple[str, ...]) -> list[str]:
        return [places.place_label(places.get_place(value)) for value in places.place_options_for_countries(countries)]

    def test_suggestions_are_limited_to_the_chosen_countries(self) -> None:
        options = places.place_options_for_countries(("AT", "DE", "FR"))
        self.assertLess(len(options), 5000)  # not the ~38,000 worldwide places
        self.assertTrue(all(places.get_place(value).get("country_code") in {"AT", "DE", "FR"} for value in options))
        self.assertEqual(places.place_options_for_countries(()), ())

    def test_translated_names_are_findable_in_labels(self) -> None:
        labels = self.labels(("AT", "DE"))
        for typed, expected in (("Wien", "Vienna"), ("Bayern", "Bavaria"), ("München", "Munich"), ("Cologne", "Köln"), ("Deutschland", "Germany")):
            with self.subTest(typed=typed):
                self.assertTrue(any(typed.casefold() in label.casefold() and label.startswith(expected) for label in labels))

    def test_city_and_region_with_the_same_name_are_told_apart(self) -> None:
        vienna = [label for label in self.labels(("AT",)) if label.startswith("Vienna (")]
        self.assertEqual(len(vienna), 2)
        self.assertEqual(sum(label.endswith("· region") for label in vienna), 1)

    def test_countries_then_regions_then_bigger_cities_first(self) -> None:
        kinds = [places.get_place(value).get("kind") for value in places.place_options_for_countries(("DE",))]
        self.assertEqual(kinds[0], "country")
        self.assertEqual(kinds.index("city"), kinds.count("country") + kinds.count("region"))
        cities = [value for value in places.place_options_for_countries(("DE",)) if places.get_place(value).get("kind") == "city"]
        self.assertLess(cities.index(find("Munich")["id"]), cities.index(find("Freising")["id"]))

    def test_chip_label_shows_country_code_and_radius(self) -> None:
        self.assertEqual(places.chip_label(find("Munich"), 60), "Munich (DE) · +60 km")
        self.assertEqual(places.chip_label(find("Munich")), "Munich (DE)")
        self.assertEqual(places.chip_label(find("Germany", kind="country")), "Germany")


class JobLocationMatchingTests(unittest.TestCase):
    def test_local_and_transliterated_names(self) -> None:
        munich = find("Munich")
        self.assertTrue(matches("München, Bayern", [munich]))
        self.assertTrue(matches("Muenchen", [munich]))
        self.assertFalse(matches("Berlin", [munich]))

    def test_radius_around_a_city(self) -> None:
        munich = find("Munich")
        self.assertTrue(matches("Freising", [munich], {munich["id"]: 40}))
        self.assertFalse(matches("Freising", [munich], {munich["id"]: 10}))
        self.assertFalse(matches("Freising", [munich]))  # no radius: the city name only

    def test_region_and_country(self) -> None:
        bavaria = find("Bavaria", kind="region")
        self.assertTrue(matches("Regensburg", [bavaria]))
        self.assertFalse(matches("Ditzingen, Baden-Württemberg", [bavaria]))
        germany = find("Germany", kind="country")
        self.assertTrue(matches("Remote, DE", [germany]))
        self.assertTrue(matches("Hamburg", [germany]))
        self.assertFalse(matches("Wien", [germany]))

    def test_homonyms_in_different_countries(self) -> None:
        vienne_fr = find("Vienne", country="FR")
        self.assertTrue(matches("Vienne, Isère", [vienne_fr]))
        self.assertFalse(matches("Wien", [vienne_fr]))


if __name__ == "__main__":
    unittest.main()
