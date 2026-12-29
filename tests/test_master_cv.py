"""Validate data/master_cv.example.yaml against the MasterCV schema."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from cv_tailor.schema import PersonalInfo, TailoredContact, load_master_cv
from cv_tailor.verify import build_allowed_skills_index

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MASTER_PATH = PROJECT_ROOT / "data" / "master_cv.example.yaml"


def test_example_master_cv_loads_and_validates() -> None:
    master = load_master_cv(MASTER_PATH)
    assert master.personal.full_name == "Alex Rivera"
    assert master.personal.email == "alex.rivera@example.com"
    assert master.personal.gender == "Prefer not to say"
    assert master.personal.date_of_birth == "1999-05-14"
    assert len(master.experience) == 3
    assert len(master.education) == 2
    assert len(master.certifications) == 3
    assert len(master.projects) == 2
    assert all(not p.include_by_default for p in master.projects)


def test_personal_dob_validation_and_tailored_contact_isolation() -> None:
    master = load_master_cv(MASTER_PATH)
    assert "gender" not in TailoredContact.model_fields
    assert "date_of_birth" not in TailoredContact.model_fields

    bad_personal = master.personal.model_dump()
    bad_personal["date_of_birth"] = "29-10-2002"
    with pytest.raises(ValidationError):
        PersonalInfo.model_validate(bad_personal)


def test_master_cv_skills_index_includes_canonical_and_aliases() -> None:
    master = load_master_cv(MASTER_PATH)
    allowed = build_allowed_skills_index(master)
    for expected in (
        "c#",
        ".net",
        ".net 8",
        "asp.net core",
        "ef core",
        "clean architecture",
        "cqrs",
        "next.js",
        "postgresql",
        "supabase",
        "azure devops",
        "network defense",
    ):
        assert expected in allowed
