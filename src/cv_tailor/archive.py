"""Application folder scaffolding, Drive export, and legacy migration."""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from cv_tailor.config import CvTailorConfig, check_export_mount, load_config
from cv_tailor.fetch_jd import detect_doc_label
from cv_tailor.formatting import (
    DocLabel,
    Lang,
    artifact_filename,
    clean_slug,
    filename_token,
    infer_platform,
    normalize_doc_label,
)
from cv_tailor.schema import (
    ApplicationStatus,
    SUBMITTED_STATUSES,
    load_status,
    load_tailored_cv,
    normalize_status,
)

MONTH_DIR_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@dataclass
class ExportResult:
    app_id: str
    exported_files: list[Path] = field(default_factory=list)
    skipped_unchanged: int = 0
    pruned_files: list[Path] = field(default_factory=list)
    skipped_reason: str = ""


@dataclass
class MigrationItem:
    old_rel: str
    new_rel: str
    old_status: str
    new_status: str
    doc_label: DocLabel
    file_renames: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class MigrationReport:
    items: list[MigrationItem] = field(default_factory=list)
    exported_count: int = 0
    drive_message: str = ""
    dry_run: bool = True


def applications_root(project_root: Path, config: CvTailorConfig | None = None) -> Path:
    cfg = config or load_config(project_root)
    root = cfg.resolve_applications_dir(project_root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def app_id_for(root: Path, app_dir: Path) -> str:
    """Return canonical relative application ID (e.g. '2026-12/ibm_qa-test-developer')."""
    return app_dir.resolve().relative_to(root.resolve()).as_posix()


def iter_application_dirs(root: Path) -> list[Path]:
    """Discover all application directories (both YYYY-MM/<app> and legacy flat folders)."""
    if not root.exists():
        return []

    found: list[Path] = []
    for child in sorted(root.iterdir(), reverse=True):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if (child / "status.yaml").exists():
            found.append(child)
            continue
        if MONTH_DIR_PATTERN.match(child.name):
            for sub in sorted(child.iterdir(), reverse=True):
                if sub.is_dir() and not sub.name.startswith(".") and (sub / "status.yaml").exists():
                    found.append(sub)
    return found


def resolve_application_dir(
    project_root: Path,
    target: str | Path,
    *,
    config: CvTailorConfig | None = None,
) -> Path:
    """Resolve a path, relative app ID, folder name, or unique substring to an application directory."""
    direct = Path(target).expanduser()
    if direct.is_dir() and (direct / "status.yaml").exists():
        return direct.resolve()

    root = applications_root(project_root, config)
    rel_candidate = root / str(target)
    if rel_candidate.is_dir() and (rel_candidate / "status.yaml").exists():
        return rel_candidate.resolve()

    query = str(target).strip().rstrip("/").lower()
    all_dirs = iter_application_dirs(root)

    exact_name = [d for d in all_dirs if d.name.lower() == query or app_id_for(root, d).lower() == query]
    if len(exact_name) == 1:
        return exact_name[0]

    partial = [
        d
        for d in all_dirs
        if query in d.name.lower() or query in app_id_for(root, d).lower()
    ]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        matches = ", ".join(app_id_for(root, d) for d in partial[:8])
        raise ValueError(f"Ambiguous application '{target}'. Matches: {matches}")

    raise FileNotFoundError(f"Application not found: '{target}' (checked {root})")


def _classify_dist_file(name: str) -> str | None:
    if name.endswith(".pdf"):
        if "_CoverLetter_" in name:
            return "cover_letter_pdf"
        if "_Resume_" in name or "_CV_" in name:
            return "cv_pdf"
    elif name.endswith(".docx"):
        if "_CoverLetter_" in name:
            return "cover_letter_docx"
        if "_Resume_" in name or "_CV_" in name:
            return "cv_docx"
    return None


def find_dist_artifacts(app_dir: Path, root: Path) -> dict[str, str]:
    """Find built resume, cover letter, and report paths relative to applications root."""
    artifacts: dict[str, str] = {
        "cv_pdf": "",
        "cv_docx": "",
        "cover_letter_pdf": "",
        "cover_letter_docx": "",
        "report_md": "",
    }
    dist = app_dir / "dist"
    if dist.exists():
        for file_path in sorted(dist.iterdir()):
            if not file_path.is_file():
                continue
            kind = _classify_dist_file(file_path.name)
            if kind:
                artifacts[kind] = file_path.relative_to(root).as_posix()

    report_path = app_dir / "report.md"
    if report_path.exists():
        artifacts["report_md"] = report_path.relative_to(root).as_posix()
    return artifacts


def _candidate_file_prefix(ascii_name: str) -> str:
    tokens = ascii_name.strip().split()
    if len(tokens) >= 2:
        return f"{filename_token(tokens[0])}_{filename_token(tokens[1])}"
    return filename_token(ascii_name)


def _target_app_dir(
    root: Path,
    *,
    company: str,
    role: str,
    app_date: str,
    config: CvTailorConfig,
) -> Path:
    month_dir = root / app_date[:7]
    month_dir.mkdir(parents=True, exist_ok=True)
    comp_slug = clean_slug(company, max_len=config.max_company_slug_len)
    role_slug = clean_slug(role, max_len=config.max_role_slug_len)
    base_name = f"{comp_slug}_{role_slug}"

    candidate = month_dir / base_name
    if not candidate.exists():
        return candidate

    # Reuse idempotently if it represents the same posting/date
    st_path = candidate / "status.yaml"
    if st_path.exists():
        try:
            existing = load_status(st_path)
            if existing.date == app_date and existing.company.lower() == company.lower():
                return candidate
        except Exception:
            pass

    idx = 2
    while True:
        alt = month_dir / f"{base_name}-{idx}"
        if not alt.exists():
            return alt
        idx += 1


def create_application(
    project_root: Path,
    *,
    company: str,
    role: str,
    language: Lang,
    jd_text: str | None = None,
    job_url: str = "",
    app_date: str | None = None,
    doc_label: DocLabel | None = None,
    location: str = "",
    work_mode: str = "",
    salary: str = "",
    platform: str = "",
    config: CvTailorConfig | None = None,
) -> Path:
    """Scaffold a new month-grouped application folder and sync trackers."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    today = app_date or date.today().isoformat()

    app_dir = _target_app_dir(root, company=company, role=role, app_date=today, config=cfg)
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "dist").mkdir(exist_ok=True)

    resolved_doc_label = doc_label
    if resolved_doc_label is None and jd_text:
        resolved_doc_label = detect_doc_label(jd_text)
    if resolved_doc_label is None:
        resolved_doc_label = cfg.default_doc_label

    resolved_platform = platform or infer_platform(job_url)

    jd_path = app_dir / "job_description.md"
    if not jd_path.exists() or jd_text is not None:
        meta_lines = [
            f"# {role} — {company}",
            "",
            f"- **Date Saved**: {today}",
            f"- **Language**: {language}",
            f"- **Document Label**: {resolved_doc_label}",
            f"- **Job URL**: {job_url or 'N/A'}",
        ]
        if resolved_platform:
            meta_lines.append(f"- **Platform**: {resolved_platform}")
        if location:
            meta_lines.append(f"- **Location**: {location}")
        if work_mode:
            meta_lines.append(f"- **Work Mode**: {work_mode}")
        if salary:
            meta_lines.append(f"- **Salary**: {salary}")
        meta_lines.extend(["", "---", "", (jd_text or "<!-- Paste full job description here -->").strip(), ""])
        jd_path.write_text("\n".join(meta_lines), encoding="utf-8")

    status_path = app_dir / "status.yaml"
    if not status_path.exists():
        status_obj = ApplicationStatus(
            company=company,
            role_title=role,
            language=language,
            doc_label=resolved_doc_label,
            date=today,
            updated_at=today,
            status="draft",
            fit_score="",
            platform=resolved_platform,
            location=location,
            work_mode=work_mode,
            salary=salary,
            job_url=job_url,
            notes="",
        )
        write_status_file(status_path, status_obj)

    sync_index(project_root, config=cfg)
    return app_dir


def write_status_file(status_path: Path, status_obj: ApplicationStatus) -> None:
    """Persist ApplicationStatus cleanly to status.yaml."""
    payload = status_obj.model_dump(exclude_none=True)
    status_path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def update_status_file(
    app_dir: Path,
    *,
    status: str | None = None,
    fit_score: str | None = None,
    applied_date: str | None = None,
    doc_label: DocLabel | str | None = None,
    platform: str | None = None,
    location: str | None = None,
    work_mode: str | None = None,
    salary: str | None = None,
    notes: str | None = None,
) -> ApplicationStatus:
    """Update status.yaml inside an application folder with automatic date tracking."""
    status_path = app_dir / "status.yaml"
    current = load_status(status_path)
    data = current.model_dump()
    today = date.today().isoformat()

    if status is not None:
        normalized = normalize_status(status)
        data["status"] = normalized
        if normalized in SUBMITTED_STATUSES and not (applied_date or data.get("applied_date")):
            data["applied_date"] = today

    if applied_date is not None:
        data["applied_date"] = applied_date

    if fit_score is not None:
        data["fit_score"] = fit_score
        # Force recomputation of fit_score_pct & fit_label from the new fit_score string
        data["fit_score_pct"] = None
        data["fit_label"] = ""

    if doc_label is not None:
        data["doc_label"] = normalize_doc_label(doc_label, default=current.doc_label)
    if platform is not None:
        data["platform"] = platform
    if location is not None:
        data["location"] = location
    if work_mode is not None:
        data["work_mode"] = work_mode
    if salary is not None:
        data["salary"] = salary
    if notes is not None:
        data["notes"] = notes

    data["updated_at"] = today
    updated = ApplicationStatus.model_validate(data)
    write_status_file(status_path, updated)
    return updated


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _files_identical(src: Path, dst: Path) -> bool:
    if not dst.exists():
        return False
    if src.stat().st_size != dst.stat().st_size:
        return False
    return _sha256(src) == _sha256(dst)


def export_application_to_drive(
    project_root: Path,
    app_dir: Path,
    *,
    config: CvTailorConfig | None = None,
    dry_run: bool = False,
    include_report: bool | None = None,
) -> ExportResult:
    """Copy final built deliverables for one application into Google Drive (flat inside app folder)."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    rel_id = app_id_for(root, app_dir)
    result = ExportResult(app_id=rel_id)

    if not cfg.export_enabled:
        result.skipped_reason = "Export disabled in configuration."
        return result
    if not cfg.export_dir.strip():
        result.skipped_reason = "Export directory is not configured."
        return result

    export_base = cfg.resolve_export_dir()
    ok, reason = check_export_mount(export_base)
    if not ok:
        result.skipped_reason = reason
        return result

    target_dir = export_base / rel_id
    dist_dir = app_dir / "dist"
    desired_files: list[Path] = []
    if dist_dir.exists():
        for f in sorted(dist_dir.iterdir()):
            if not f.is_file():
                continue
            if f.suffix.lower() == ".docx" and not cfg.export_include_docx:
                continue
            if f.suffix.lower() in (".pdf", ".docx"):
                desired_files.append(f)

    want_report = cfg.export_include_report if include_report is None else include_report
    if want_report and (app_dir / "report.md").exists():
        desired_files.append(app_dir / "report.md")

    desired_names = {f.name for f in desired_files}

    try:
        if not dry_run:
            target_dir.mkdir(parents=True, exist_ok=True)

        for src in desired_files:
            dst = target_dir / src.name
            if _files_identical(src, dst):
                result.skipped_unchanged += 1
                continue
            if not dry_run:
                shutil.copy2(src, dst)
            result.exported_files.append(dst)

        # Prune stale files inside the Drive application folder that were replaced/removed locally
        if target_dir.exists():
            for existing in sorted(target_dir.iterdir()):
                if existing.is_file() and existing.name not in desired_names:
                    if not dry_run:
                        existing.unlink()
                    result.pruned_files.append(existing)
    except OSError as exc:
        result.skipped_reason = (
            f"Drive filesystem error while syncing to {target_dir}: {exc}. "
            "Check rclone mount / Google Drive API rate limit and retry with 'cv-tailor export-drive'."
        )

    return result


def export_all_to_drive(
    project_root: Path,
    *,
    config: CvTailorConfig | None = None,
    dry_run: bool = False,
    include_report: bool | None = None,
) -> list[ExportResult]:
    """Export all applications' deliverables to Google Drive."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    results: list[ExportResult] = []
    for app_dir in iter_application_dirs(root):
        res = export_application_to_drive(
            project_root,
            app_dir,
            config=cfg,
            dry_run=dry_run,
            include_report=include_report,
        )
        results.append(res)
        if res.skipped_reason:
            break
    return results


def _infer_doc_label_for_app(app_dir: Path, st: ApplicationStatus) -> DocLabel:
    # 1. Respect an existing _Resume_ file if the user already named it that way (e.g., TTEC)
    dist_dir = app_dir / "dist"
    if dist_dir.exists():
        for f in dist_dir.iterdir():
            if "_Resume_" in f.name:
                return "Resume"
    # 2. Respect explicit tailored_cv.yaml doc_label if set
    tcv_path = app_dir / "tailored_cv.yaml"
    if tcv_path.exists():
        try:
            tcv = load_tailored_cv(tcv_path)
            if tcv.meta.doc_label:
                return tcv.meta.doc_label
        except Exception:
            pass
    # 3. Check job_description.md text for "resume" vs "cv"
    jd_path = app_dir / "job_description.md"
    if jd_path.exists():
        detected = detect_doc_label(jd_path.read_text(encoding="utf-8"))
        if detected:
            return detected
    return st.doc_label


def migrate_applications(
    project_root: Path,
    *,
    candidate_ascii_name: str = "Candidate Name",
    config: CvTailorConfig | None = None,
    dry_run: bool = True,
    sync_drive: bool = True,
) -> MigrationReport:
    """Migrate legacy YYYY-MM-DD_* folders to YYYY-MM/company_role and clean filenames."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    report = MigrationReport(dry_run=dry_run)
    prefix = _candidate_file_prefix(candidate_ascii_name)

    app_dirs = sorted(iter_application_dirs(root), key=lambda p: app_id_for(root, p))
    planned_targets: set[Path] = set()

    for app_dir in app_dirs:
        st_path = app_dir / "status.yaml"
        raw_yaml = yaml.safe_load(st_path.read_text(encoding="utf-8")) or {}
        raw_status = str(raw_yaml.get("status", "draft"))
        st = load_status(st_path)
        doc_label = _infer_doc_label_for_app(app_dir, st)

        month = st.date[:7] if len(st.date) >= 7 else "unknown"
        comp_slug = clean_slug(st.company, max_len=cfg.max_company_slug_len)
        role_slug = clean_slug(st.role_title, max_len=cfg.max_role_slug_len)
        target_parent = root / month
        base_name = f"{comp_slug}_{role_slug}"
        target_dir = target_parent / base_name

        # If already at target_dir, keep in place; otherwise avoid collisions
        if app_dir.resolve() != target_dir.resolve():
            idx = 2
            while target_dir in planned_targets or (target_dir.exists() and target_dir.resolve() != app_dir.resolve()):
                target_dir = target_parent / f"{base_name}-{idx}"
                idx += 1
        planned_targets.add(target_dir)

        dist_dir = app_dir / "dist"
        file_renames: list[tuple[str, str]] = []
        if dist_dir.exists():
            for f in sorted(dist_dir.iterdir()):
                if not f.is_file():
                    continue
                kind = _classify_dist_file(f.name)
                if not kind:
                    continue
                doc_kind = "cover_letter" if kind.startswith("cover_letter") else "resume"
                new_name = artifact_filename(
                    prefix,
                    doc_kind,  # type: ignore[arg-type]
                    doc_label,
                    st.company,
                    st.role_title,
                    f.suffix,
                    max_company_len=cfg.max_company_file_len,
                    max_role_len=cfg.max_role_file_len,
                )
                if f.name != new_name:
                    file_renames.append((f.name, new_name))

        old_rel = app_id_for(root, app_dir)
        new_rel = target_dir.relative_to(root).as_posix()
        item = MigrationItem(
            old_rel=old_rel,
            new_rel=new_rel,
            old_status=raw_status,
            new_status=st.status,
            doc_label=doc_label,
            file_renames=file_renames,
        )
        report.items.append(item)

        if not dry_run:
            # Update status.yaml with normalized status, doc_label, parsed fit %, platform
            updated_data = st.model_dump()
            updated_data["doc_label"] = doc_label
            if st.status in SUBMITTED_STATUSES and not st.applied_date:
                updated_data["applied_date"] = st.date
            updated_data["updated_at"] = st.updated_at or date.today().isoformat()
            write_status_file(st_path, ApplicationStatus.model_validate(updated_data))

            # Rename files inside dist/ before moving folder
            for old_name, new_name in file_renames:
                src_f = dist_dir / old_name
                dst_f = dist_dir / new_name
                if src_f.exists() and not dst_f.exists():
                    src_f.rename(dst_f)

            if app_dir.resolve() != target_dir.resolve():
                target_parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(app_dir), str(target_dir))

    if not dry_run:
        sync_index(project_root, config=cfg, import_edits=False, export_drive=sync_drive)
        if sync_drive and cfg.export_enabled:
            export_results = export_all_to_drive(project_root, config=cfg, dry_run=False)
            for res in export_results:
                if res.skipped_reason and "mount" in res.skipped_reason.lower():
                    report.drive_message = res.skipped_reason
                    break
                report.exported_count += len(res.exported_files)
            if not report.drive_message:
                report.drive_message = f"Synced {len(export_results)} application folder(s) to {cfg.resolve_export_dir()}"

    return report


def sync_index(
    project_root: Path,
    *,
    config: CvTailorConfig | None = None,
    import_edits: bool = True,
    export_drive: bool = False,
) -> Path:
    """Delegate tracker generation (index.csv + tracker.xlsx) to cv_tailor.tracker."""
    from cv_tailor.tracker import sync_tracker

    result = sync_tracker(
        project_root,
        config=config,
        import_edits=import_edits,
        export_drive=export_drive,
    )
    return result.csv_path
