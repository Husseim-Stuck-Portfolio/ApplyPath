"""ATS parseability and keyword-coverage check for reviewed PDFs.

Inspired by the ai-job-search ATS step: extract the PDF's text layer the way an
applicant-tracking system would, confirm the contact details are machine
readable, and measure which skills named in the posting appear in the
document. Skills that are missing *and* lack CV evidence are reported as gaps
to be honest about; they are never suggested as text to add.

Extraction uses ``pypdf`` when installed, otherwise the ``pdftotext`` command.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from application_autopilot.skill_intelligence import SKILL_ALIASES


def _phrase_present(phrase: str, text: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase.casefold()) + r"(?![a-z0-9])", text) is not None


def extract_pdf_text(content: bytes) -> tuple[str, int | None, str]:
    """Return (text, page_count, method). Raises ValueError when no extractor works."""
    if not content.startswith(b"%PDF-"):
        raise ValueError("This file is not a PDF.")
    try:
        from io import BytesIO

        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(BytesIO(content))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(pages), len(pages), "pypdf"
    except ImportError:
        pass
    except Exception as exc:  # pypdf raises many specific errors
        raise ValueError(f"The PDF could not be read: {exc}") from exc
    binary = shutil.which("pdftotext")
    if not binary:
        raise ValueError("Install the optional ATS support with `pip install -e '.[ats]'` (pypdf) or Poppler's pdftotext.")
    with tempfile.TemporaryDirectory(prefix="ats-") as folder:
        source = Path(folder) / "document.pdf"
        source.write_bytes(content)
        result = subprocess.run([binary, "-layout", str(source), "-"], capture_output=True, timeout=60, check=False)
        if result.returncode != 0:
            raise ValueError("pdftotext could not read this PDF.")
        text = result.stdout.decode("utf-8", errors="replace")
    # pdftotext ends every page, including the last, with a form feed.
    pages = max(1, text.count("\f")) if text.strip() else None
    return text, pages, "pdftotext"


def ats_report(pdf_text: str, *, page_count: int | None, match_result: dict, contact: dict, kind: str = "resume") -> dict:
    """Compare extracted text with posting skills and saved contact fields.

    ``contact`` is the local application profile. Values are only used for
    presence checks and are never included in the report.
    """
    text = " ".join(pdf_text.split())
    lowered = text.casefold()
    words = len(text.split())
    checks: list[dict] = []

    checks.append({
        "check": "Text layer",
        "ok": words >= 80,
        "detail": f"{words} words extracted" if words else "No selectable text: an ATS may see an empty document (scanned image?).",
    })
    email = str(contact.get("email") or "").strip().casefold()
    if email:
        checks.append({"check": "Email readable", "ok": email in lowered, "detail": "Saved email found in text" if email in lowered else "Saved email not found in the extracted text"})
    else:
        found = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
        checks.append({"check": "Email readable", "ok": bool(found), "detail": "An email address is present" if found else "No email address found"})
    phone = re.sub(r"\D", "", str(contact.get("phone") or ""))
    if phone:
        digits = re.sub(r"\D", "", text)
        tail = phone[-7:]
        checks.append({"check": "Phone readable", "ok": tail in digits, "detail": "Saved phone number found" if tail in digits else "Saved phone number not found"})
    name = str(contact.get("full_name") or " ".join(part for part in (contact.get("first_name"), contact.get("last_name")) if part) or "").strip()
    if name:
        head = lowered[:400]
        name_ok = all(part.casefold() in head for part in name.split())
        checks.append({"check": "Name at the top", "ok": name_ok, "detail": "Name appears in the first lines" if name_ok else "Name not found near the start; check reading order"})
    if page_count:
        expected = (1, 2) if kind == "resume" else (1, 1)
        checks.append({
            "check": "Page count",
            "ok": expected[0] <= page_count <= expected[1],
            "detail": f"{page_count} page(s); typical target is {expected[0]}–{expected[1]}" if kind == "resume" else f"{page_count} page(s); a letter is usually one page",
        })
    odd = sum(1 for character in text if ord(character) == 0xFFFD) + len(re.findall(r"\(cid:\d+\)", text))
    checks.append({"check": "Clean characters", "ok": odd == 0, "detail": "No unreadable characters" if odd == 0 else f"{odd} unreadable character(s) or (cid:) glyph(s): possible font/encoding issue"})
    # ai-job-search verify_pdf --ascii-dates: a year joined to a typographic dash is dropped by some ATS importers (Workday)
    dashed = re.findall(r"(?<!\d)(?:19|20)\d{2}\s*[\u2010-\u2015\u2212]\s*(?:(?:19|20)\d{2}|[A-Za-zÄÖÜäöü]{3,})", pdf_text)
    if kind == "resume":
        checks.append({"check": "ASCII date ranges", "ok": not dashed,
                       "detail": "Date ranges use a plain hyphen" if not dashed else f"{len(dashed)} date range(s) use a typographic dash (e.g. “{dashed[0]}”); some ATS importers drop those dates. Use 2023 - 2024."})

    covered: list[str] = []
    addable: list[str] = []
    gaps: list[str] = []
    requirements = match_result.get("skill_requirements", []) if match_result.get("available") else []
    for item in requirements:
        aliases = SKILL_ALIASES.get(item["skill"], (item["skill"],))
        if any(_phrase_present(alias, lowered) for alias in aliases):
            covered.append(item["skill"])
        elif item.get("in_selected_cv"):
            addable.append(item["skill"])
        else:
            gaps.append(item["skill"])
    total = len(requirements)
    coverage = round(100 * len(covered) / total) if total else None
    passed = sum(1 for check in checks if check["ok"])
    return {
        "checks": checks,
        "checks_passed": passed,
        "checks_total": len(checks),
        "coverage_percent": coverage,
        "covered": covered,
        "supported_but_missing": addable,
        "gaps": gaps,
        "word_count": words,
        "note": "Supported-but-missing skills already appear in your CV evidence and could be mentioned if accurate. Gaps have no CV evidence; do not add them.",
    }
