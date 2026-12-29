"""HTML template rendering and headless Chromium PDF generation."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from cv_tailor.formatting import (
    SECTION_LABELS,
    display_url,
    format_date_range,
    format_iso_date,
    format_ym,
)
from cv_tailor.schema import CoverLetter, TailoredCV

TEMPLATES_DIR = Path(__file__).parent / "templates"


def _jinja_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals["format_date_range"] = format_date_range
    env.globals["format_ym"] = format_ym
    env.globals["display_url"] = display_url
    return env


def render_resume_html(cv: TailoredCV) -> str:
    """Render a TailoredCV into semantic, ATS-friendly HTML."""
    env = _jinja_env()
    template = env.get_template("resume.html")
    lang = cv.meta.language
    return template.render(
        cv=cv,
        lang=lang,
        labels=SECTION_LABELS[lang],
        contact_links=cv.contact.links.as_ordered_pairs(),
    )


def render_cover_letter_html(cv: TailoredCV, letter: CoverLetter) -> str:
    """Render a CoverLetter with matching resume header into clean HTML."""
    env = _jinja_env()
    template = env.get_template("cover_letter.html")
    lang = letter.meta.language
    return template.render(
        cv=cv,
        letter=letter,
        lang=lang,
        formatted_date=format_iso_date(letter.meta.date, lang),
        contact_links=cv.contact.links.as_ordered_pairs(),
    )


def find_chromium_binary() -> str:
    """Locate a locally installed Chromium-family browser."""
    for candidate in ("chromium", "chromium-browser", "google-chrome", "brave"):
        found = shutil.which(candidate)
        if found:
            return found
    raise RuntimeError(
        "No Chromium-compatible browser found on PATH (checked: chromium, google-chrome, brave)."
    )


def html_to_pdf(html_content: str, output_pdf: Path) -> Path:
    """Convert an HTML document to a selectable-text PDF via headless Chromium."""
    browser = find_chromium_binary()
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cv_tailor_") as tmpdir:
        tmp_path = Path(tmpdir)
        html_file = tmp_path / "document.html"
        profile_dir = tmp_path / "chrome_profile"
        xdg_config = tmp_path / "xdg_config"
        xdg_cache = tmp_path / "xdg_cache"
        xdg_data = tmp_path / "xdg_data"
        for d in (profile_dir, xdg_config, xdg_cache, xdg_data):
            d.mkdir(parents=True, exist_ok=True)
        html_file.write_text(html_content, encoding="utf-8")

        env = os.environ.copy()
        env["HOME"] = str(tmp_path)
        env["XDG_CONFIG_HOME"] = str(xdg_config)
        env["XDG_CACHE_HOME"] = str(xdg_cache)
        env["XDG_DATA_HOME"] = str(xdg_data)

        base_args = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--disable-software-rasterizer",
            "--disable-extensions",
            "--disable-crash-reporter",
            "--disable-breakpad",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile_dir}",
            "--no-pdf-header-footer",
            f"--print-to-pdf={output_pdf.resolve()}",
            html_file.resolve().as_uri(),
        ]

        proc = subprocess.run(
            base_args,
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )

        # Fallback for container/sandboxed environments where Chromium userns sandbox is restricted
        if proc.returncode != 0 or not output_pdf.exists() or output_pdf.stat().st_size == 0:
            fallback_args = [
                browser,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--disable-crash-reporter",
                "--disable-breakpad",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={profile_dir}",
                "--no-pdf-header-footer",
                f"--print-to-pdf={output_pdf.resolve()}",
                html_file.resolve().as_uri(),
            ]
            proc2 = subprocess.run(
                fallback_args,
                env=env,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            if proc2.returncode != 0 or not output_pdf.exists() or output_pdf.stat().st_size == 0:
                raise RuntimeError(
                    f"Headless browser PDF generation failed (exit {proc2.returncode}).\n"
                    f"stderr: {proc2.stderr.strip() or proc.stderr.strip()}"
                )

    return output_pdf


def render_resume_pdf(cv: TailoredCV, output_pdf: Path) -> Path:
    return html_to_pdf(render_resume_html(cv), output_pdf)


def render_cover_letter_pdf(cv: TailoredCV, letter: CoverLetter, output_pdf: Path) -> Path:
    return html_to_pdf(render_cover_letter_html(cv, letter), output_pdf)
