"""End-to-end bilingual PDF + DOCX pipeline and archive tracker tests."""

from __future__ import annotations

import csv
from pathlib import Path

from docx import Document
from pypdf import PdfReader

from cv_tailor.archive import create_application, sync_index
from cv_tailor.render_docx import render_cover_letter_docx, render_resume_docx
from cv_tailor.render_pdf import render_cover_letter_pdf, render_resume_pdf
from cv_tailor.schema import CoverLetter, TailoredCV, load_master_cv
from cv_tailor.verify import expected_resume_headers, verify_cover_letter, verify_pdf, verify_tailored_cv

from test_verify import MASTER_PATH, _sample_en_tailored_dict


def _sample_en_cover_letter() -> CoverLetter:
    return CoverLetter.model_validate(
        {
            "meta": {
                "company": "Contoso Cloud",
                "role_title": "Junior .NET Backend Developer",
                "language": "en",
                "date": "2026-11-26",
            },
            "recipient": "Hiring Team",
            "salutation": "Dear Hiring Team,",
            "opening": (
                "I am writing to express my strong interest in the Junior .NET Backend Developer "
                "role at Contoso Cloud. As a Software Engineering graduate specializing in C#, "
                ".NET, and relational database architecture, I enjoy building maintainable backend "
                "services that solve real operational needs."
            ),
            "body_paragraphs": [
                (
                    "During my Software Developer internship at Northstar Logistics Systems, I designed, coded, and "
                    "unit-tested scalable backend components for an Operations Management Platform "
                    "using C#, .NET, Clean Architecture, and CQRS. Beyond feature development, I "
                    "helped configure Azure DevOps CI/CD pipelines and provided L3 technical support "
                    "to resolve complex operational incidents."
                ),
                (
                    "Earlier at CloudBridge Solutions and Brightleaf Digital Studio, I built web components in Blazor WebAssembly, "
                    "integrated backend REST APIs with NSwag, and delivered a responsive Next.js/React "
                    "platform with Server-Side Rendering. Working across Agile (Scrum) teams has taught "
                    "me to communicate clearly in both English (C1) and Spanish and keep code quality "
                    "high through peer reviews and unit testing."
                ),
            ],
            "closing": (
                "I am immediately available for full-time roles in Austin, hybrid, or remote, "
                "and would welcome the opportunity to discuss how my .NET and full-stack foundation "
                "can contribute to Contoso Cloud."
            ),
            "sign_off": "Sincerely,",
        }
    )


def _sample_es_tailored_cv() -> TailoredCV:
    return TailoredCV.model_validate(
        {
            "meta": {
                "company": "Soluciones Ágiles MX",
                "role_title": "Desarrollador Full-Stack Junior",
                "language": "es",
                "date": "2026-11-26",
            },
            "contact": {
                "full_name": "Alex Rivera",
                "email": "alex.rivera@example.com",
                "phone": "+1 555 010 2030",
                "location": "San José, Costa Rica",
                "links": {
                    "portfolio": "https://alexrivera.example.dev/",
                    "github": "https://github.com/alexrivera-dev",
                    "linkedin": "https://www.linkedin.com/in/alexrivera-dev",
                },
            },
            "headline": "Desarrollador Full-Stack",
            "summary": (
                "Ingeniero en Desarrollo y Gestión de Software con experiencia práctica desarrollando "
                "aplicaciones web responsivas en React y Next.js junto con APIs backend escalables en "
                "C#, .NET (ASP.NET Core), SQL Server, PostgreSQL y Supabase. Experiencia en Clean "
                "Architecture, CQRS, CI/CD en Azure DevOps y metodologías Ágiles (Scrum). Inglés C1."
            ),
            "skills": [
                {
                    "category": "Frontend Web",
                    "items": ["React", "Next.js", "TypeScript", "JavaScript", "SSR", "HTML5", "CSS3", "Diseño Responsivo"],
                },
                {
                    "category": "Backend y Bases de Datos",
                    "items": ["C#", ".NET", "ASP.NET Core", "APIs REST", "SQL Server", "PostgreSQL", "Supabase"],
                },
                {
                    "category": "Arquitectura, Pruebas y DevOps",
                    "items": ["Clean Architecture", "CQRS", "Pruebas Unitarias", "Azure DevOps", "CI/CD", "Git", "Scrum"],
                },
            ],
            "experience": [
                {
                    "source_id": "exp_northstar",
                    "company": "Northstar Logistics Systems",
                    "project": "Plataforma de Gestión Operativa",
                    "title": "Desarrollador de Software (Becario)",
                    "location": "Híbrido (San José, Costa Rica)",
                    "start_date": "2025-09",
                    "end_date": "2026-05",
                    "bullets": [
                        {
                            "source_bullet_id": "north_01",
                            "text": "Diseñé, programé y probé componentes backend escalables en C#, .NET, Clean Architecture y CQRS integrados con bases de datos relacionales.",
                        },
                        {
                            "source_bullet_id": "north_02",
                            "text": "Participé en la configuración de flujos automatizados de CI/CD en Azure DevOps (Repos) para agilizar despliegues entre etapas de calidad.",
                        },
                        {
                            "source_bullet_id": "north_03",
                            "text": "Depuré incidencias complejas y brindé soporte técnico nivel L3, implementando correcciones de código confiables.",
                        },
                        {
                            "source_bullet_id": "north_04",
                            "text": "Colaboré en equipo Ágil (Scrum) mediante revisiones de código y pull requests para entregar funcionalidades a producción.",
                        },
                    ],
                },
                {
                    "source_id": "exp_brightleaf",
                    "company": "Brightleaf Digital Studio",
                    "project": "Plataforma Web de Portal para Pacientes",
                    "title": "Desarrollador Frontend (Proyecto)",
                    "location": "Remoto",
                    "start_date": "2024-12",
                    "end_date": "2025-02",
                    "bullets": [
                        {
                            "source_bullet_id": "bright_01",
                            "text": "Desarrollé una plataforma web responsiva de alto rendimiento para un portal clínico con Next.js y React.",
                        },
                        {
                            "source_bullet_id": "bright_02",
                            "text": "Diseñé una librería de componentes de UI reutilizables para acelerar el desarrollo y mantener consistencia visual.",
                        },
                        {
                            "source_bullet_id": "bright_03",
                            "text": "Optimicé tiempos de carga y posicionamiento SEO implementando Server-Side Rendering (SSR).",
                        },
                    ],
                },
                {
                    "source_id": "exp_cloudbridge",
                    "company": "CloudBridge Solutions",
                    "project": "Portal Web Administrativo",
                    "title": "Desarrollador de Software (Becario)",
                    "location": "San José, Costa Rica (Presencial)",
                    "start_date": "2024-05",
                    "end_date": "2024-08",
                    "bullets": [
                        {
                            "source_bullet_id": "bridge_01",
                            "text": "Desarrollé funcionalidades a nivel de componentes para una plataforma administrativa con Blazor WebAssembly y .NET.",
                        },
                        {
                            "source_bullet_id": "bridge_02",
                            "text": "Ejecuté pruebas unitarias e integración con APIs REST backend (NSwag) para asegurar calidad previo a producción.",
                        },
                    ],
                },
            ],
            "projects": [
                {
                    "source_id": "proj_supabase_collab",
                    "name": "Desarrollo Colaborativo Independiente Web y Backend",
                    "role": "Colaborador Independiente Backend y Full-Stack",
                    "start_date": "2026-05",
                    "end_date": "present",
                    "bullets": [
                        {
                            "source_bullet_id": "supa_01",
                            "text": "Colaboré en funcionalidades web y backend usando PostgreSQL, Supabase, Next.js y JavaScript enfocadas en diseño de esquemas relacionales e integraciones.",
                        }
                    ],
                }
            ],
            "education": [
                {
                    "source_id": "edu_state_bs",
                    "institution": "Metro State Technological University",
                    "degree": "Ingeniería en Desarrollo y Gestión de Software",
                    "location": "San José, Costa Rica",
                    "start_date": "2024-09",
                    "end_date": "2026-04",
                    "status": "Egresado",
                },
                {
                    "source_id": "edu_state_as",
                    "institution": "Metro State Technological University",
                    "degree": "TSU en Desarrollo de Software Multiplataforma",
                    "location": "San José, Costa Rica",
                    "start_date": "2022-09",
                    "end_date": "2024-08",
                    "status": "Titulado",
                },
            ],
            "certifications": [
                {
                    "source_id": "cert_sfc",
                    "name": "Scrum Fundamentals Certified (SFC)",
                    "issuer": "SCRUMstudy",
                    "date": "2025-05",
                },
                {
                    "source_id": "cert_netdef",
                    "name": "Defensa de Redes y Ciberseguridad (Network Defense)",
                    "issuer": "Cisco Networking Academy",
                    "date": "2024-10",
                },
            ],
            "languages": [
                {"name": "Español", "level": "Nativo"},
                {"name": "Inglés", "level": "C1 Avanzado"},
            ],
        }
    )


def _sample_es_cover_letter() -> CoverLetter:
    return CoverLetter.model_validate(
        {
            "meta": {
                "company": "Soluciones Ágiles MX",
                "role_title": "Desarrollador Full-Stack Junior",
                "language": "es",
                "date": "2026-11-26",
            },
            "recipient": "Equipo de Selección",
            "salutation": "Estimado Equipo de Selección,",
            "opening": (
                "Me dirijo a ustedes con gran interés en la vacante de Desarrollador Full-Stack "
                "Junior en Soluciones Ágiles MX. Como Ingeniero en Desarrollo y Gestión de Software "
                "con experiencia práctica en React, Next.js, C#/.NET y bases de datos relacionales, "
                "busco aportar soluciones limpias y mantenibles desde el primer día."
            ),
            "body_paragraphs": [
                (
                    "En mi experiencia más reciente en Northstar Logistics Systems diseñé y probé componentes backend "
                    "escalables en C# y .NET bajo Clean Architecture y CQRS, participé en flujos "
                    "CI/CD con Azure DevOps y brindé soporte técnico nivel L3 en un entorno Scrum."
                ),
                (
                    "Asimismo, en Brightleaf Digital Studio desarrollé una plataforma web responsiva con Next.js y "
                    "React optimizada con SSR y una librería de componentes reutilizables, y en "
                    "colaboraciones independientes recientes he trabajado con PostgreSQL y Supabase "
                    "en diseño de esquemas e integraciones backend."
                ),
            ],
            "closing": (
                "Cuento con disponibilidad inmediata (presencial, híbrido o "
                "remoto) e inglés C1 avanzado. Agradezco su tiempo y quedo atento para conversar "
                "sobre cómo puedo sumar valor a su equipo."
            ),
            "sign_off": "Atentamente,",
        }
    )


def test_end_to_end_english_pipeline(tmp_path: Path) -> None:
    master = load_master_cv(MASTER_PATH)
    tailored = TailoredCV.model_validate(_sample_en_tailored_dict())
    letter = _sample_en_cover_letter()

    assert verify_tailored_cv(master, tailored).passed
    assert verify_cover_letter(tailored, letter).passed

    cv_pdf = render_resume_pdf(tailored, tmp_path / "Alex_Rivera_CV_ContosoCloud_Backend.pdf")
    cv_docx = render_resume_docx(tailored, tmp_path / "Alex_Rivera_CV_ContosoCloud_Backend.docx")
    cl_pdf = render_cover_letter_pdf(tailored, letter, tmp_path / "Alex_Rivera_CoverLetter_ContosoCloud_Backend.pdf")
    cl_docx = render_cover_letter_docx(tailored, letter, tmp_path / "Alex_Rivera_CoverLetter_ContosoCloud_Backend.docx")

    cv_audit = verify_pdf(cv_pdf, "Alex Rivera", expected_headers=expected_resume_headers(tailored))
    assert cv_audit.passed, f"EN Resume PDF audit failed: {cv_audit.errors}"
    assert cv_audit.page_count == 1

    cl_audit = verify_pdf(cl_pdf, "Alex Rivera")
    assert cl_audit.passed, f"EN Cover Letter PDF audit failed: {cl_audit.errors}"
    assert cl_audit.page_count == 1

    # Verify ATS-safe table-free DOCX
    doc = Document(str(cv_docx))
    assert len(doc.tables) == 0
    full_docx_text = "\n".join(p.text for p in doc.paragraphs)
    assert "Alex Rivera" in full_docx_text
    assert "EXPERIENCE" in full_docx_text

    cl_doc = Document(str(cl_docx))
    assert len(cl_doc.tables) == 0
    assert "Contoso Cloud" in "\n".join(p.text for p in cl_doc.paragraphs)


def test_end_to_end_spanish_pipeline_with_accents(tmp_path: Path) -> None:
    master = load_master_cv(MASTER_PATH)
    tailored = _sample_es_tailored_cv()
    letter = _sample_es_cover_letter()

    res = verify_tailored_cv(master, tailored)
    assert res.passed, f"Unexpected ES errors: {res.errors}"
    assert verify_cover_letter(tailored, letter).passed

    cv_pdf = render_resume_pdf(tailored, tmp_path / "Alex_Rivera_CV_SolucionesAgiles_FullStack.pdf")
    cv_docx = render_resume_docx(tailored, tmp_path / "Alex_Rivera_CV_SolucionesAgiles_FullStack.docx")
    cl_pdf = render_cover_letter_pdf(tailored, letter, tmp_path / "Alex_Rivera_CoverLetter_SolucionesAgiles_FullStack.pdf")
    cl_docx = render_cover_letter_docx(tailored, letter, tmp_path / "Alex_Rivera_CoverLetter_SolucionesAgiles_FullStack.docx")

    cv_audit = verify_pdf(cv_pdf, "Alex Rivera", expected_headers=expected_resume_headers(tailored))
    assert cv_audit.passed, f"ES Resume PDF audit failed: {cv_audit.errors}"
    assert cv_audit.page_count == 1

    extracted = PdfReader(str(cv_pdf)).pages[0].extract_text() or ""
    assert "Ingeniería en Desarrollo y Gestión de Software" in extracted
    assert "San José, Costa Rica" in extracted
    assert "Habilidades Técnicas" in extracted or "HABILIDADES TÉCNICAS" in extracted

    cl_audit = verify_pdf(cl_pdf, "Alex Rivera")
    assert cl_audit.passed, f"ES Cover Letter PDF audit failed: {cl_audit.errors}"
    assert cl_audit.page_count == 1

    doc = Document(str(cv_docx))
    assert len(doc.tables) == 0
    assert "EDUCACIÓN" in "\n".join(p.text for p in doc.paragraphs)
    assert cl_docx.exists()


def test_archive_scaffold_and_index_csv(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    app_dir = create_application(
        tmp_path,
        company="Contoso Cloud",
        role="Junior .NET Backend Developer",
        language="en",
        doc_label="Resume",
        jd_text="We need a C# / .NET developer.",
        job_url="https://www.linkedin.com/jobs/view/123",
        app_date="2026-11-26",
    )
    assert app_dir.parent.name == "2026-11"
    assert app_dir.name == "contoso-cloud_junior-net-backend-developer"
    assert (app_dir / "job_description.md").exists()
    assert (app_dir / "status.yaml").exists()

    index_path = sync_index(tmp_path)
    assert (tmp_path / "applications" / "tracker.xlsx").exists()
    with index_path.open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["id"] == "2026-11/contoso-cloud_junior-net-backend-developer"
    assert rows[0]["company"] == "Contoso Cloud"
    assert rows[0]["language"] == "en"
    assert rows[0]["doc_label"] == "Resume"
    assert rows[0]["platform"] == "LinkedIn"
    assert rows[0]["status"] == "draft"
