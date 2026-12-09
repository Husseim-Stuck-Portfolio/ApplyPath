"""Discover page settings are saved when the user changes them, never because another tab shows older values.

Each AppTest is one browser tab (one session). A tab left open from an earlier launch keeps its old widget
values and sends them again when it reconnects; it must not overwrite what was chosen in another tab.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import re
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from streamlit.testing.v1 import AppTest  # noqa: E402

from application_autopilot import update  # noqa: E402

WEB = str(Path(__file__).resolve().parents[1] / "src" / "application_autopilot" / "web.py")


class DiscoverSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def tab(self) -> AppTest:
        app = AppTest.from_file(WEB, default_timeout=60)
        app.session_state["autopilot_page"] = "Discover jobs"
        app.run()
        self.assertFalse(app.exception, [item.value for item in app.exception])
        return app

    def saved(self) -> dict:
        return json.loads((Path(self.tmp.name) / "dashboard_settings.json").read_text(encoding="utf-8"))

    def choose_in(self, app: AppTest) -> None:
        app.multiselect(key="discovery_role_families").set_value(["gis-geodata"]).run()
        app.multiselect(key="discovery_search_countries").set_value(["DE", "AT"]).run()
        app.radio(key="discovery_work_mode").set_value("onsite_remote").run()

    def test_every_family_at_once_shows_each_phrase_once(self):
        # Two families list "Data Scientist" and "Data scientist": one checkbox, not a duplicate-key crash.
        from application_autopilot.search_preferences import load_role_families

        app = self.tab()
        app.multiselect(key="discovery_role_families").set_value([str(item["id"]) for item in load_role_families()]).run()
        self.assertFalse(app.exception, [item.value for item in app.exception])
        labels = [box.label.casefold() for box in app.checkbox if box.key and box.key.startswith("scan_term")]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertIn("data scientist", labels)

    def phrases(self, app: AppTest) -> list[str]:
        return [box.label for box in app.checkbox if box.key and box.key.startswith("scan_term")]

    def test_countries_choose_the_languages_of_family_titles(self):
        app = self.tab()
        app.multiselect(key="discovery_search_countries").set_value(["DE"]).run()
        app.multiselect(key="discovery_role_families").set_value(["data-analytics"]).run()
        self.assertIn("Datenanalyst", self.phrases(app))
        self.assertNotIn("Analyste de données", self.phrases(app))
        self.assertIn("Datenanalyst", self.saved()["selected_search_phrases"])

        app.multiselect(key="discovery_search_countries").set_value(["FR"]).run()
        self.assertFalse(app.exception, [item.value for item in app.exception])
        self.assertIn("Analyste de données", self.phrases(app))
        self.assertNotIn("Datenanalyst", self.phrases(app))
        saved = self.saved()["selected_search_phrases"]
        self.assertIn("Analyste de données", saved)  # the new language's titles come ticked
        self.assertNotIn("Datenanalyst", saved)

    def test_an_old_tab_does_not_overwrite_choices_made_in_another_tab(self):
        old_tab = self.tab()
        new_tab = self.tab()
        self.choose_in(new_tab)
        chosen = self.saved()
        self.assertEqual(chosen["selected_role_families"], ["gis-geodata"])
        self.assertEqual(chosen["search_countries"], ["DE", "AT"])
        self.assertEqual(chosen["work_mode"], "onsite_remote")

        old_tab.run()  # the old tab reruns (for example when it reconnects after a restart) without any change
        after = self.saved()
        for key in ("selected_role_families", "search_countries", "work_mode", "selected_search_phrases", "selected_search_sources"):
            self.assertEqual(after.get(key), chosen.get(key), key)

    def test_a_change_in_one_tab_only_saves_that_change(self):
        old_tab = self.tab()
        new_tab = self.tab()
        self.choose_in(new_tab)
        old_tab.radio(key="discovery_work_mode").set_value("remote_anywhere").run()
        after = self.saved()
        self.assertEqual(after["work_mode"], "remote_anywhere")
        self.assertEqual(after["selected_role_families"], ["gis-geodata"])
        self.assertEqual(after["search_countries"], ["DE", "AT"])

    def test_choices_come_back_after_a_restart(self):
        self.choose_in(self.tab())
        restarted = self.tab()
        self.assertEqual(restarted.multiselect(key="discovery_role_families").value, ["gis-geodata"])
        self.assertEqual(restarted.multiselect(key="discovery_search_countries").value, ["DE", "AT"])
        self.assertEqual(restarted.radio(key="discovery_work_mode").value, "onsite_remote")



class SidebarFooterTests(DiscoverSettingsTests):
    """Version, Check for updates and Quit at the bottom of the sidebar."""

    @staticmethod
    def footer_texts(app) -> list[str]:
        """The centred lines at the bottom of the sidebar (version, update message)."""
        return [re.sub(r"<[^>]+>", "", item.value) for item in app.sidebar.markdown if "ap-sidebar-meta" in item.value]


    def sidebar_buttons(self, app: AppTest) -> list[str]:
        return [button.label for button in app.sidebar.button]

    def test_development_copy_shows_quit_but_no_update_check(self):
        with mock.patch.object(update, "installed_version", return_value=None):
            app = self.tab()
        self.assertIn("Hirondesk · development copy", self.footer_texts(app))
        self.assertIn("Quit", self.sidebar_buttons(app))
        self.assertNotIn("Check for updates", self.sidebar_buttons(app))

    def test_quit_asks_for_confirmation_first(self):
        app = self.tab()
        app.sidebar.button(key="sidebar_quit").click().run()
        self.assertIn("Stop", self.sidebar_buttons(app))
        app.sidebar.button(key="sidebar_quit_cancel").click().run()
        self.assertNotIn("Stop", self.sidebar_buttons(app))  # Stop itself ends the process, so it is not clicked here

    def check_now(self, releases):
        with mock.patch.dict(os.environ, {update.FAKE_VERSION_VARIABLE: "v0.1.0"}), \
                mock.patch.object(update, "fetch_releases", return_value=update.clean_releases(releases)):
            app = self.tab()
            self.assertIn("Hirondesk v0.1.0", self.footer_texts(app))
            app.sidebar.button(key="sidebar_check_updates").click().run()
        return app

    def test_check_for_updates_shows_the_banner_even_before_the_daily_check_is_turned_on(self):
        app = self.check_now([{"tag_name": "v0.2.0", "name": "Hirondesk v0.2.0", "body": "New"}])
        self.assertTrue(any("Hirondesk v0.2.0 is out" in item.value for item in app.markdown))
        self.assertIn("Hirondesk v0.2.0 is out: see the banner above.", self.footer_texts(app))

    def test_check_for_updates_when_up_to_date(self):
        app = self.check_now([{"tag_name": "v0.1.0", "name": "Hirondesk v0.1.0", "body": ""}])
        self.assertIn("You have the latest version.", self.footer_texts(app))
        self.assertFalse(any("is out" in item.value for item in app.markdown))


if __name__ == "__main__":
    unittest.main()
