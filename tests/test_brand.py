"""The logo files the dashboard and README use are present and valid."""

from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "src" / "application_autopilot" / "resources" / "brand"


class BrandTests(unittest.TestCase):
    def test_logo_files_are_valid_svg_and_png(self):
        for name in ("hirondesk-icon-on-light.svg", "hirondesk-icon-on-dark.svg", "hirondesk-logo-on-light.svg", "hirondesk-logo-on-dark.svg"):
            root = ET.parse(BRAND / name).getroot()
            self.assertTrue(root.tag.endswith("svg"), name)
        self.assertEqual((BRAND / "hirondesk-icon-128.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_readme_points_at_existing_logos(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for name in ("hirondesk-logo-on-dark.svg", "hirondesk-logo-on-light.svg"):
            self.assertIn(f"src/application_autopilot/resources/brand/{name}", readme)

    def test_dashboard_embeds_the_sidebar_logo(self):
        sys.path.insert(0, str(ROOT / "src"))
        source = (ROOT / "src" / "application_autopilot" / "web.py").read_text(encoding="utf-8")
        self.assertIn('_brand_image("hirondesk-logo-on-dark.svg")', source)
        self.assertIn('BRAND_DIR / "hirondesk-icon-128.png"', source)


if __name__ == "__main__":
    unittest.main()
