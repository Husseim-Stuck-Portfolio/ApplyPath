"""Updates skip the dependency reinstall when only the version changed; a new page opens at its top."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
FINGERPRINT = ROOT / "src" / "application_autopilot" / "dependency_fingerprint.py"
WEB = str(ROOT / "src" / "application_autopilot" / "web.py")

PYPROJECT = """[project]
name = "hirondesk"
version = "{version}"
description = "{description}"
dependencies = [{dependencies}]

[project.scripts]
hirondesk = "application_autopilot.cli:main"
"""


class DependencyFingerprintTests(unittest.TestCase):
    def fingerprint(self, version="0.2.3", description="x", dependencies='"streamlit>=1.49"') -> str:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pyproject.toml"
            path.write_text(PYPROJECT.format(version=version, description=description, dependencies=dependencies), encoding="utf-8")
            # run as the installers do: a standalone script, before the package is installed
            return subprocess.run([sys.executable, str(FINGERPRINT), str(path)], capture_output=True, text=True, check=True).stdout.strip()

    def test_a_new_version_alone_keeps_the_fingerprint(self):
        self.assertEqual(self.fingerprint(version="0.2.3"), self.fingerprint(version="0.2.4", description="y"))

    def test_a_dependency_change_changes_it(self):
        self.assertNotEqual(self.fingerprint(), self.fingerprint(dependencies='"streamlit>=1.50"'))
        self.assertNotEqual(self.fingerprint(), self.fingerprint(dependencies='"streamlit>=1.49", "requests"'))

    def test_the_real_pyproject_has_one(self):
        self.assertRegex(subprocess.run([sys.executable, str(FINGERPRINT), str(ROOT / "pyproject.toml")],
                                        capture_output=True, text=True, check=True).stdout.strip(), r"^[0-9a-f]{64}$")

    def test_installers_use_it_and_never_skip_on_an_empty_fingerprint(self):
        bash = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("src/application_autopilot/dependency_fingerprint.py pyproject.toml", bash)
        self.assertIn('-n "$FINGERPRINT"', bash)
        powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("dependency_fingerprint.py", powershell)
        self.assertIn("$Update -and $Fingerprint -and", powershell)


class ScrollToTopTests(unittest.TestCase):
    def test_each_page_change_scrolls_once_and_a_rerun_does_not(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": folder}):
            app = AppTest.from_file(WEB, default_timeout=120)
            app.run()
            self.assertFalse(app.exception, [item.value for item in app.exception])
            self.assertEqual(app.session_state["scroll_to_top_count"], 1)  # first page
            app.button(key="nav_answer-library").click().run()
            self.assertEqual(app.session_state["scroll_to_top_count"], 2)
            app.run()  # same page again
            self.assertEqual(app.session_state["scroll_to_top_count"], 2)


if __name__ == "__main__":
    unittest.main()
