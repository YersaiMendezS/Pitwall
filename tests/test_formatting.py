"""Tests for clean slugs, filename segments, doc labels, platform detection, and fit parsing."""

from __future__ import annotations

from cv_tailor.formatting import (
    artifact_filename,
    clean_filename_segment,
    clean_slug,
    infer_platform,
    normalize_doc_label,
    parse_fit_score,
)


def test_clean_slug_handles_apostrophes_gender_slashes_and_caps() -> None:
    assert clean_slug("McDonald's", max_len=24) == "mcdonalds"
    assert clean_slug("Desarrollador/a Junior", max_len=32) == "desarrollador-junior"
    long_comp = clean_slug("Cambridge University Press and Assessment", max_len=24)
    assert len(long_comp) <= 24
    assert not long_comp.endswith("-")


def test_clean_filename_segment_preserves_acronyms_and_hyphenates() -> None:
    assert clean_filename_segment("McDonald's", max_len=22) == "McDonalds"
    assert clean_filename_segment("IBM", max_len=22) == "IBM"
    assert clean_filename_segment("QA Test Developer", max_len=30) == "QA-Test-Developer"
    seg = clean_filename_segment("Desarrollador/a Junior de Pruebas", max_len=30)
    assert "Desarrollador" in seg
    assert len(seg) <= 30


def test_artifact_filename_respects_explicit_doc_label() -> None:
    assert (
        artifact_filename("Alex_Rivera", "resume", "Resume", "IBM", "QA Test Developer", "pdf")
        == "Alex_Rivera_Resume_IBM_QA-Test-Developer.pdf"
    )
    assert (
        artifact_filename("Alex_Rivera", "resume", "CV", "IBM", "QA Test Developer", "pdf")
        == "Alex_Rivera_CV_IBM_QA-Test-Developer.pdf"
    )
    assert (
        artifact_filename("Alex_Rivera", "cover_letter", "Resume", "McDonald's", "Backend Engineer", "docx")
        == "Alex_Rivera_CoverLetter_McDonalds_Backend-Engineer.docx"
    )


def test_normalize_doc_label() -> None:
    assert normalize_doc_label("resume") == "Resume"
    assert normalize_doc_label("Résumé") == "Resume"
    assert normalize_doc_label("cv") == "CV"
    assert normalize_doc_label(None, default="CV") == "CV"


def test_infer_platform_and_parse_fit_score() -> None:
    assert infer_platform("https://www.linkedin.com/jobs/view/123/") == "LinkedIn"
    assert infer_platform("https://mx.indeed.com/viewjob?jk=abc") == "Indeed"
    assert infer_platform("https://www.occ.com.mx/empleos/123") == "OCCMundial"
    assert infer_platform("https://careers.ibm.com/job/1") == "Company Site"
    assert infer_platform("") == ""

    assert parse_fit_score("88% — Strong Fit") == (88, "Strong Fit")
    assert parse_fit_score("94% / Excellent Fit") == (94, "Excellent Fit")
    assert parse_fit_score("General ES Base") == (None, "General ES Base")
