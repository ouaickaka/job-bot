"""ResourceAccess: CV documents and the local files that feed the matcher.

Markdown -> HTML (markdown-it-py, CommonMark) -> PDF (WeasyPrint, styled by assets/cv.css). The page count is taken from
the rendered document, so no PDF byte parsing is needed. WeasyPrint is imported lazily, so `jobbot --help` works on a
machine without Pango; the error is raised only when a CV is actually rendered.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pypdfium2 as pdfium
from markdown_it import MarkdownIt

from jobbot.contracts import JobBotError
from jobbot.utilities import config

log = logging.getLogger(__name__)
_markdown = MarkdownIt("commonmark").enable("table")


class RenderError(JobBotError):
    """A CV could not be rendered (missing Pango for WeasyPrint, bad markdown, missing stylesheet)."""


def check_assets() -> None:
    if not config.CV_CSS.exists():
        raise JobBotError(f"missing stylesheet {config.CV_CSS}")


def read_base_cv() -> str:
    if not config.CV_MARKDOWN.exists():
        raise JobBotError(f"base CV not found at {config.CV_MARKDOWN}")
    return config.CV_MARKDOWN.read_text()


def read_manual_application_log() -> str | None:
    """The hand-kept list of applications, or None when there is none."""
    return config.MANUAL_APPLICATION_LOG.read_text() if config.MANUAL_APPLICATION_LOG.exists() else None


def pdf_path_for(company: str, title: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", f"{company}_{title}")[:70].strip("_")
    return config.CVS_DIR / f"Kaka_Patel_CV_{slug}.pdf"


def to_html(markdown: str) -> str:
    body = _markdown.render(markdown)
    return f"<!doctype html><html><head><meta charset='utf-8'><title>Kaka Patel CV</title></head><body>{body}</body></html>"


def render_pdf(markdown: str, pdf_path: Path) -> int:
    """Write the CV as a PDF (and its markdown source beside it). Returns the page count of what was written."""
    try:
        from weasyprint import CSS, HTML  # lazy: needs the Pango system library
    except (ImportError, OSError) as exc:
        raise RenderError(f"WeasyPrint is unavailable ({exc}); install Pango, see README.md") from exc
    try:
        document = HTML(string=to_html(markdown)).render(stylesheets=[CSS(filename=str(config.CV_CSS))])
    except Exception as exc:
        raise RenderError(f"CV render failed: {exc}") from exc
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.with_suffix(".md").write_text(markdown)
    document.write_pdf(str(pdf_path))
    return len(document.pages)


def extract_text(pdf_path: Path) -> str:
    """Text as an ATS would read it (pypdfium2). Used as a self-check on the rendered CV."""
    document = pdfium.PdfDocument(str(pdf_path))
    try:
        return "\n".join(document[i].get_textpage().get_text_range() for i in range(len(document)))
    finally:
        document.close()
