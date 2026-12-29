"""Pydantic v2 schemas for Master CV, Tailored CV, Cover Letter, and Application metadata."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from cv_tailor.formatting import DocLabel, infer_platform, normalize_doc_label, parse_fit_score

Lang = Literal["en", "es"]
ApplicationStatusValue = Literal[
    "draft",
    "ready",
    "sent",
    "received",
    "viewed",
    "in_process",
    "interview",
    "offer",
    "accepted",
    "not_selected",
    "ghosted",
    "withdrawn",
]

STATUS_ORDER: tuple[ApplicationStatusValue, ...] = (
    "draft",
    "ready",
    "sent",
    "received",
    "viewed",
    "in_process",
    "interview",
    "offer",
    "accepted",
    "not_selected",
    "ghosted",
    "withdrawn",
)

STATUS_LABELS: dict[ApplicationStatusValue, str] = {
    "draft": "Draft",
    "ready": "Ready",
    "sent": "CV Sent",
    "received": "Received",
    "viewed": "Viewed",
    "in_process": "In Process",
    "interview": "Interview",
    "offer": "Offer",
    "accepted": "Accepted",
    "not_selected": "Not Selected",
    "ghosted": "Ghosted",
    "withdrawn": "Withdrawn",
}

SUBMITTED_STATUSES: set[str] = {
    "sent",
    "received",
    "viewed",
    "in_process",
    "interview",
    "offer",
    "accepted",
}

_STATUS_ALIASES: dict[str, ApplicationStatusValue] = {
    "draft": "draft",
    "ready": "ready",
    "sent": "sent",
    "cv sent": "sent",
    "cv_sent": "sent",
    "applied": "sent",
    "enviado": "sent",
    "received": "received",
    "recibido": "received",
    "viewed": "viewed",
    "visto": "viewed",
    "in_process": "in_process",
    "in process": "in_process",
    "in_progress": "in_process",
    "in progress": "in_process",
    "en proceso": "in_process",
    "interview": "interview",
    "entrevista": "interview",
    "offer": "offer",
    "oferta": "offer",
    "accepted": "accepted",
    "aceptado": "accepted",
    "not_selected": "not_selected",
    "not selected": "not_selected",
    "rejected": "not_selected",
    "denied": "not_selected",
    "declined": "not_selected",
    "no seleccionado": "not_selected",
    "ghosted": "ghosted",
    "sin respuesta": "ghosted",
    "withdrawn": "withdrawn",
    "retirado": "withdrawn",
}


def normalize_status(value: str) -> ApplicationStatusValue:
    """Normalize a status key, display label, or legacy alias into ApplicationStatusValue."""
    cleaned = re.sub(r"\s+", " ", (value or "").strip().lower())
    if cleaned in _STATUS_ALIASES:
        return _STATUS_ALIASES[cleaned]
    snake = cleaned.replace("-", "_").replace(" ", "_")
    if snake in _STATUS_ALIASES:
        return _STATUS_ALIASES[snake]
    valid = ", ".join(STATUS_ORDER)
    raise ValueError(f"Unknown status '{value}'. Valid statuses: {valid}")


YM_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
ISO_DATE_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")


def _validate_ym(value: str, *, allow_present: bool = False) -> str:
    v = value.strip()
    if allow_present and v.lower() == "present":
        return "present"
    if not YM_PATTERN.match(v):
        hint = "YYYY-MM or 'present'" if allow_present else "YYYY-MM"
        raise ValueError(f"Invalid date '{value}'; expected {hint}")
    return v


class BilingualText(BaseModel):
    en: str = Field(min_length=1)
    es: str = Field(min_length=1)

    def get(self, lang: Lang) -> str:
        return self.en if lang == "en" else self.es


class PersonalLinks(BaseModel):
    portfolio: str | None = None
    github: str | None = None
    linkedin: str | None = None

    def as_ordered_pairs(self) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        if self.linkedin:
            pairs.append(("LinkedIn", self.linkedin))
        if self.github:
            pairs.append(("GitHub", self.github))
        if self.portfolio:
            pairs.append(("Portfolio", self.portfolio))
        return pairs


class PersonalInfo(BaseModel):
    full_name: str = Field(min_length=1)
    ascii_name: str = Field(min_length=1)
    email: str = Field(min_length=3)
    phone: str = Field(min_length=5)
    gender: str | None = None
    date_of_birth: str | None = None
    location: BilingualText
    links: PersonalLinks

    @field_validator("date_of_birth")
    @classmethod
    def check_date_of_birth(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        cleaned = v.strip()
        if not ISO_DATE_PATTERN.match(cleaned):
            raise ValueError(f"Invalid date_of_birth '{v}'; expected YYYY-MM-DD")
        return cleaned


class LanguageEntry(BaseModel):
    name: BilingualText
    level: BilingualText


class LogisticsInfo(BaseModel):
    work_authorization: BilingualText
    availability: BilingualText
    work_mode: BilingualText
    salary_expectation: str
    target_roles: list[str] = Field(default_factory=list)
    languages: list[LanguageEntry] = Field(default_factory=list)


class MasterBullet(BaseModel):
    id: str = Field(min_length=1)
    en: str = Field(min_length=1)
    es: str = Field(min_length=1)
    skills: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class MasterExperience(BaseModel):
    id: str = Field(min_length=1)
    company: str = Field(min_length=1)
    project: BilingualText | None = None
    title: BilingualText
    location: BilingualText
    start_date: str
    end_date: str
    tags: list[str] = Field(default_factory=list)
    bullets: list[MasterBullet] = Field(min_length=1)

    @field_validator("start_date")
    @classmethod
    def check_start_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)

    @field_validator("end_date")
    @classmethod
    def check_end_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=True)


class MasterProject(BaseModel):
    id: str = Field(min_length=1)
    name: BilingualText
    role: BilingualText
    start_date: str
    end_date: str
    include_by_default: bool = False
    usage_note: str = ""
    tags: list[str] = Field(default_factory=list)
    bullets: list[MasterBullet] = Field(min_length=1)

    @field_validator("start_date")
    @classmethod
    def check_start_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)

    @field_validator("end_date")
    @classmethod
    def check_end_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=True)


class MasterEducation(BaseModel):
    id: str = Field(min_length=1)
    institution: str = Field(min_length=1)
    degree: BilingualText
    location: BilingualText
    start_date: str
    end_date: str
    status: BilingualText

    @field_validator("start_date")
    @classmethod
    def check_start_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)

    @field_validator("end_date")
    @classmethod
    def check_end_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=True)


class MasterCertification(BaseModel):
    id: str = Field(min_length=1)
    name: BilingualText
    issuer: str = Field(min_length=1)
    date: str
    tags: list[str] = Field(default_factory=list)

    @field_validator("date")
    @classmethod
    def check_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)


class MasterSkillItem(BaseModel):
    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)


class MasterSkillCategory(BaseModel):
    id: str = Field(min_length=1)
    category: BilingualText
    items: list[MasterSkillItem] = Field(min_length=1)


class MasterCV(BaseModel):
    personal: PersonalInfo
    logistics: LogisticsInfo
    summaries: dict[str, BilingualText]
    experience: list[MasterExperience] = Field(min_length=1)
    projects: list[MasterProject] = Field(default_factory=list)
    education: list[MasterEducation] = Field(min_length=1)
    certifications: list[MasterCertification] = Field(default_factory=list)
    skills: list[MasterSkillCategory] = Field(min_length=1)

    @model_validator(mode="after")
    def ensure_unique_ids(self) -> "MasterCV":
        def _check_unique(ids: list[str], label: str) -> None:
            seen: set[str] = set()
            for item_id in ids:
                if item_id in seen:
                    raise ValueError(f"Duplicate {label} id: '{item_id}'")
                seen.add(item_id)

        _check_unique([e.id for e in self.experience], "experience")
        _check_unique([p.id for p in self.projects], "project")
        _check_unique([e.id for e in self.education], "education")
        _check_unique([c.id for c in self.certifications], "certification")
        _check_unique([s.id for s in self.skills], "skill category")

        all_bullet_ids = [b.id for e in self.experience for b in e.bullets] + [
            b.id for p in self.projects for b in p.bullets
        ]
        _check_unique(all_bullet_ids, "bullet")
        return self


# ---------------------------------------------------------------------------
# Tailored Application Schemas
# ---------------------------------------------------------------------------


class ApplicationMeta(BaseModel):
    company: str = Field(min_length=1)
    role_title: str = Field(min_length=1)
    language: Lang
    doc_label: DocLabel | None = None
    date: str
    job_url: str | None = None

    @field_validator("doc_label", mode="before")
    @classmethod
    def check_doc_label(cls, v: str | None) -> DocLabel | None:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return normalize_doc_label(v)

    @field_validator("date")
    @classmethod
    def check_iso_date(cls, v: str) -> str:
        if not ISO_DATE_PATTERN.match(v.strip()):
            raise ValueError(f"Invalid application date '{v}'; expected YYYY-MM-DD")
        return v.strip()


class TailoredContact(BaseModel):
    full_name: str = Field(min_length=1)
    email: str = Field(min_length=3)
    phone: str = Field(min_length=5)
    location: str = Field(min_length=1)
    links: PersonalLinks


class TailoredBullet(BaseModel):
    source_bullet_id: str = Field(min_length=1)
    text: str = Field(min_length=10)


class TailoredExperience(BaseModel):
    source_id: str = Field(min_length=1)
    company: str = Field(min_length=1)
    project: str | None = None
    title: str = Field(min_length=1)
    location: str = Field(min_length=1)
    start_date: str
    end_date: str
    bullets: list[TailoredBullet] = Field(min_length=1)

    @field_validator("start_date")
    @classmethod
    def check_start_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)

    @field_validator("end_date")
    @classmethod
    def check_end_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=True)


class TailoredProject(BaseModel):
    source_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    start_date: str
    end_date: str
    bullets: list[TailoredBullet] = Field(min_length=1)

    @field_validator("start_date")
    @classmethod
    def check_start_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)

    @field_validator("end_date")
    @classmethod
    def check_end_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=True)


class TailoredEducation(BaseModel):
    source_id: str = Field(min_length=1)
    institution: str = Field(min_length=1)
    degree: str = Field(min_length=1)
    location: str = Field(min_length=1)
    start_date: str
    end_date: str
    status: str | None = None

    @field_validator("start_date")
    @classmethod
    def check_start_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)

    @field_validator("end_date")
    @classmethod
    def check_end_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=True)


class TailoredCertification(BaseModel):
    source_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    issuer: str = Field(min_length=1)
    date: str

    @field_validator("date")
    @classmethod
    def check_date(cls, v: str) -> str:
        return _validate_ym(v, allow_present=False)


class TailoredSkillGroup(BaseModel):
    category: str = Field(min_length=1)
    items: list[str] = Field(min_length=1)


class TailoredLanguage(BaseModel):
    name: str = Field(min_length=1)
    level: str = Field(min_length=1)


class TailoredCV(BaseModel):
    meta: ApplicationMeta
    section_order: Literal["skills_first", "experience_first"] = "skills_first"
    contact: TailoredContact
    headline: str = Field(min_length=3)
    summary: str = Field(min_length=20)
    experience: list[TailoredExperience] = Field(min_length=1)
    projects: list[TailoredProject] = Field(default_factory=list)
    skills: list[TailoredSkillGroup] = Field(min_length=1)
    education: list[TailoredEducation] = Field(min_length=1)
    certifications: list[TailoredCertification] = Field(default_factory=list)
    languages: list[TailoredLanguage] = Field(default_factory=list)


class CoverLetter(BaseModel):
    meta: ApplicationMeta
    recipient: str = Field(min_length=1)
    salutation: str = Field(min_length=1)
    opening: str = Field(min_length=20)
    body_paragraphs: list[str] = Field(min_length=1, max_length=4)
    closing: str = Field(min_length=15)
    sign_off: str = Field(min_length=2)


class ApplicationStatus(BaseModel):
    company: str
    role_title: str
    language: Lang
    doc_label: DocLabel = "CV"
    date: str
    applied_date: str = ""
    updated_at: str = ""
    status: ApplicationStatusValue = "draft"
    fit_score: str = ""
    fit_score_pct: int | None = None
    fit_label: str = ""
    platform: str = ""
    location: str = ""
    work_mode: str = ""
    salary: str = ""
    job_url: str = ""
    notes: str = ""

    @field_validator("status", mode="before")
    @classmethod
    def check_status(cls, v: str) -> ApplicationStatusValue:
        return normalize_status(str(v))

    @field_validator("doc_label", mode="before")
    @classmethod
    def check_doc_label(cls, v: str | None) -> DocLabel:
        return normalize_doc_label(v, default="CV")

    @model_validator(mode="after")
    def enrich_derived_fields(self) -> "ApplicationStatus":
        if self.fit_score and (self.fit_score_pct is None or not self.fit_label):
            pct, label = parse_fit_score(self.fit_score)
            if self.fit_score_pct is None and pct is not None:
                self.fit_score_pct = pct
            if not self.fit_label and label:
                self.fit_label = label
        elif not self.fit_score and (self.fit_score_pct is not None or self.fit_label):
            if self.fit_score_pct is not None and self.fit_label:
                self.fit_score = f"{self.fit_score_pct}% — {self.fit_label}"
            elif self.fit_score_pct is not None:
                self.fit_score = f"{self.fit_score_pct}%"
            else:
                self.fit_score = self.fit_label

        if not self.platform and self.job_url:
            self.platform = infer_platform(self.job_url)
        return self


# ---------------------------------------------------------------------------
# YAML Loaders
# ---------------------------------------------------------------------------


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"YAML file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    return data


def load_master_cv(path: Path) -> MasterCV:
    return MasterCV.model_validate(_read_yaml(path))


def load_tailored_cv(path: Path) -> TailoredCV:
    return TailoredCV.model_validate(_read_yaml(path))


def load_cover_letter(path: Path) -> CoverLetter:
    return CoverLetter.model_validate(_read_yaml(path))


def load_status(path: Path) -> ApplicationStatus:
    return ApplicationStatus.model_validate(_read_yaml(path))
