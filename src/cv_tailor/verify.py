"""Programmatic truthfulness verification and PDF ATS/layout inspection."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from pypdf import PdfReader

from cv_tailor.fetch_jd import detect_language
from cv_tailor.formatting import SECTION_LABELS, normalize_skill_key
from cv_tailor.schema import CoverLetter, MasterCV, TailoredCV

PLACEHOLDER_PATTERN = re.compile(
    r"(\[(?:company|role|position|date|name|hiring manager|your [^\]]+)\]|"
    r"\{\{[^}]+\}\}|\b(?:TODO|TBD|INSERT\s+HERE)\b)",
    re.IGNORECASE,
)
PERCENT_PATTERN = re.compile(r"\b\d+(?:\.\d+)?%")

FORBIDDEN_HEADLINE_MODIFIERS = re.compile(
    r"\b(senior|mid-level|junior|jr\.?|entry-level|associate|trainee|intern|becario|level\s+[a-z0-9]+)\b",
    re.IGNORECASE,
)
ROMAN_LEVEL_MODIFIER = re.compile(r"(?:\b(?:II|III|IV)\b|\s+I$)")


@dataclass
class VerificationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    page_count: int | None = None

    @property
    def passed(self) -> bool:
        return len(self.errors) == 0


def build_allowed_skills_index(master: MasterCV) -> set[str]:
    """Return all normalized canonical skill names and aliases from MasterCV."""
    allowed: set[str] = set()
    for group in master.skills:
        for item in group.items:
            allowed.add(normalize_skill_key(item.name))
            for alias in item.aliases:
                allowed.add(normalize_skill_key(alias))
    return allowed


def verify_tailored_cv(master: MasterCV, tailored: TailoredCV) -> VerificationResult:
    """Audit a TailoredCV strictly against MasterCV to prevent fabrication or drift."""
    result = VerificationResult()

    # 1. Contact integrity
    if tailored.contact.full_name != master.personal.full_name:
        result.errors.append(
            f"Contact full_name mismatch: '{tailored.contact.full_name}' != '{master.personal.full_name}'"
        )
    if tailored.contact.email != master.personal.email:
        result.errors.append(
            f"Contact email mismatch: '{tailored.contact.email}' != '{master.personal.email}'"
        )
    if tailored.contact.phone != master.personal.phone:
        result.errors.append(
            f"Contact phone mismatch: '{tailored.contact.phone}' != '{master.personal.phone}'"
        )
    for field_name in ("portfolio", "github", "linkedin"):
        t_val = getattr(tailored.contact.links, field_name)
        m_val = getattr(master.personal.links, field_name)
        if t_val is not None and t_val != m_val:
            result.errors.append(
                f"Contact link '{field_name}' mismatch: '{t_val}' != '{m_val}'"
            )

    # 2. Experience integrity & bullet traceability
    master_exp = {e.id: e for e in master.experience}
    seen_exp_ids: set[str] = set()
    for exp in tailored.experience:
        if exp.source_id in seen_exp_ids:
            result.errors.append(f"Duplicate experience source_id '{exp.source_id}'")
            continue
        seen_exp_ids.add(exp.source_id)

        src = master_exp.get(exp.source_id)
        if src is None:
            result.errors.append(
                f"Unknown experience source_id '{exp.source_id}' (not found in master_cv.yaml)"
            )
            continue

        if exp.company != src.company:
            result.errors.append(
                f"Experience '{exp.source_id}' company mismatch: '{exp.company}' != '{src.company}'"
            )
        if exp.start_date != src.start_date or exp.end_date != src.end_date:
            result.errors.append(
                f"Experience '{exp.source_id}' dates mismatch: "
                f"({exp.start_date}..{exp.end_date}) != ({src.start_date}..{src.end_date})"
            )

        valid_bullet_ids = {b.id for b in src.bullets}
        for bullet in exp.bullets:
            if bullet.source_bullet_id not in valid_bullet_ids:
                result.errors.append(
                    f"Experience '{exp.source_id}' references unknown source_bullet_id "
                    f"'{bullet.source_bullet_id}' (valid: {sorted(valid_bullet_ids)})"
                )

    # 3. Projects integrity & bullet traceability
    master_proj = {p.id: p for p in master.projects}
    seen_proj_ids: set[str] = set()
    for proj in tailored.projects:
        if proj.source_id in seen_proj_ids:
            result.errors.append(f"Duplicate project source_id '{proj.source_id}'")
            continue
        seen_proj_ids.add(proj.source_id)

        src = master_proj.get(proj.source_id)
        if src is None:
            result.errors.append(
                f"Unknown project source_id '{proj.source_id}' (not found in master_cv.yaml)"
            )
            continue

        if proj.start_date != src.start_date or proj.end_date != src.end_date:
            result.errors.append(
                f"Project '{proj.source_id}' dates mismatch: "
                f"({proj.start_date}..{proj.end_date}) != ({src.start_date}..{src.end_date})"
            )

        valid_bullet_ids = {b.id for b in src.bullets}
        for bullet in proj.bullets:
            if bullet.source_bullet_id not in valid_bullet_ids:
                result.errors.append(
                    f"Project '{proj.source_id}' references unknown source_bullet_id "
                    f"'{bullet.source_bullet_id}' (valid: {sorted(valid_bullet_ids)})"
                )

    # 4. Education integrity
    master_edu = {e.id: e for e in master.education}
    for edu in tailored.education:
        src = master_edu.get(edu.source_id)
        if src is None:
            result.errors.append(f"Unknown education source_id '{edu.source_id}'")
            continue
        if edu.institution != src.institution:
            result.errors.append(
                f"Education '{edu.source_id}' institution mismatch: "
                f"'{edu.institution}' != '{src.institution}'"
            )
        if edu.start_date != src.start_date or edu.end_date != src.end_date:
            result.errors.append(
                f"Education '{edu.source_id}' dates mismatch: "
                f"({edu.start_date}..{edu.end_date}) != ({src.start_date}..{src.end_date})"
            )

    # 5. Certification integrity
    master_certs = {c.id: c for c in master.certifications}
    for cert in tailored.certifications:
        src = master_certs.get(cert.source_id)
        if src is None:
            result.errors.append(f"Unknown certification source_id '{cert.source_id}'")
            continue
        if cert.issuer != src.issuer:
            result.errors.append(
                f"Certification '{cert.source_id}' issuer mismatch: "
                f"'{cert.issuer}' != '{src.issuer}'"
            )
        if cert.date != src.date:
            result.errors.append(
                f"Certification '{cert.source_id}' date mismatch: '{cert.date}' != '{src.date}'"
            )

    # 6. Skills allowlist verification (prevents hallucinated/fabricated skills)
    allowed_skills = build_allowed_skills_index(master)
    for group in tailored.skills:
        for skill_item in group.items:
            if normalize_skill_key(skill_item) not in allowed_skills:
                result.errors.append(
                    f"Unverified skill '{skill_item}' in group '{group.category}' is not present in "
                    f"master_cv.yaml skills or aliases. Add it to master_cv.yaml only if genuinely held."
                )

    # 7. Header title rules (CV Header Title Skill)
    if "|" in tailored.headline or "/" in tailored.headline:
        result.errors.append(
            f"Header title '{tailored.headline}' must be a single clean role title without pipes '|' "
            "or slashes '/' (see references/header_title_rules.md)."
        )
    mod_match = FORBIDDEN_HEADLINE_MODIFIERS.search(tailored.headline)
    if mod_match:
        result.errors.append(
            f"Header title '{tailored.headline}' contains forbidden seniority/level modifier "
            f"'{mod_match.group(0)}'. Strip seniority tags or fall back to 'Software Engineer' / "
            "'Ingeniero de Software'."
        )
    if ROMAN_LEVEL_MODIFIER.search(tailored.headline):
        result.errors.append(
            f"Header title '{tailored.headline}' contains a level numeral modifier (I/II/III); strip it."
        )

    # 8. Helpful soft warnings
    if tailored.section_order == "skills_first" and len(tailored.skills) > 5:
        result.warnings.append(
            f"Skills section has {len(tailored.skills)} categories while placed before Experience; "
            "keep Skills to 4–5 compact lines max."
        )
    if len(tailored.summary) > 520:
        result.warnings.append(
            f"Summary is {len(tailored.summary)} chars; consider tightening below ~450 chars for crisp 1-page layout."
        )
    total_bullets = sum(len(e.bullets) for e in tailored.experience) + sum(
        len(p.bullets) for p in tailored.projects
    )
    if total_bullets > 13:
        result.warnings.append(
            f"Tailored CV contains {total_bullets} total bullets; risk of overflowing 1 page."
        )

    return result


def verify_cover_letter(
    tailored: TailoredCV,
    cover_letter: CoverLetter,
    master: MasterCV | None = None,
) -> VerificationResult:
    """Verify consistency, placeholder hygiene, word budget, and truthfulness of CoverLetter."""
    result = VerificationResult()
    if cover_letter.meta.company != tailored.meta.company:
        result.errors.append(
            f"Cover letter company '{cover_letter.meta.company}' != CV company '{tailored.meta.company}'"
        )
    if cover_letter.meta.language != tailored.meta.language:
        result.errors.append(
            f"Cover letter language '{cover_letter.meta.language}' != CV language '{tailored.meta.language}'"
        )
    if cover_letter.meta.role_title != tailored.meta.role_title:
        result.warnings.append(
            f"Cover letter role_title '{cover_letter.meta.role_title}' differs from CV role_title '{tailored.meta.role_title}'"
        )

    full_parts = [
        cover_letter.recipient,
        cover_letter.salutation,
        cover_letter.opening,
        *cover_letter.body_paragraphs,
        cover_letter.closing,
        cover_letter.sign_off,
    ]
    full_text = "\n".join(full_parts)

    if match := PLACEHOLDER_PATTERN.search(full_text):
        result.errors.append(
            f"Cover letter contains unreplaced template placeholder '{match.group(0)}'."
        )

    prose_text = " ".join([cover_letter.opening, *cover_letter.body_paragraphs, cover_letter.closing])
    word_count = len(re.findall(r"\S+", prose_text))
    if word_count < 140:
        result.warnings.append(
            f"Cover letter body is brief ({word_count} words; target ~200–320 words)."
        )
    elif word_count > 360:
        result.warnings.append(
            f"Cover letter body is long ({word_count} words; risk of overflowing 1 page)."
        )

    detected_lang = detect_language(prose_text)
    if detected_lang != cover_letter.meta.language:
        result.warnings.append(
            f"Cover letter prose language looks like '{detected_lang}', expected '{cover_letter.meta.language}'."
        )

    # Check percentage metrics against verified CV / Master CV text
    known_text = " ".join(
        [
            tailored.summary,
            *(b.text for e in tailored.experience for b in e.bullets),
            *(b.text for p in tailored.projects for b in p.bullets),
        ]
    )
    if master is not None:
        known_text += " " + " ".join(
            [
                *(b.en + " " + b.es for e in master.experience for b in e.bullets),
                *(b.en + " " + b.es for p in master.projects for b in p.bullets),
            ]
        )
    known_percents = set(PERCENT_PATTERN.findall(known_text))
    for pct in PERCENT_PATTERN.findall(prose_text):
        if pct not in known_percents:
            result.warnings.append(
                f"Cover letter cites metric '{pct}' not found in tailored_cv/master_cv; verify it is factual."
            )

    return result


def verify_pdf(
    pdf_path: Path,
    expected_name: str,
    *,
    expected_headers: list[str] | None = None,
    allow_multipage: bool = False,
) -> VerificationResult:
    """Inspect a rendered PDF for ATS text extraction, encoding integrity, and page count."""
    result = VerificationResult()
    if not pdf_path.exists():
        result.errors.append(f"Rendered PDF not found: {pdf_path}")
        return result

    reader = PdfReader(str(pdf_path))
    result.page_count = len(reader.pages)

    if result.page_count == 0:
        result.errors.append(f"PDF has 0 pages: {pdf_path}")
        return result

    if not allow_multipage and result.page_count > 1:
        result.errors.append(
            f"PDF '{pdf_path.name}' is {result.page_count} pages (expected 1 page). "
            "Tighten summary/bullets or pass --allow-multipage if a multi-page document is intentional."
        )

    extracted = "\n".join((page.extract_text() or "") for page in reader.pages)
    if not extracted.strip():
        result.errors.append(
            f"ATS check failed: no selectable text extracted from '{pdf_path.name}'."
        )
        return result

    if "\ufffd" in extracted:
        result.errors.append(
            f"Encoding check failed: Unicode replacement character found in '{pdf_path.name}'."
        )

    if expected_name.lower() not in extracted.lower():
        result.errors.append(
            f"ATS check failed: candidate name '{expected_name}' not found in extracted PDF text."
        )

    for header in expected_headers or []:
        if header.lower() not in extracted.lower():
            result.errors.append(
                f"ATS check failed: expected section header '{header}' not found in '{pdf_path.name}'."
            )

    return result


def expected_resume_headers(tailored: TailoredCV) -> list[str]:
    """Compute the localized section headers that must appear in the rendered resume."""
    labels = SECTION_LABELS[tailored.meta.language]
    headers = [labels["summary"], labels["experience"], labels["skills"], labels["education"]]
    if tailored.projects:
        headers.append(labels["projects"])
    if tailored.certifications:
        headers.append(labels["certifications"])
    return headers
