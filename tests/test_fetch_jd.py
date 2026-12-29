"""Offline tests for job posting URL extraction, gate detection, and CLI integration."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from cv_tailor.cli import app
from cv_tailor.fetch_jd import detect_language, extract_job_from_html, fetch_job_url


JSON_LD_EN_HTML = """<!DOCTYPE html>
<html>
<head>
  <title>Junior .NET Backend Developer - Contoso Cloud</title>
  <script type="application/ld+json">
  {
    "@context": "https://schema.org/",
    "@type": "JobPosting",
    "title": "Junior .NET Backend Developer",
    "hiringOrganization": {"@type": "Organization", "name": "Contoso Cloud"},
    "jobLocation": {
      "@type": "Place",
      "address": {
        "@type": "PostalAddress",
        "addressLocality": "Mexico City",
        "addressCountry": "MX"
      }
    },
    "description": "<h2>About the Role</h2><p>We are looking for a Backend Developer to build scalable APIs with C# and .NET.</p><h3>Requirements</h3><ul><li>Hands-on experience with C#, ASP.NET Core, and SQL Server.</li><li>Familiarity with Clean Architecture, CQRS, and CI/CD pipelines.</li><li>Strong unit testing habits in an Agile Scrum team.</li></ul>"
  }
  </script>
  <!-- Harmless apply-form recaptcha script should NOT trigger a false block -->
  <script src="https://www.google.com/recaptcha/api.js"></script>
</head>
<body><main>Rendered page</main></body>
</html>
"""

JSON_LD_ES_GRAPH_HTML = """<!DOCTYPE html>
<html lang="es">
<head>
  <title>Desarrollador Full-Stack Junior | Soluciones MX</title>
  <script type="application/ld+json">
  {
    "@context": "https://schema.org",
    "@graph": [
      {"@type": "Organization", "name": "Soluciones MX"},
      {
        "@type": "JobPosting",
        "title": "Desarrollador Full-Stack Junior",
        "hiringOrganization": {"@type": "Organization", "name": "Soluciones MX"},
        "jobLocationType": "TELECOMMUTE",
        "description": "<h2>Descripción del puesto</h2><p>Buscamos un desarrollador con experiencia práctica en React, Next.js, C# y .NET para trabajar con nuestro equipo de ingeniería.</p><h3>Requisitos</h3><ul><li>Conocimientos en PostgreSQL, Supabase y APIs REST.</li><li>Experiencia en entornos ágiles Scrum y control de versiones con Git.</li><li>Inglés intermedio-avanzado para documentación técnica.</li></ul>"
      }
    ]
  }
  </script>
</head>
<body></body>
</html>
"""

SEMANTIC_HTML = """<!DOCTYPE html>
<html>
<head>
  <title>Software Engineer - Acme Tech</title>
  <meta property="og:title" content="Software Engineer at Acme Tech" />
</head>
<body>
  <header><nav>Home | Careers | Login</nav></header>
  <main>
    <h1>Software Engineer</h1>
    <p>Join Acme Tech to design and maintain reliable backend services and responsive web platforms for our enterprise customers across Latin America.</p>
    <h2>Responsibilities</h2>
    <ul>
      <li>Build and test RESTful APIs using C#, ASP.NET Core, and PostgreSQL.</li>
      <li>Collaborate with product and QA engineers in Agile Scrum sprints.</li>
      <li>Maintain CI/CD pipelines and resolve production incidents cleanly.</li>
    </ul>
  </main>
  <footer>Copyright 2026 Acme Tech</footer>
</body>
</html>
"""

SPA_SHELL_HTML = """<!DOCTYPE html>
<html>
<head><title>Careers</title></head>
<body><div id="root"></div><script src="/bundle.js"></script></body>
</html>
"""

CAPTCHA_HTML = """<!DOCTYPE html>
<html>
<head><title>Attention Required! | Cloudflare</title></head>
<body>
  <h1>Please verify you are human</h1>
  <p>Checking if the site connection is secure before proceeding.</p>
</body>
</html>
"""


def test_extract_json_ld_english_and_ignores_form_recaptcha() -> None:
    job = extract_job_from_html(JSON_LD_EN_HTML, "https://jobs.contoso.example/123")
    assert job.status == "ok"
    assert job.extraction_method == "json_ld"
    assert job.company == "Contoso Cloud"
    assert job.role_title == "Junior .NET Backend Developer"
    assert job.location == "Mexico City, MX"
    assert job.language == "en"
    assert "## About the Role" in job.description_md
    assert "- Hands-on experience with C#, ASP.NET Core, and SQL Server." in job.description_md


def test_extract_json_ld_graph_spanish_mixed_tech_terms() -> None:
    job = extract_job_from_html(JSON_LD_ES_GRAPH_HTML, "https://soluciones.example/vacante/9")
    assert job.status == "ok"
    assert job.extraction_method == "json_ld"
    assert job.company == "Soluciones MX"
    assert job.role_title == "Desarrollador Full-Stack Junior"
    assert job.location == "Remote"
    assert job.language == "es"
    assert "PostgreSQL, Supabase y APIs REST" in job.description_md


def test_extract_semantic_html_strips_nav_and_footer() -> None:
    job = extract_job_from_html(SEMANTIC_HTML, "https://acmetech.example/jobs/swe")
    assert job.status == "ok"
    assert job.extraction_method == "html_semantic"
    assert job.company == "Acme Tech"
    assert job.role_title == "Software Engineer"
    assert job.language == "en"
    assert "Home | Careers | Login" not in job.description_md
    assert "Copyright 2026" not in job.description_md
    assert "Build and test RESTful APIs" in job.description_md


def test_spa_shell_returns_needs_browser() -> None:
    job = extract_job_from_html(SPA_SHELL_HTML, "https://spa.example/jobs/42")
    assert job.status == "needs_browser"
    assert "JavaScript" in job.reason


def test_captcha_gate_returns_blocked() -> None:
    job = extract_job_from_html(CAPTCHA_HTML, "https://protected.example/job/1")
    assert job.status == "blocked"
    assert "verify you are human" in job.reason.lower() or "cloudflare" in job.reason.lower()


def test_detect_language_mixed_mexican_tech_jd() -> None:
    es_tech = (
        "Buscamos un Desarrollador Backend con experiencia en C#, .NET Core, ASP.NET, "
        "Clean Architecture, CQRS, SQL Server y Azure DevOps CI/CD para trabajar con nuestro equipo."
    )
    en_tech = (
        "We are looking for a Backend Developer with strong experience in C#, .NET Core, "
        "SQL Server, and Azure DevOps CI/CD pipelines to join our engineering team."
    )
    assert detect_language(es_tech) == "es"
    assert detect_language(en_tech) == "en"


def test_fetch_job_url_http_403_returns_blocked() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(403, text="Forbidden"))
    with httpx.Client(transport=transport) as client:
        job = fetch_job_url("https://linkedin.example/jobs/view/123", client=client)
    assert job.status == "blocked"
    assert "403" in job.reason


def test_fetch_job_url_invalid_scheme_returns_blocked() -> None:
    job = fetch_job_url("file:///etc/passwd")
    assert job.status == "blocked"
    assert "Invalid job URL" in job.reason


def test_cli_new_with_fetch_scaffolds_application(tmp_path: Path, monkeypatch) -> None:
    # Point CLI project root to isolated tmp_path and mock fetch_job_url
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    monkeypatch.setattr("cv_tailor.cli._default_project_root", lambda: tmp_path)
    sample_job = extract_job_from_html(JSON_LD_EN_HTML, "https://jobs.contoso.example/123")
    monkeypatch.setattr("cv_tailor.cli.fetch_job_url", lambda url: sample_job)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["new", "--job-url", "https://jobs.contoso.example/123", "--fetch", "--date", "2026-11-26"],
    )
    assert result.exit_code == 0, result.output
    app_dir = tmp_path / "applications" / "2026-11" / "contoso-cloud_junior-net-backend-developer"
    assert app_dir.exists()
    jd_md = (app_dir / "job_description.md").read_text(encoding="utf-8")
    assert "https://jobs.contoso.example/123" in jd_md
    assert "Clean Architecture, CQRS, and CI/CD pipelines" in jd_md


def test_detect_doc_label_and_work_mode() -> None:
    from cv_tailor.fetch_jd import detect_doc_label, detect_work_mode

    assert detect_doc_label("Please attach your resume in PDF format.") == "Resume"
    assert detect_doc_label("Envía tu CV actualizado para esta vacante.") == "CV"
    assert detect_doc_label("Por favor adjunta tu resume en inglés.") == "Resume"
    assert detect_work_mode("Modalidad: Híbrido en CDMX") == "Hybrid"
    assert detect_work_mode("100% Remote position") == "Remote"
    assert detect_work_mode("Trabajo presencial en oficina") == "On-site"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8765/api/applications",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
    ],
)
def test_fetch_job_url_blocks_ssrf_targets(bad_url: str) -> None:
    res = fetch_job_url(bad_url)
    assert res.status == "blocked"
    assert "ssrf" in res.reason.lower() or "blocked" in res.reason.lower()
