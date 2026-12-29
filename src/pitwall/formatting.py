"""Localization, date formatting, platform detection, and clean filename/slug helpers."""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Literal
from urllib.parse import urlparse

Lang = Literal["en", "es"]
DocLabel = Literal["CV", "Resume"]

MONTHS_SHORT: dict[Lang, dict[int, str]] = {
    "en": {
        1: "Jan",
        2: "Feb",
        3: "Mar",
        4: "Apr",
        5: "May",
        6: "Jun",
        7: "Jul",
        8: "Aug",
        9: "Sep",
        10: "Oct",
        11: "Nov",
        12: "Dec",
    },
    "es": {
        1: "Ene",
        2: "Feb",
        3: "Mar",
        4: "Abr",
        5: "May",
        6: "Jun",
        7: "Jul",
        8: "Ago",
        9: "Sep",
        10: "Oct",
        11: "Nov",
        12: "Dic",
    },
}

MONTHS_LONG: dict[Lang, dict[int, str]] = {
    "en": {
        1: "January",
        2: "February",
        3: "March",
        4: "April",
        5: "May",
        6: "June",
        7: "July",
        8: "August",
        9: "September",
        10: "October",
        11: "November",
        12: "December",
    },
    "es": {
        1: "enero",
        2: "febrero",
        3: "marzo",
        4: "abril",
        5: "mayo",
        6: "junio",
        7: "julio",
        8: "agosto",
        9: "septiembre",
        10: "octubre",
        11: "noviembre",
        12: "diciembre",
    },
}

SECTION_LABELS: dict[Lang, dict[str, str]] = {
    "en": {
        "summary": "Professional Summary",
        "experience": "Experience",
        "projects": "Selected Projects",
        "skills": "Technical Skills",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
        "present": "Present",
        "default_recipient": "Hiring Team",
    },
    "es": {
        "summary": "Perfil Profesional",
        "experience": "Experiencia Profesional",
        "projects": "Proyectos Destacados",
        "skills": "Habilidades Técnicas",
        "education": "Educación",
        "certifications": "Certificaciones",
        "languages": "Idiomas",
        "present": "Actualidad",
        "default_recipient": "Equipo de Selección",
    },
}

FILLER_WORDS = {
    "a",
    "an",
    "and",
    "at",
    "by",
    "con",
    "de",
    "del",
    "e",
    "el",
    "en",
    "for",
    "in",
    "la",
    "las",
    "los",
    "of",
    "on",
    "or",
    "para",
    "por",
    "the",
    "to",
    "with",
    "y",
}

PRESERVED_ACRONYMS = {
    "ai",
    "api",
    "aws",
    "bbva",
    "bi",
    "ci",
    "cd",
    "cobol",
    "crm",
    "cv",
    "devops",
    "erp",
    "es",
    "en",
    "etl",
    "gcp",
    "hr",
    "ibm",
    "id",
    "it",
    "kyc",
    "l1",
    "l2",
    "l3",
    "mis",
    "ml",
    "mnj",
    "mx",
    "net",
    "oppo",
    "qa",
    "sde",
    "sdk",
    "sonda",
    "sql",
    "steele",
    "swbc",
    "sygno",
    "ti",
    "ttec",
    "ui",
    "ux",
    "wfm",
}


def format_ym(ym: str, lang: Lang) -> str:
    """Format 'YYYY-MM' or 'present' into a localized short month/year string."""
    cleaned = ym.strip().lower()
    if cleaned == "present":
        return SECTION_LABELS[lang]["present"]
    match = re.fullmatch(r"(\d{4})-(\d{2})", cleaned)
    if not match:
        return ym
    year, month = int(match.group(1)), int(match.group(2))
    month_label = MONTHS_SHORT[lang].get(month, str(month))
    return f"{month_label} {year}"


def format_date_range(start: str, end: str, lang: Lang) -> str:
    """Format a start/end YYYY-MM pair into a clean en-dash range."""
    return f"{format_ym(start, lang)} – {format_ym(end, lang)}"


def format_iso_date(iso_date: str, lang: Lang) -> str:
    """Format 'YYYY-MM-DD' into a formal localized letter date."""
    try:
        parsed = date.fromisoformat(iso_date)
    except ValueError:
        return iso_date
    month_name = MONTHS_LONG[lang][parsed.month]
    if lang == "es":
        return f"{parsed.day} de {month_name} de {parsed.year}"
    return f"{month_name} {parsed.day}, {parsed.year}"


def to_ascii(text: str) -> str:
    """Strip diacritics and convert to ASCII-safe string."""
    normalized = unicodedata.normalize("NFKD", text)
    return normalized.encode("ascii", "ignore").decode("ascii")


def _preprocess_clean_text(text: str) -> str:
    """Clean apostrophes and Spanish gender-slash artifacts before tokenizing."""
    ascii_text = to_ascii(text)
    # Remove apostrophes inside words so "McDonald's" -> "McDonalds" instead of "McDonald-s"
    ascii_text = re.sub(r"['’`]", "", ascii_text)
    # Remove Spanish gender-inclusive suffixes like "Desarrollador/a" -> "Desarrollador" or "(a)"
    ascii_text = re.sub(r"/(?:a|as|os|es)\b", "", ascii_text, flags=re.IGNORECASE)
    ascii_text = re.sub(r"\((?:a|as|os|o)\)", "", ascii_text, flags=re.IGNORECASE)
    return ascii_text


def slugify(text: str) -> str:
    """Convert arbitrary text to a lowercase URL/folder-safe slug."""
    ascii_text = _preprocess_clean_text(text).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    return slug or "untitled"


def clean_slug(text: str, max_len: int = 32) -> str:
    """Convert text into a clean, bounded lowercase slug truncated on word boundaries."""
    raw = slugify(text)
    if len(raw) <= max_len:
        return raw

    tokens = raw.split("-")
    # First try dropping filler words if there are enough meaningful tokens
    filtered = [t for t in tokens if t not in FILLER_WORDS]
    if filtered:
        candidate = "-".join(filtered)
        if len(candidate) <= max_len:
            return candidate
        tokens = filtered

    kept: list[str] = []
    curr_len = 0
    for tok in tokens:
        added = len(tok) + (1 if kept else 0)
        if curr_len + added <= max_len:
            kept.append(tok)
            curr_len += added
        else:
            break
    if kept:
        return "-".join(kept)
    return raw[:max_len].rstrip("-") or "untitled"


def filename_token(text: str) -> str:
    """Convert text to an ASCII-safe PascalCase token (kept for backwards compatibility)."""
    ascii_text = _preprocess_clean_text(text)
    parts = re.findall(r"[A-Za-z0-9]+", ascii_text)
    if not parts:
        return "Document"
    return "".join(p[:1].upper() + p[1:] for p in parts)


def _format_file_word(word: str) -> str:
    lower = word.lower()
    if lower in PRESERVED_ACRONYMS:
        return word.upper() if len(word) <= 6 else word
    if word.isupper() and 2 <= len(word) <= 6:
        return word
    return word[:1].upper() + word[1:]


def clean_filename_segment(text: str, max_len: int = 28) -> str:
    """Convert company or role into a readable, hyphen-separated ASCII segment."""
    cleaned = _preprocess_clean_text(text)
    words = re.findall(r"[A-Za-z0-9]+", cleaned)
    if not words:
        return "Document"

    formatted = [_format_file_word(w) for w in words]
    joined = "-".join(formatted)
    if len(joined) <= max_len:
        return joined

    # Drop filler words to fit cleanly before truncating
    meaningful = [w for w in words if w.lower() not in FILLER_WORDS]
    if meaningful:
        formatted = [_format_file_word(w) for w in meaningful]
        joined = "-".join(formatted)
        if len(joined) <= max_len:
            return joined

    kept: list[str] = []
    curr_len = 0
    for tok in formatted:
        added = len(tok) + (1 if kept else 0)
        if curr_len + added <= max_len:
            kept.append(tok)
            curr_len += added
        else:
            break
    if kept:
        return "-".join(kept)
    return joined[:max_len].rstrip("-") or "Document"


def normalize_doc_label(value: str | None, default: DocLabel = "CV") -> DocLabel:
    """Normalize 'cv' / 'resume' into canonical 'CV' or 'Resume'."""
    if not value:
        return default
    cleaned = value.strip().lower()
    if cleaned in ("resume", "resumé", "résumé"):
        return "Resume"
    if cleaned in ("cv", "curriculum", "curriculum vitae"):
        return "CV"
    raise ValueError(f"Invalid doc_label '{value}'; expected 'CV' or 'Resume'")


def artifact_filename(
    candidate_prefix: str,
    doc_kind: Literal["resume", "cover_letter"],
    doc_label: DocLabel,
    company: str,
    role: str,
    ext: str,
    *,
    max_company_len: int = 22,
    max_role_len: int = 30,
) -> str:
    """Build clean ATS-friendly deliverable filename using explicit CV or Resume label."""
    kind_token = doc_label if doc_kind == "resume" else "CoverLetter"
    comp_seg = clean_filename_segment(company, max_len=max_company_len)
    role_seg = clean_filename_segment(role, max_len=max_role_len)
    clean_ext = ext.lstrip(".")
    return f"{candidate_prefix}_{kind_token}_{comp_seg}_{role_seg}.{clean_ext}"


def infer_platform(job_url: str) -> str:
    """Infer job board / ATS platform name from a job posting URL."""
    raw = (job_url or "").strip()
    if not raw:
        return ""
    try:
        host = urlparse(raw).netloc.lower()
    except ValueError:
        return ""
    if not host:
        return ""

    mapping = (
        ("linkedin.com", "LinkedIn"),
        ("indeed.com", "Indeed"),
        ("occ.com.mx", "OCCMundial"),
        ("occmundial.com", "OCCMundial"),
        ("computrabajo.com", "Computrabajo"),
        ("myworkdayjobs.com", "Workday"),
        ("bairesdev.com", "BairesDev"),
        ("greenhouse.io", "Greenhouse"),
        ("lever.co", "Lever"),
        ("ashbyhq.com", "Ashby"),
        ("oraclecloud.com", "Oracle Cloud"),
        ("sapsf.com", "SuccessFactors"),
        ("promeritum.org.mx", "Promeritum"),
        ("glassdoor.", "Glassdoor"),
    )
    for needle, label in mapping:
        if needle in host:
            return label
    return "Company Site"


def parse_fit_score(raw: str) -> tuple[int | None, str]:
    """Parse '88% — Strong Fit' or '94% / Excellent Fit' into (88, 'Strong Fit')."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return None, ""
    match = re.match(r"^(\d{1,3})\s*%\s*(?:[—–\-/|:]*\s*(.*))?$", cleaned)
    if match:
        pct = max(0, min(100, int(match.group(1))))
        label = (match.group(2) or "").strip()
        return pct, label
    return None, cleaned


def normalize_skill_key(skill: str) -> str:
    """Normalize a skill string for case/whitespace-insensitive allowlist matching."""
    cleaned = unicodedata.normalize("NFKC", skill).strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def display_url(url: str) -> str:
    """Shorten a URL for compact resume headers while keeping it unambiguous."""
    stripped = re.sub(r"^https?://", "", url.strip())
    stripped = re.sub(r"^www\.", "", stripped)
    return stripped.rstrip("/")
