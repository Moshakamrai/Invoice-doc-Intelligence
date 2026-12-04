"""Renders a GeneratedInvoice (eval/invoice_data.py) to a digital PDF using
a Jinja2 HTML template and Playwright's headless Chromium. This is the
only place in eval/ that depends on a browser binary."""

import tempfile
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import Browser, sync_playwright

TEMPLATES_DIR = Path(__file__).parent / "templates"

_TEMPLATE_FILES = {
    "A": "template_a.html",
    "B": "template_b.html",
    "C": "template_c.html",
    "D": "template_d.html",
    "E": "template_e.html",
}

_env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)))


def render_html(template_id: str, fields: dict) -> str:
    template = _env.get_template(_TEMPLATE_FILES[template_id])
    return template.render(**fields)


class PdfRenderer:
    """Wraps one Playwright browser instance across many render calls —
    launching a new browser per invoice would dominate generator runtime."""

    def __init__(self) -> None:
        self._playwright = sync_playwright().start()
        self.browser: Browser = self._playwright.chromium.launch()

    def render_to_pdf(self, template_id: str, fields: dict, out_path: Path) -> None:
        html = render_html(template_id, fields)
        page = self.browser.new_page()
        try:
            # Written into the templates dir itself (not a random temp dir) so
            # the HTML's relative `@import url('base.css')` resolves via a
            # real file:// navigation instead of needing a base_url param
            # that Page.set_content() in this Playwright version doesn't have.
            with tempfile.NamedTemporaryFile(
                "w", suffix=".html", dir=TEMPLATES_DIR, delete=False, encoding="utf-8"
            ) as tmp:
                tmp.write(html)
                tmp_path = Path(tmp.name)
            try:
                page.goto(tmp_path.as_uri())
                out_path.parent.mkdir(parents=True, exist_ok=True)
                page.pdf(path=str(out_path), format="A4", print_background=True)
            finally:
                tmp_path.unlink(missing_ok=True)
        finally:
            page.close()

    def close(self) -> None:
        self.browser.close()
        self._playwright.stop()

    def __enter__(self) -> "PdfRenderer":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
