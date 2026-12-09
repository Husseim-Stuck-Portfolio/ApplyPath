"""web.py runs as Streamlit's script: the modules it uses must never import it back."""

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "application_autopilot"


class WebLayoutTests(unittest.TestCase):
    def test_no_module_imports_web(self):
        offenders = []
        for path in sorted(PACKAGE.rglob("*.py")):
            if path.name == "web.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                           else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                names = [alias.name for alias in node.names] if isinstance(node, ast.ImportFrom) else []
                if "application_autopilot.web" in modules or (
                        isinstance(node, ast.ImportFrom) and node.module == "application_autopilot" and "web" in names):
                    offenders.append(str(path.relative_to(PACKAGE)))
        self.assertEqual(offenders, [])

    def test_pages_live_in_views(self):
        views = {path.stem for path in (PACKAGE / "views").glob("*.py")} - {"__init__"}
        self.assertTrue({"guide", "connections", "insights", "answers", "candidate", "sources", "skills", "application_desk", "job_overview", "discover", "pipeline", "infrastructure"} <= views)
        self.assertFalse((PACKAGE / "pages").exists(), "Streamlit would show a pages/ folder as extra pages")


if __name__ == "__main__":
    unittest.main()
