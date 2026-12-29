"""Persistent PitWall job-scan results, near-misses, custom titles, and pit-stop blockers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Sequence

from pydantic import BaseModel, Field, field_validator

from cv_tailor.archive import applications_root
from cv_tailor.config import CvTailorConfig
from cv_tailor.formatting import infer_platform

_STATE_LOCK = threading.Lock()
_HTTP_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.I)

ScanBucket = Literal["match", "near_miss"]
ScanApplyType = Literal["in_site", "external", "unknown"]
ScanJobState = Literal["pending", "selected", "applying", "needs_action", "applied", "skipped"]
BlockerKind = Literal["login", "questionnaire", "captcha", "manual_input"]
BlockerStatus = Literal["waiting", "resumed", "resolved"]
ActiveScanStatus = Literal["idle", "scanning", "ready", "applying", "blocked", "completed"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_optional_http_url(url: str | None) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if not _HTTP_URL_RE.match(cleaned):
        raise ValueError(f"Invalid URL '{cleaned}': only http:// and https:// URLs are allowed.")
    return cleaned


def _make_job_id(company: str, role: str, url: str = "") -> str:
    seed = f"{company.strip().lower()}|{role.strip().lower()}|{url.strip().lower()}"
    if not seed.strip("|"):
        return f"job-{uuid.uuid4().hex[:10]}"
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10]
    return f"job-{digest}"


def _make_blocker_id() -> str:
    return f"blk-{uuid.uuid4().hex[:10]}"


class ScanJob(BaseModel):
    id: str = Field(default_factory=lambda: f"job-{uuid.uuid4().hex[:10]}")
    scan_id: str = ""
    company: str = Field(min_length=1)
    role: str = Field(min_length=1)
    platform: str = ""
    url: str = ""
    fit_pct: int | None = Field(default=None, ge=0, le=100)
    bucket: ScanBucket = "match"
    location: str = ""
    work_mode: str = ""
    salary: str = ""
    language: Literal["en", "es"] = "es"
    apply_type: ScanApplyType = "unknown"
    rationale: str = ""
    doubts: str = ""
    state: ScanJobState = "pending"
    app_id: str = ""
    created_at: str = Field(default_factory=_utc_now_iso)
    updated_at: str = Field(default_factory=_utc_now_iso)

    @field_validator("url")
    @classmethod
    def check_url(cls, v: str) -> str:
        return _validate_optional_http_url(v)

    @field_validator("language", mode="before")
    @classmethod
    def norm_language(cls, v: Any) -> str:
        raw = str(v or "es").strip().lower()
        return "en" if raw.startswith("en") else "es"

    @field_validator("apply_type", mode="before")
    @classmethod
    def norm_apply_type(cls, v: Any) -> str:
        raw = str(v or "unknown").strip().lower().replace("-", "_").replace(" ", "_")
        if raw in ("in_site", "insite", "easy_apply", "internal"):
            return "in_site"
        if raw in ("external", "off_site", "offsite"):
            return "external"
        return "unknown"


class ScanBlocker(BaseModel):
    id: str = Field(default_factory=_make_blocker_id)
    job_id: str = ""
    company: str = ""
    role: str = ""
    platform: str = ""
    kind: BlockerKind = "login"
    title: str = Field(min_length=1)
    message: str = ""
    url: str = ""
    status: BlockerStatus = "waiting"
    user_note: str = ""
    waiter_pid: int | None = None
    created_at: str = Field(default_factory=_utc_now_iso)
    updated_at: str = Field(default_factory=_utc_now_iso)

    @field_validator("url")
    @classmethod
    def check_url(cls, v: str) -> str:
        return _validate_optional_http_url(v)


class ActiveScan(BaseModel):
    scan_id: str = ""
    status: ActiveScanStatus = "idle"
    started_at: str = ""
    updated_at: str = ""
    platforms: list[str] = Field(default_factory=list)
    role_focus: str = "all"
    recency: str = "week"
    mode: str = "shortlist"
    summary_note: str = ""
    session_id: str = ""
    session_agent: str = ""
    session_title: str = ""


class ScanState(BaseModel):
    active_scan: ActiveScan = Field(default_factory=ActiveScan)
    custom_titles: list[str] = Field(default_factory=list)
    jobs: list[ScanJob] = Field(default_factory=list)
    blockers: list[ScanBlocker] = Field(default_factory=list)


def scan_state_path(project_root: Path, config: CvTailorConfig | None = None) -> Path:
    return applications_root(project_root, config) / ".scan_state.json"


def _load_unlocked(path: Path) -> ScanState:
    if not path.exists():
        return ScanState()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return ScanState()
        return ScanState.model_validate(raw)
    except (json.JSONDecodeError, ValueError, OSError):
        return ScanState()


def _save_unlocked(path: Path, state: ScanState) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state.model_dump(mode="json"), indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(prefix=".scan_state_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return path


def load_scan_state(project_root: Path, config: CvTailorConfig | None = None) -> ScanState:
    path = scan_state_path(project_root, config)
    with _STATE_LOCK:
        return _load_unlocked(path)


def save_scan_state(project_root: Path, state: ScanState, config: CvTailorConfig | None = None) -> Path:
    path = scan_state_path(project_root, config)
    with _STATE_LOCK:
        return _save_unlocked(path, state)


def _merge_custom_titles(existing: Sequence[str], additions: Sequence[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for raw in [*existing, *additions]:
        clean = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            merged.append(clean)
    return merged


def _recalculate_active_status(state: ScanState, *, prefer: ActiveScanStatus | None = None) -> None:
    if any(b.status == "waiting" for b in state.blockers):
        state.active_scan.status = "blocked"
        return
    if prefer == "scanning":
        state.active_scan.status = "scanning"
        return
    if any(j.state == "applying" for j in state.jobs):
        state.active_scan.status = "applying"
        return
    if any(j.state in ("pending", "selected", "needs_action") for j in state.jobs):
        state.active_scan.status = "ready"
        return
    if state.jobs:
        state.active_scan.status = "completed"
        return
    state.active_scan.status = prefer or "idle"


def compute_scan_counts(state: ScanState) -> dict[str, int]:
    matches_pending = sum(
        1
        for j in state.jobs
        if j.bucket == "match" and j.state in ("pending", "selected", "needs_action")
    )
    near_misses_pending = sum(
        1
        for j in state.jobs
        if j.bucket == "near_miss" and j.state in ("pending", "selected", "needs_action")
    )
    applied = sum(1 for j in state.jobs if j.state == "applied")
    applying = sum(1 for j in state.jobs if j.state == "applying")
    skipped = sum(1 for j in state.jobs if j.state == "skipped")
    waiting_blockers = sum(1 for b in state.blockers if b.status == "waiting")
    return {
        "matches_pending": matches_pending,
        "near_misses_pending": near_misses_pending,
        "applied": applied,
        "applying": applying,
        "skipped": skipped,
        "waiting_blockers": waiting_blockers,
        "total_jobs": len(state.jobs),
    }


def get_scan_dashboard_payload(project_root: Path, config: CvTailorConfig | None = None) -> dict[str, Any]:
    state = load_scan_state(project_root, config)
    data = state.model_dump(mode="json")
    data["counts"] = compute_scan_counts(state)
    return data


def start_scan_run(
    project_root: Path,
    *,
    platforms: Sequence[str] = (),
    role_focus: str = "all",
    recency: str = "week",
    mode: str = "shortlist",
    custom_titles: Sequence[str] = (),
    session_id: str = "",
    session_agent: str = "",
    session_title: str = "",
    config: CvTailorConfig | None = None,
) -> ScanState:
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    scan_id = f"scan-{uuid.uuid4().hex[:10]}"
    with _STATE_LOCK:
        state = _load_unlocked(path)
        state.custom_titles = _merge_custom_titles(state.custom_titles, custom_titles)
        state.active_scan = ActiveScan(
            scan_id=scan_id,
            status="scanning",
            started_at=now,
            updated_at=now,
            platforms=[str(p).strip() for p in platforms if str(p).strip()],
            role_focus=str(role_focus or "all"),
            recency=str(recency or "week"),
            mode=str(mode or "shortlist"),
            summary_note="",
            session_id=str(session_id or "").strip(),
            session_agent=str(session_agent or "").strip(),
            session_title=str(session_title or "").strip(),
        )
        _save_unlocked(path, state)
        return state


def record_scan_session(
    project_root: Path,
    *,
    session_id: str = "",
    session_agent: str = "",
    session_title: str = "",
    config: CvTailorConfig | None = None,
) -> ScanState:
    """Persist the active agent conversation ID, preset, and human-readable title."""
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    with _STATE_LOCK:
        state = _load_unlocked(path)
        changed = False
        if session_id and session_id.strip() != state.active_scan.session_id:
            state.active_scan.session_id = session_id.strip()
            changed = True
        if session_agent and session_agent.strip() != state.active_scan.session_agent:
            state.active_scan.session_agent = session_agent.strip()
            changed = True
        if session_title and session_title.strip() != state.active_scan.session_title:
            state.active_scan.session_title = session_title.strip()
            changed = True
        if changed:
            state.active_scan.updated_at = now
            _save_unlocked(path, state)
        return state


def _normalize_job_dict(raw: dict[str, Any], scan_id: str, now: str) -> ScanJob:
    company = str(raw.get("company") or "").strip()
    role = str(raw.get("role") or raw.get("role_title") or "").strip()
    if not company or not role:
        raise ValueError("Each scanned job must include non-empty 'company' and 'role'.")

    url = _validate_optional_http_url(str(raw.get("url") or raw.get("job_url") or ""))
    platform = str(raw.get("platform") or "").strip()
    if not platform and url:
        platform = infer_platform(url)

    raw_fit = raw.get("fit_pct")
    fit_pct: int | None = None
    if raw_fit is not None and str(raw_fit).strip() != "":
        fit_pct = max(0, min(100, int(raw_fit)))

    raw_bucket = str(raw.get("bucket") or "").strip().lower()
    if raw_bucket in ("near_miss", "near-miss", "nearmiss", "doubt", "doubts"):
        bucket: ScanBucket = "near_miss"
    elif raw_bucket in ("match", "strong_match", "strong"):
        bucket = "match"
    else:
        bucket = "match" if (fit_pct is None or fit_pct >= 80) else "near_miss"

    job_id = str(raw.get("id") or "").strip() or _make_job_id(company, role, url)
    state_val = str(raw.get("state") or "pending").strip().lower()
    if state_val not in ("pending", "selected", "applying", "needs_action", "applied", "skipped"):
        state_val = "pending"

    return ScanJob(
        id=job_id,
        scan_id=str(raw.get("scan_id") or scan_id),
        company=company,
        role=role,
        platform=platform,
        url=url,
        fit_pct=fit_pct,
        bucket=bucket,
        location=str(raw.get("location") or "").strip(),
        work_mode=str(raw.get("work_mode") or "").strip(),
        salary=str(raw.get("salary") or "").strip(),
        language=str(raw.get("language") or "es"),
        apply_type=str(raw.get("apply_type") or "unknown"),
        rationale=str(raw.get("rationale") or "").strip(),
        doubts=str(raw.get("doubts") or "").strip(),
        state=state_val,  # type: ignore[arg-type]
        app_id=str(raw.get("app_id") or "").strip(),
        created_at=str(raw.get("created_at") or now),
        updated_at=now,
    )


def upsert_scan_results(
    project_root: Path,
    jobs_data: Sequence[dict[str, Any]],
    *,
    replace: bool = True,
    scan_id: str = "",
    summary_note: str = "",
    status: ActiveScanStatus = "ready",
    config: CvTailorConfig | None = None,
) -> ScanState:
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    with _STATE_LOCK:
        state = _load_unlocked(path)
        effective_scan_id = scan_id or state.active_scan.scan_id or f"scan-{uuid.uuid4().hex[:10]}"

        base_jobs: list[ScanJob]
        if replace:
            # Preserve actively applying / needs_action / applied items from current state if needed
            base_jobs = [j for j in state.jobs if j.state in ("applying", "needs_action")]
        else:
            base_jobs = list(state.jobs)

        by_id: dict[str, ScanJob] = {j.id: j for j in base_jobs}
        by_key: dict[tuple[str, str], str] = {
            (j.company.lower(), j.role.lower()): j.id for j in base_jobs
        }
        by_url: dict[str, str] = {j.url.lower(): j.id for j in base_jobs if j.url}

        order: list[str] = [j.id for j in base_jobs]
        for raw in jobs_data:
            job = _normalize_job_dict(raw, effective_scan_id, now)
            key = (job.company.lower(), job.role.lower())
            existing_id = None
            if job.id in by_id:
                existing_id = job.id
            elif job.url and job.url.lower() in by_url:
                existing_id = by_url[job.url.lower()]
            elif key in by_key:
                existing_id = by_key[key]

            if existing_id and existing_id in by_id:
                prev = by_id[existing_id]
                job.id = existing_id
                job.created_at = prev.created_at
                if prev.state in ("applying", "needs_action", "applied") and "state" not in raw:
                    job.state = prev.state
                if prev.app_id and not job.app_id:
                    job.app_id = prev.app_id
                by_id[existing_id] = job
            else:
                by_id[job.id] = job
                order.append(job.id)

            by_key[key] = job.id
            if job.url:
                by_url[job.url.lower()] = job.id

        state.jobs = [by_id[jid] for jid in order if jid in by_id]
        state.active_scan.scan_id = effective_scan_id
        state.active_scan.updated_at = now
        if not state.active_scan.started_at:
            state.active_scan.started_at = now
        if summary_note:
            state.active_scan.summary_note = summary_note.strip()
        elif not state.active_scan.summary_note:
            matches_cnt = sum(1 for j in state.jobs if j.bucket == "match")
            near_cnt = sum(1 for j in state.jobs if j.bucket == "near_miss")
            state.active_scan.summary_note = (
                f"{matches_cnt} strong match(es), {near_cnt} notable near-miss(es)"
            )

        _recalculate_active_status(state, prefer=status)
        _save_unlocked(path, state)
        return state


def update_scan_job_state(
    project_root: Path,
    job_id: str,
    *,
    state: ScanJobState | None = None,
    app_id: str | None = None,
    doubts: str | None = None,
    bucket: ScanBucket | None = None,
    config: CvTailorConfig | None = None,
) -> tuple[ScanJob, ScanState]:
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    with _STATE_LOCK:
        scan_state = _load_unlocked(path)
        target: ScanJob | None = None
        for job in scan_state.jobs:
            if job.id == job_id:
                target = job
                break
        if target is None:
            raise FileNotFoundError(f"Scan job '{job_id}' not found.")

        if state is not None:
            target.state = state
        if app_id is not None:
            target.app_id = app_id.strip()
        if doubts is not None:
            target.doubts = doubts.strip()
        if bucket is not None:
            target.bucket = bucket
        target.updated_at = now

        scan_state.active_scan.updated_at = now
        _recalculate_active_status(scan_state)
        _save_unlocked(path, scan_state)
        return target, scan_state


def select_jobs_for_apply(
    project_root: Path,
    *,
    job_ids: Sequence[str] = (),
    scope: str = "selected",
    mutate: bool = True,
    config: CvTailorConfig | None = None,
) -> tuple[list[ScanJob], ScanState]:
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    id_set = {str(j).strip() for j in job_ids if str(j).strip()}

    with _STATE_LOCK:
        scan_state = _load_unlocked(path)
        chosen: list[ScanJob] = []
        for job in scan_state.jobs:
            if id_set:
                if job.id in id_set and job.state != "applied":
                    chosen.append(job)
            elif scope == "all_matches":
                if job.bucket == "match" and job.state in ("pending", "selected", "needs_action"):
                    chosen.append(job)
            elif scope == "all_pending":
                if job.state in ("pending", "selected", "needs_action"):
                    chosen.append(job)
            else:
                if job.state == "selected":
                    chosen.append(job)

        if not chosen:
            raise ValueError("No eligible scan jobs found to apply to.")

        if mutate:
            for job in chosen:
                job.state = "applying"
                job.updated_at = now
            scan_state.active_scan.updated_at = now
            _recalculate_active_status(scan_state)
            _save_unlocked(path, scan_state)
        return chosen, scan_state


def add_custom_title(
    project_root: Path,
    title: str,
    config: CvTailorConfig | None = None,
) -> ScanState:
    clean = re.sub(r"\s+", " ", (title or "")).strip()
    if not clean:
        raise ValueError("Job title cannot be empty.")
    path = scan_state_path(project_root, config)
    with _STATE_LOCK:
        state = _load_unlocked(path)
        state.custom_titles = _merge_custom_titles(state.custom_titles, [clean])
        _save_unlocked(path, state)
        return state


def remove_custom_title(
    project_root: Path,
    title: str,
    config: CvTailorConfig | None = None,
) -> ScanState:
    target = re.sub(r"\s+", " ", (title or "")).strip().lower()
    path = scan_state_path(project_root, config)
    with _STATE_LOCK:
        state = _load_unlocked(path)
        state.custom_titles = [t for t in state.custom_titles if t.lower() != target]
        _save_unlocked(path, state)
        return state


def add_scan_blocker(
    project_root: Path,
    *,
    kind: BlockerKind,
    title: str,
    message: str = "",
    url: str = "",
    company: str = "",
    role: str = "",
    platform: str = "",
    job_id: str = "",
    waiter_pid: int | None = None,
    config: CvTailorConfig | None = None,
) -> tuple[ScanBlocker, ScanState]:
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("Blocker title cannot be empty.")
    clean_url = _validate_optional_http_url(url)
    clean_platform = (platform or "").strip() or (infer_platform(clean_url) if clean_url else "")

    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    with _STATE_LOCK:
        state = _load_unlocked(path)
        blocker = ScanBlocker(
            job_id=job_id.strip(),
            company=company.strip(),
            role=role.strip(),
            platform=clean_platform,
            kind=kind,
            title=clean_title,
            message=message.strip(),
            url=clean_url,
            status="waiting",
            waiter_pid=waiter_pid,
            created_at=now,
            updated_at=now,
        )
        state.blockers.insert(0, blocker)

        if blocker.job_id:
            for job in state.jobs:
                if job.id == blocker.job_id:
                    job.state = "needs_action"
                    job.updated_at = now
                    break

        state.active_scan.updated_at = now
        state.active_scan.status = "blocked"
        _save_unlocked(path, state)
        return blocker, state


def is_pid_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def continue_scan_blocker(
    project_root: Path,
    blocker_id: str,
    *,
    user_note: str = "",
    config: CvTailorConfig | None = None,
) -> tuple[ScanBlocker, bool, ScanState]:
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    with _STATE_LOCK:
        state = _load_unlocked(path)
        target: ScanBlocker | None = None
        for blk in state.blockers:
            if blk.id == blocker_id:
                target = blk
                break
        if target is None:
            raise FileNotFoundError(f"Blocker '{blocker_id}' not found.")

        waiter_alive = is_pid_alive(target.waiter_pid)
        target.status = "resumed"
        if user_note.strip():
            target.user_note = user_note.strip()
        target.updated_at = now

        if target.job_id:
            for job in state.jobs:
                if job.id == target.job_id and job.state != "applied":
                    job.state = "applying"
                    job.updated_at = now
                    break

        state.active_scan.updated_at = now
        _recalculate_active_status(state)
        if state.active_scan.status == "idle" and any(b.status == "resumed" for b in state.blockers):
            state.active_scan.status = "applying"
        _save_unlocked(path, state)
        return target, waiter_alive, state


def resolve_scan_blocker(
    project_root: Path,
    blocker_id: str,
    *,
    mark_applied: bool = False,
    app_id: str = "",
    config: CvTailorConfig | None = None,
) -> tuple[ScanBlocker, ScanState]:
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    with _STATE_LOCK:
        state = _load_unlocked(path)
        target: ScanBlocker | None = None
        for blk in state.blockers:
            if blk.id == blocker_id:
                target = blk
                break
        if target is None:
            raise FileNotFoundError(f"Blocker '{blocker_id}' not found.")

        target.status = "resolved"
        target.waiter_pid = None
        target.updated_at = now

        if mark_applied and target.job_id:
            for job in state.jobs:
                if job.id == target.job_id:
                    job.state = "applied"
                    if app_id.strip():
                        job.app_id = app_id.strip()
                    job.updated_at = now
                    break

        state.active_scan.updated_at = now
        _recalculate_active_status(state)
        _save_unlocked(path, state)
        return target, state


def set_blocker_waiter(
    project_root: Path,
    blocker_id: str,
    pid: int | None,
    config: CvTailorConfig | None = None,
) -> None:
    path = scan_state_path(project_root, config)
    with _STATE_LOCK:
        state = _load_unlocked(path)
        for blk in state.blockers:
            if blk.id == blocker_id:
                blk.waiter_pid = pid
                blk.updated_at = _utc_now_iso()
                _save_unlocked(path, state)
                return
        raise FileNotFoundError(f"Blocker '{blocker_id}' not found.")


def wait_for_blocker_resume(
    project_root: Path,
    blocker_id: str,
    *,
    timeout_seconds: int = 600,
    poll_interval: float = 1.5,
    config: CvTailorConfig | None = None,
) -> ScanBlocker | None:
    set_blocker_waiter(project_root, blocker_id, os.getpid(), config=config)
    deadline = time.monotonic() + max(1, timeout_seconds)
    try:
        while time.monotonic() < deadline:
            state = load_scan_state(project_root, config)
            blk = next((b for b in state.blockers if b.id == blocker_id), None)
            if blk is None:
                return None
            if blk.status in ("resumed", "resolved"):
                return blk
            time.sleep(poll_interval)
        return None
    finally:
        try:
            set_blocker_waiter(project_root, blocker_id, None, config=config)
        except FileNotFoundError:
            pass


def clear_scan_results(
    project_root: Path,
    *,
    scope: str = "finished",
    config: CvTailorConfig | None = None,
) -> ScanState:
    path = scan_state_path(project_root, config)
    now = _utc_now_iso()
    with _STATE_LOCK:
        state = _load_unlocked(path)
        if scope == "all":
            state.jobs = []
            state.blockers = []
            state.active_scan.summary_note = ""
            state.active_scan.status = "idle"
        else:
            state.jobs = [j for j in state.jobs if j.state not in ("applied", "skipped")]
            state.blockers = [b for b in state.blockers if b.status != "resolved"]
            _recalculate_active_status(state)
        state.active_scan.updated_at = now
        _save_unlocked(path, state)
        return state
