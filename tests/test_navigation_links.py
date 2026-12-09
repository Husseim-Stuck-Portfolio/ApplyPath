"""Every in-app link must open a real page (no web.py import: it starts the Streamlit app)."""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "application_autopilot"


def _module_constant(path: Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets = [node.target] if isinstance(node, ast.AnnAssign) else getattr(node, "targets", [])
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in {path.name}")


NAV_SECTIONS = _module_constant(SOURCE / "web_common.py", "NAV_SECTIONS")
PAGE_ALIASES = _module_constant(SOURCE / "web_common.py", "PAGE_ALIASES")
# every module that draws dashboard pages
PAGE_MODULES = (SOURCE / "web.py", SOURCE / "web_pages.py", *sorted((SOURCE / "views").glob("*.py")))
PAGE_NAMES = {name for _, pages in NAV_SECTIONS for name, _ in pages}
VALID = PAGE_NAMES | set(PAGE_ALIASES)

PATTERNS = (
    re.compile(r'_go_button\(ctx,\s*(?:f?"[^"]*"|[a-z_]+),\s*"([^"]+)"'),
    re.compile(r'_navigate\("([^"]+)"\)'),
    re.compile(r'on_click=(?:ctx\.navigate|_navigate),\s*args=\("([^"]+)",\)'),
    # Command center focus tiles end with: ..., tone, "Page", "Button label")
    re.compile(r', "([^"]+)", "(?:Open|See|Inspect|Prepare)[^"]*"\),'),
)


class NavigationLinkTests(unittest.TestCase):
    def test_every_link_target_is_a_page(self):
        found = []
        for path in PAGE_MODULES:
            text = path.read_text(encoding="utf-8")
            for pattern in PATTERNS:
                found += [(path.name, target) for target in pattern.findall(text)]
        self.assertGreater(len(found), 15)
        broken = [item for item in found if item[1] not in VALID]
        self.assertEqual(broken, [])

    def test_aliases_point_at_pages(self):
        self.assertTrue(set(PAGE_ALIASES.values()) <= PAGE_NAMES)

    def test_command_center_explains_every_page(self):
        guide = _module_constant(SOURCE / "web_pages.py", "PAGE_GUIDE")
        sections = _module_constant(SOURCE / "web_pages.py", "SECTION_GUIDE")
        self.assertEqual(set(guide), PAGE_NAMES)
        self.assertEqual(set(sections), {name for name, _ in NAV_SECTIONS} - {"Home"})


if __name__ == "__main__":
    unittest.main()
