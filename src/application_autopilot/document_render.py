"""Render reviewed Markdown CVs and motivation letters to print-ready HTML and PDF.

Claude's queued drafts are Markdown, because the headless drafting run has
file tools only (no shell, so no .docx/.pdf tooling). After the user reviews
and approves a draft, Autopilot renders it locally:

1. Markdown → escaped HTML (no raw HTML is passed through, links must be
   http(s) or mailto) with a clean A4 template for a CV or a letter.
2. HTML → PDF with the first engine available: a Chromium-family browser in
   headless print mode (keeps a real text layer for ATS), WeasyPrint, or fpdf2.

The HTML file is always written beside the PDF so the user can also open it
and use the browser's Print → Save as PDF.
"""

from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BROWSER_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Arc.app/Contents/MacOS/Arc",
)
BROWSER_COMMANDS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")

CSS = {
    "resume": """
      @page { size: A4; margin: 15mm 16mm 14mm; }
      body { font-family: -apple-system, "Helvetica Neue", Arial, sans-serif; color: #1b2733; font-size: 10.4pt; line-height: 1.38; }
      h1 { font-size: 21pt; margin: 0 0 2pt; letter-spacing: -.3pt; color: #102a43; }
      h1 + p { margin: 0 0 3pt; color: #486581; font-size: 9.6pt; }
      h2 { font-size: 11.2pt; text-transform: uppercase; letter-spacing: .9pt; color: #16707a; border-bottom: 1.2pt solid #c8dde3; padding-bottom: 2pt; margin: 12pt 0 5pt; }
      h3 { font-size: 10.6pt; margin: 8pt 0 2pt; color: #102a43; }
      p { margin: 0 0 5pt; }
      ul { margin: 2pt 0 6pt 14pt; padding: 0; }
      li { margin: 0 0 2pt; }
      strong { color: #102a43; }
      a { color: #16707a; text-decoration: none; }
    """,
    "letter": """
      @page { size: A4; margin: 22mm 22mm 20mm; }
      body { font-family: -apple-system, "Helvetica Neue", Arial, sans-serif; color: #1b2733; font-size: 11pt; line-height: 1.5; }
      h1 { font-size: 16pt; margin: 0 0 2pt; color: #102a43; }
      h2, h3 { font-size: 11.5pt; margin: 12pt 0 6pt; color: #102a43; }
      p { margin: 0 0 9pt; }
      ul { margin: 0 0 9pt 16pt; padding: 0; }
      a { color: #16707a; text-decoration: none; }
    """,
}


class RenderError(RuntimeError):
    pass


def _inline(text: str) -> str:
    """Escape, then apply **bold**, *italic*, `code` and safe [links](url)."""
    escaped = html.escape(text, quote=True)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", escaped)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)

    def link(match: re.Match) -> str:
        label, url = match.group(1), html.unescape(match.group(2))
        if re.match(r"^(https?://|mailto:)", url, re.IGNORECASE):
            return f'<a href="{html.escape(url, quote=True)}">{label}</a>'
        return label

    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, escaped)


def markdown_to_html_body(markdown: str) -> str:
    lines = markdown.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    paragraph: list[str] = []
    in_list = False

    def flush_paragraph() -> None:
        if paragraph:
            out.append("<p>" + "<br>".join(_inline(line) for line in paragraph) + "</p>")
            paragraph.clear()

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            close_list()
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        bullet = re.match(r"^[-*•]\s+(.*)$", stripped)
        if heading:
            flush_paragraph()
            close_list()
            level = min(3, len(heading.group(1)))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif bullet:
            flush_paragraph()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(bullet.group(1))}</li>")
        elif re.match(r"^(-{3,}|_{3,}|\*{3,})$", stripped):
            flush_paragraph()
            close_list()
        else:
            close_list()
            paragraph.append(stripped)
    flush_paragraph()
    close_list()
    return "\n".join(out)


def markdown_to_html(markdown: str, kind: str = "resume", title: str = "") -> str:
    style = CSS.get(kind, CSS["resume"])
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<title>{html.escape(title or kind.title())}</title><style>{style}</style></head><body>"
        f"{markdown_to_html_body(markdown)}</body></html>"
    )


def find_browser() -> str | None:
    override = os.environ.get("APPLICATION_AUTOPILOT_PDF_BROWSER", "").strip()
    if override and Path(override).is_file():
        return override
    for candidate in BROWSER_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    for command in BROWSER_COMMANDS:
        found = shutil.which(command)
        if found:
            return found
    return None


def available_engine() -> str:
    if find_browser():
        return "browser"
    try:
        import weasyprint  # type: ignore  # noqa: F401
        return "weasyprint"
    except Exception:
        pass
    try:
        import fpdf  # type: ignore  # noqa: F401
        return "fpdf2"
    except Exception:
        pass
    return ""


def _browser_pdf(html_path: Path, pdf_path: Path, browser: str) -> None:
    with tempfile.TemporaryDirectory(prefix="autopilot-pdf-profile-") as profile:
        command = [
            browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-background-networking", "--no-pdf-header-footer",
            f"--user-data-dir={profile}", f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri(),
        ]
        if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
            command.insert(1, "--no-sandbox")
        try:
            subprocess.run(command, capture_output=True, timeout=90, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RenderError(f"The browser could not print the PDF: {exc}") from exc
    if not pdf_path.is_file() or not pdf_path.read_bytes()[:5] == b"%PDF-":
        raise RenderError("The browser did not produce a PDF.")


def _fpdf_pdf(markdown: str, pdf_path: Path) -> None:
    from fpdf import FPDF  # type: ignore

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, margin=15)
    pdf.add_page()
    font = "Helvetica"
    for candidate in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(candidate).is_file():
            pdf.add_font("Body", "", candidate)
            font = "Body"
            break
    pdf.set_font(font, size=10.5)
    for raw in markdown.splitlines():
        line = re.sub(r"[*`]", "", raw.rstrip())
        if font == "Helvetica":
            line = line.encode("latin-1", "replace").decode("latin-1")
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            pdf.set_font(font, size={1: 17, 2: 12.5}.get(len(heading.group(1)), 11))
            pdf.multi_cell(0, 7, heading.group(2))
            pdf.set_font(font, size=10.5)
        elif line.strip():
            pdf.multi_cell(0, 5.4, re.sub(r"^[-•]\s+", "• " if font != "Helvetica" else "- ", line.strip()))
        else:
            pdf.ln(2.5)
    pdf.output(str(pdf_path))


def render_markdown_pdf(markdown: str, pdf_path: str | Path, kind: str = "resume", title: str = "") -> tuple[Path, Path, str]:
    """Write ``<name>.html`` and ``<name>.pdf``; return (pdf, html, engine)."""
    if not markdown.strip():
        raise RenderError("The draft is empty.")
    pdf_path = Path(pdf_path)
    pdf_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    html_path = pdf_path.with_suffix(".html")
    html_path.write_text(markdown_to_html(markdown, kind, title), encoding="utf-8")
    try:
        html_path.chmod(0o600)
    except OSError:
        pass
    browser = find_browser()
    if browser:
        _browser_pdf(html_path, pdf_path, browser)
        engine = "browser"
    else:
        try:
            from weasyprint import HTML  # type: ignore

            HTML(filename=str(html_path)).write_pdf(str(pdf_path))
            engine = "weasyprint"
        except ImportError:
            try:
                _fpdf_pdf(markdown, pdf_path)
                engine = "fpdf2"
            except ImportError as exc:
                raise RenderError(
                    "No PDF engine found. Install Google Chrome (or Chromium/Edge/Brave), or run `pip install fpdf2`. "
                    f"The print-ready HTML was saved: {html_path}"
                ) from exc
    try:
        pdf_path.chmod(0o600)
    except OSError:
        pass
    return pdf_path, html_path, engine
