"""The swallow icon used to start Hirondesk: icon files, the macOS app, and the installers that create shortcuts."""

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "src" / "application_autopilot" / "resources" / "brand"
APPLET = ROOT / "src" / "application_autopilot" / "resources" / "macos" / "Hirondesk.applescript"


class IconFileTests(unittest.TestCase):
    def test_macos_icon_goes_from_small_to_retina_1024(self):
        with Image.open(BRAND / "hirondesk.icns") as icon:
            sizes = set(icon.info["sizes"])  # (width, height, scale)
        self.assertIn((512, 512, 2), sizes)  # 1024 px for Retina screens
        self.assertIn((128, 128, 1), sizes)
        self.assertIn((16, 16, 2), sizes)

    def test_windows_icon_has_small_and_large_sizes(self):
        with Image.open(BRAND / "hirondesk.ico") as icon:
            sizes = icon.info["sizes"]
        self.assertIn((16, 16), sizes)
        self.assertIn((256, 256), sizes)

    def test_linux_icon_is_a_square_png(self):
        with Image.open(BRAND / "hirondesk-icon-256.png") as icon:
            self.assertEqual((icon.format, icon.size), ("PNG", (256, 256)))


class MacAppTests(unittest.TestCase):
    def test_applet_starts_with_run_sh_and_stops_on_quit(self):
        text = APPLET.read_text(encoding="utf-8")
        for handler in ("on run", "on reopen", "on idle", "on quit", "continue quit"):
            self.assertIn(handler, text)
        self.assertIn("./run.sh >> .application-autopilot/hirondesk.log", text)
        self.assertIn('"kill " & dashboardPid', text)

    def test_installer_compiles_the_app_then_signs_it_after_adding_the_icon(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn('osacompile -s -o "$APP" "$ROOT/src/application_autopilot/resources/macos/Hirondesk.applescript"', text)
        icon, sign = text.index("hirondesk.icns"), text.index("codesign --force --sign -")
        self.assertLess(icon, sign)  # changing the bundle after signing would break the signature
        self.assertIn('"$SHORTCUT_TARGET"', text)  # the Desktop shortcut opens the app when there is one

    def test_app_is_not_committed(self):
        self.assertIn("Hirondesk.app/", (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines())

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("osacompile"), "osacompile is macOS only")
    def test_applet_compiles(self):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder) / "Hirondesk.app"
            subprocess.run(["osacompile", "-s", "-o", str(app), str(APPLET)], check=True)
            self.assertTrue((app / "Contents" / "Resources" / "applet.icns").exists())


class InstallerPathTests(unittest.TestCase):
    def test_icon_paths_in_installers_exist(self):
        for name, pattern in (("install.ps1", r"src\\application_autopilot\\resources\\brand\\([\w.-]+)"),
                              ("install.sh", r"src/application_autopilot/resources/(?:brand|macos)/([\w.-]+)")):
            found = re.findall(pattern, (ROOT / name).read_text(encoding="utf-8"))
            self.assertTrue(found, name)
            for file_name in found:
                self.assertTrue(list((ROOT / "src" / "application_autopilot" / "resources").rglob(file_name)), file_name)

    def test_shortcuts_are_offered_only_on_first_install_with_someone_to_answer(self):
        windows = (ROOT / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("if (-not $Update -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected)", windows)
        linux = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn('if [[ -t 0 && "$UPDATE" == "0" && "$(uname)" == "Linux" && ! -e "$MENU_FILE" ]]', linux)


if __name__ == "__main__":
    unittest.main()
