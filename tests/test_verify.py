"""Tests for programmatic truthfulness guardrails."""

from __future__ import annotations

from pathlib import Path

import pytest

from cv_tailor.schema import CoverLetter, TailoredCV, load_master_cv
from cv_tailor.verify import verify_cover_letter, verify_tailored_cv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MASTER_PATH = PROJECT_ROOT / "data" / "master_cv.example.yaml"


def _sample_en_tailored_dict() -> dict:
    return {
        "meta": {
            "company": "Contoso Cloud",
            "role_title": "Junior .NET Backend Developer",
            "language": "en",
            "date": "2026-11-26",
            "job_url": "https://example.com/jobs/123",
        },
        "contact": {
            "full_name": "Alex Rivera",
            "email": "alex.rivera@example.com",
            "phone": "+1 555 010 2030",
            "location": "Austin, TX, USA",
            "links": {
                "portfolio": "https://alexrivera.example.dev/",
                "github": "https://github.com/alexrivera-dev",
                "linkedin": "https://www.linkedin.com/in/alexrivera-dev",
            },
        },
        "headline": ".NET Developer",
        "summary": (
            "Backend-focused Software Engineer experienced in designing and building scalable "
            "RESTful APIs and enterprise components in C#, .NET (ASP.NET Core), Clean Architecture, "
            "CQRS, and SQL Server / PostgreSQL. Skilled in unit testing, Azure DevOps CI/CD "
            "pipelines, and L3 incident resolution within Agile (Scrum) teams."
        ),
        "skills": [
            {
                "category": "Backend & .NET",
                "items": ["C#", ".NET 8", "ASP.NET Core", "EF Core", "REST APIs", "MediatR", "FluentValidation"],
            },
            {
                "category": "Architecture & Testing",
                "items": ["Clean Architecture", "CQRS", "SOLID", "Dependency Injection", "Unit Testing"],
            },
            {
                "category": "Databases & DevOps",
                "items": ["SQL Server", "PostgreSQL", "Supabase", "Azure DevOps", "CI/CD", "Git", "Postman"],
            },
            {
                "category": "Frontend",
                "items": ["React", "Next.js", "Blazor WebAssembly", "TypeScript", "JavaScript"],
            },
        ],
        "experience": [
            {
                "source_id": "exp_northstar",
                "company": "Northstar Logistics Systems",
                "project": "Operations Management Platform",
                "title": "Software Developer (Intern)",
                "location": "Hybrid (Austin, TX, USA)",
                "start_date": "2025-09",
                "end_date": "2026-05",
                "bullets": [
                    {
                        "source_bullet_id": "north_01",
                        "text": "Designed, coded, and unit-tested scalable backend components for an Operations Management Platform using C#, .NET, Clean Architecture, and CQRS for enterprise database integration.",
                    },
                    {
                        "source_bullet_id": "north_02",
                        "text": "Configured automated CI/CD pipelines in Azure DevOps (Repos), streamlining deployments across quality stages.",
                    },
                    {
                        "source_bullet_id": "north_03",
                        "text": "Debugged complex production issues and provided L3 technical support, delivering reliable code fixes for operational incidents.",
                    },
                    {
                        "source_bullet_id": "north_04",
                        "text": "Collaborated in an Agile (Scrum) team through peer code reviews and pull request management to ship stakeholder features.",
                    },
                ],
            },
            {
                "source_id": "exp_brightleaf",
                "company": "Brightleaf Digital Studio",
                "project": "Patient Portal Web Platform",
                "title": "Frontend Developer (Contract)",
                "location": "Remote",
                "start_date": "2024-12",
                "end_date": "2025-02",
                "bullets": [
                    {
                        "source_bullet_id": "bright_01",
                        "text": "Built a responsive customer web platform for a clinic portal using Next.js and React.",
                    },
                    {
                        "source_bullet_id": "bright_02",
                        "text": "Engineered a reusable UI component library to speed up delivery and preserve cross-device visual consistency.",
                    },
                    {
                        "source_bullet_id": "bright_03",
                        "text": "Improved load performance and SEO by implementing Server-Side Rendering (SSR).",
                    },
                ],
            },
            {
                "source_id": "exp_cloudbridge",
                "company": "CloudBridge Solutions",
                "project": "Administrative Web Portal",
                "title": "Software Developer (Intern)",
                "location": "Austin, TX, USA (On-site)",
                "start_date": "2024-05",
                "end_date": "2024-08",
                "bullets": [
                    {
                        "source_bullet_id": "bridge_01",
                        "text": "Developed component-level web features for an administrative platform using Blazor WebAssembly and .NET.",
                    },
                    {
                        "source_bullet_id": "bridge_02",
                        "text": "Executed unit testing and backend REST API integration using NSwag to safeguard pre-release quality.",
                    },
                    {
                        "source_bullet_id": "bridge_03",
                        "text": "Tracked sprint milestones, bugs, and release tasks in Azure DevOps Boards.",
                    },
                ],
            },
        ],
        "projects": [],
        "education": [
            {
                "source_id": "edu_state_bs",
                "institution": "Metro State Technological University",
                "degree": "B.S. in Software Engineering and Management",
                "location": "Austin, TX, USA",
                "start_date": "2024-09",
                "end_date": "2026-04",
                "status": "Graduated",
            },
            {
                "source_id": "edu_state_as",
                "institution": "Metro State Technological University",
                "degree": "Associate Degree in Cross-Platform Software Development",
                "location": "Austin, TX, USA",
                "start_date": "2022-09",
                "end_date": "2024-08",
                "status": "Graduated",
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
                "name": "Network Defense and Cybersecurity",
                "issuer": "Cisco Networking Academy",
                "date": "2024-10",
            },
            {
                "source_id": "cert_ccna",
                "name": "CCNAv7: Switching, Routing, and Wireless Essentials",
                "issuer": "Cisco Networking Academy",
                "date": "2023-06",
            },
        ],
        "languages": [
            {"name": "Spanish", "level": "Native"},
            {"name": "English", "level": "C1 Advanced"},
        ],
    }


def test_valid_tailored_cv_passes_verification() -> None:
    master = load_master_cv(MASTER_PATH)
    tailored = TailoredCV.model_validate(_sample_en_tailored_dict())
    res = verify_tailored_cv(master, tailored)
    assert res.passed, f"Unexpected errors: {res.errors}"


def test_fabricated_skill_is_blocked() -> None:
    master = load_master_cv(MASTER_PATH)
    data = _sample_en_tailored_dict()
    data["skills"][0]["items"].append("Kubernetes")
    tailored = TailoredCV.model_validate(data)
    res = verify_tailored_cv(master, tailored)
    assert not res.passed
    assert any("Kubernetes" in e for e in res.errors)


def test_altered_employment_dates_are_blocked() -> None:
    master = load_master_cv(MASTER_PATH)
    data = _sample_en_tailored_dict()
    data["experience"][0]["start_date"] = "2024-01"
    tailored = TailoredCV.model_validate(data)
    res = verify_tailored_cv(master, tailored)
    assert not res.passed
    assert any("dates mismatch" in e for e in res.errors)


def test_altered_company_name_is_blocked() -> None:
    master = load_master_cv(MASTER_PATH)
    data = _sample_en_tailored_dict()
    data["experience"][1]["company"] = "Brightleaf Global Tech"
    tailored = TailoredCV.model_validate(data)
    res = verify_tailored_cv(master, tailored)
    assert not res.passed
    assert any("company mismatch" in e for e in res.errors)


def test_unknown_source_bullet_id_is_blocked() -> None:
    master = load_master_cv(MASTER_PATH)
    data = _sample_en_tailored_dict()
    data["experience"][0]["bullets"].append(
        {
            "source_bullet_id": "north_99",
            "text": "Fabricated bullet claiming 10x throughput improvements.",
        }
    )
    tailored = TailoredCV.model_validate(data)
    res = verify_tailored_cv(master, tailored)
    assert not res.passed
    assert any("north_99" in e for e in res.errors)


@pytest.mark.parametrize("bad_name", ["Álex Rivera", "John Doe"])
def test_contact_name_drift_is_blocked(bad_name: str) -> None:
    master = load_master_cv(MASTER_PATH)
    data = _sample_en_tailored_dict()
    data["contact"]["full_name"] = bad_name
    tailored = TailoredCV.model_validate(data)
    res = verify_tailored_cv(master, tailored)
    assert not res.passed
    assert any("full_name mismatch" in e for e in res.errors)


@pytest.mark.parametrize(
    "bad_headline",
    [
        "Software Engineer | C# & .NET Backend Developer",
        "Software Engineer / Full-Stack Developer",
        "Trainee de Programación",
        "Junior .NET Developer",
        "Senior Backend Developer II",
    ],
)
def test_header_title_rules_block_pipes_slashes_and_seniority(bad_headline: str) -> None:
    master = load_master_cv(MASTER_PATH)
    data = _sample_en_tailored_dict()
    data["headline"] = bad_headline
    tailored = TailoredCV.model_validate(data)
    res = verify_tailored_cv(master, tailored)
    assert not res.passed
    assert any("Header title" in e for e in res.errors)


def test_cover_letter_checks_placeholders_word_count_and_metrics() -> None:
    master = load_master_cv(MASTER_PATH)
    tailored = TailoredCV.model_validate(_sample_en_tailored_dict())
    letter = CoverLetter.model_validate(
        {
            "meta": {
                "company": "Contoso Cloud",
                "role_title": "Junior .NET Backend Developer",
                "language": "en",
                "date": "2026-11-26",
            },
            "recipient": "Hiring Team",
            "salutation": "Dear [Hiring Manager],",
            "opening": "I am applying to Contoso Cloud because I improved throughput by 42% using C# and .NET.",
            "body_paragraphs": [
                "I built backend APIs and CI/CD pipelines at Northstar Logistics Systems and collaborated across Agile sprints."
            ],
            "closing": "Thank you for your time and consideration.",
            "sign_off": "Sincerely,",
        }
    )
    res = verify_cover_letter(tailored, letter, master)
    assert not res.passed
    assert any("placeholder" in e.lower() for e in res.errors)
    assert any("42%" in w for w in res.warnings)
    assert any("brief" in w.lower() for w in res.warnings)
