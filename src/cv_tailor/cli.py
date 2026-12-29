"""Command-line interface for cv-tailor."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import webbrowser
from datetime import date
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from cv_tailor.archive import (
    app_id_for,
    applications_root,
    create_application,
    export_all_to_drive,
    export_application_to_drive,
    migrate_applications,
    resolve_application_dir,
    update_status_file,
)
from cv_tailor.config import (
    AgentConfig,
    load_config,
    load_email_credentials,
    save_agent_config,
    write_email_credentials,
)
from cv_tailor.job_hunt import (
    AUTO_DETECT_ORDER,
    detect_installed_agents,
    resolve_agent,
    sync_runtime_scan_session,
)
from cv_tailor.email_imap import test_imap_connection
from cv_tailor.email_sync import (
    approve_suggestion,
    dismiss_suggestion,
    load_email_queue,
    sync_email,
)
from cv_tailor.fetch_jd import fetch_job_url
from cv_tailor.formatting import (
    DocLabel,
    Lang,
    artifact_filename,
    filename_token,
    normalize_doc_label,
)
from cv_tailor.render_docx import render_cover_letter_docx, render_resume_docx
from cv_tailor.render_pdf import render_cover_letter_pdf, render_resume_pdf
from cv_tailor.scan_state import (
    add_scan_blocker,
    get_scan_dashboard_payload,
    load_scan_state,
    resolve_scan_blocker,
    update_scan_job_state,
    upsert_scan_results,
    wait_for_blocker_resume,
)
from cv_tailor.schema import (
    STATUS_LABELS,
    STATUS_ORDER,
    SUBMITTED_STATUSES,
    load_cover_letter,
    load_master_cv,
    load_status,
    load_tailored_cv,
    normalize_status,
)
from cv_tailor.tracker import collect_tracker_rows, sync_tracker
from cv_tailor.ui_server import create_dashboard_server
from cv_tailor.verify import (
    expected_resume_headers,
    verify_cover_letter,
    verify_pdf,
    verify_tailored_cv,
)

app = typer.Typer(
    name="cv-tailor",
    help="Bilingual CV & cover letter tailoring pipeline with truthfulness, Drive sync & interactive tracking.",
    no_args_is_help=True,
)
console = Console()

RICH_STATUS_STYLES: dict[str, str] = {
    "draft": "dim",
    "ready": "cyan",
    "sent": "blue",
    "received": "bright_cyan",
    "viewed": "sky_blue2",
    "in_process": "yellow",
    "interview": "magenta",
    "offer": "green",
    "accepted": "bold green",
    "not_selected": "red",
    "ghosted": "bright_black",
    "withdrawn": "dim",
}


def _default_project_root() -> Path:
    """Resolve project root (directory containing data/master_cv.yaml)."""
    cwd = Path.cwd()
    if (cwd / "data" / "master_cv.yaml").exists():
        return cwd
    pkg_root = Path(__file__).resolve().parents[2]
    if (pkg_root / "data" / "master_cv.yaml").exists():
        return pkg_root
    return cwd


def _resolve_master(master: Optional[Path]) -> Path:
    if master is not None:
        return master
    return _default_project_root() / "data" / "master_cv.yaml"


def _candidate_file_prefix(ascii_name: str) -> str:
    """Convert 'Alex Rivera' -> 'Alex_Rivera' for crisp filenames."""
    tokens = ascii_name.strip().split()
    if len(tokens) >= 2:
        return f"{filename_token(tokens[0])}_{filename_token(tokens[1])}"
    return filename_token(ascii_name)


def _clean_stale_dist(dist_dir: Path, kind: str, keep_names: set[str]) -> list[Path]:
    """Remove outdated resume or cover letter files in dist/ before/after building."""
    removed: list[Path] = []
    if not dist_dir.exists():
        return removed
    for f in dist_dir.iterdir():
        if not f.is_file() or f.name in keep_names:
            continue
        if kind == "resume" and ("_CV_" in f.name or "_Resume_" in f.name):
            f.unlink()
            removed.append(f)
        elif kind == "cover_letter" and "_CoverLetter_" in f.name:
            f.unlink()
            removed.append(f)
    return removed


@app.command("validate-master")
def validate_master_cmd(
    master: Optional[Path] = typer.Option(None, "--master", help="Path to master_cv.yaml"),
) -> None:
    """Validate data/master_cv.yaml against the MasterCV schema."""
    master_path = _resolve_master(master)
    try:
        cv = load_master_cv(master_path)
    except Exception as exc:
        console.print(f"[red]Master CV validation failed:[/red] {exc}")
        raise typer.Exit(code=1)

    total_skills = sum(len(cat.items) for cat in cv.skills)
    total_bullets = sum(len(e.bullets) for e in cv.experience) + sum(
        len(p.bullets) for p in cv.projects
    )
    console.print(f"[green]OK[/green] Master CV valid: [bold]{cv.personal.full_name}[/bold]")
    console.print(
        f"  Experience roles: {len(cv.experience)} | Projects: {len(cv.projects)} | "
        f"Bullets: {total_bullets} | Education: {len(cv.education)} | "
        f"Certifications: {len(cv.certifications)} | Skills: {total_skills}"
    )


@app.command("fetch-jd")
def fetch_jd_cmd(
    url: str = typer.Argument(..., help="Public job posting URL to fetch and extract"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Optional path to save extracted Markdown"),
    as_json: bool = typer.Option(False, "--json", help="Emit structured JSON output"),
) -> None:
    """Fetch a public job posting URL and extract company, role, language, and clean Markdown JD."""
    fetched = fetch_job_url(url)

    if as_json:
        typer.echo(fetched.model_dump_json(indent=2))
        if fetched.status != "ok":
            raise typer.Exit(code=2)
        return

    if fetched.status != "ok":
        console.print(f"[yellow]{fetched.status.upper()}:[/yellow] {fetched.reason}")
        raise typer.Exit(code=2)

    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(fetched.description_md + "\n", encoding="utf-8")
        console.print(f"[green]Saved extracted JD to:[/green] {out}")

    console.print(f"[green]Extracted via {fetched.extraction_method}[/green]")
    console.print(f"  Company:   {fetched.company or '(not detected)'}")
    console.print(f"  Role:      {fetched.role_title or '(not detected)'}")
    console.print(f"  Platform:  {fetched.platform or '(not detected)'}")
    console.print(f"  Location:  {fetched.location or '(not detected)'}")
    console.print(f"  Work Mode: {fetched.work_mode or '(not detected)'}")
    console.print(f"  Salary:    {fetched.salary or '(not detected)'}")
    console.print(f"  Language:  {fetched.language}")
    console.print(f"  Doc Label: {fetched.doc_label or '(not detected)'}")
    console.print(f"  Length:    {len(fetched.description_md)} chars")


@app.command("new")
def new_cmd(
    company: Optional[str] = typer.Option(None, "--company", "-c", help="Target company name (auto-filled with --fetch)"),
    role: Optional[str] = typer.Option(None, "--role", "-r", help="Target job title (auto-filled with --fetch)"),
    lang: Optional[Lang] = typer.Option(None, "--lang", "-l", help="Resume language: en or es (auto-detected with --fetch)"),
    doc_label: Optional[str] = typer.Option(None, "--doc-label", help="Output filename label: CV or Resume"),
    jd_file: Optional[Path] = typer.Option(None, "--jd-file", help="Optional path to a JD text/markdown file"),
    job_url: str = typer.Option("", "--job-url", help="Optional job posting URL"),
    fetch: bool = typer.Option(False, "--fetch", help="Fetch and extract metadata + JD from --job-url"),
    location: str = typer.Option("", "--location", help="Job location (e.g. Austin, TX / Remote)"),
    work_mode: str = typer.Option("", "--work-mode", help="Work mode (Remote, Hybrid, On-site)"),
    salary: str = typer.Option("", "--salary", help="Salary range if listed"),
    platform: str = typer.Option("", "--platform", help="Source platform (e.g. LinkedIn, Indeed, OCCMundial)"),
    app_date: Optional[str] = typer.Option(None, "--date", help="Override YYYY-MM-DD date"),
) -> None:
    """Scaffold a new month-grouped application folder under applications/YYYY-MM/ and sync trackers."""
    project_root = _default_project_root()
    cfg = load_config(project_root)

    jd_text = jd_file.read_text(encoding="utf-8") if jd_file is not None else None
    resolved_company = company
    resolved_role = role
    resolved_lang: Lang = lang or "en"
    resolved_url = job_url
    resolved_location = location
    resolved_work_mode = work_mode
    resolved_salary = salary
    resolved_platform = platform
    resolved_doc_label: DocLabel | None = normalize_doc_label(doc_label) if doc_label else None

    if fetch:
        if not job_url:
            console.print("[red]ERROR:[/red] --fetch requires --job-url.")
            raise typer.Exit(code=1)
        fetched = fetch_job_url(job_url)
        if fetched.status != "ok":
            console.print(f"[yellow]{fetched.status.upper()}:[/yellow] {fetched.reason}")
            raise typer.Exit(code=2)
        resolved_company = resolved_company or fetched.company
        resolved_role = resolved_role or fetched.role_title
        resolved_lang = lang or fetched.language
        resolved_url = fetched.url
        resolved_location = resolved_location or fetched.location
        resolved_work_mode = resolved_work_mode or fetched.work_mode
        resolved_salary = resolved_salary or fetched.salary
        resolved_platform = resolved_platform or fetched.platform
        if resolved_doc_label is None:
            resolved_doc_label = fetched.doc_label
        if jd_text is None:
            jd_text = fetched.description_md
        console.print(
            f"[green]Fetched JD ({fetched.extraction_method}):[/green] "
            f"{resolved_role or '?'} @ {resolved_company or '?'} [{resolved_lang}]"
        )

    if not resolved_company or not resolved_role:
        console.print(
            "[red]ERROR:[/red] Both --company and --role are required "
            "(either explicitly or extracted via --job-url ... --fetch)."
        )
        raise typer.Exit(code=1)

    app_dir = create_application(
        project_root,
        company=resolved_company,
        role=resolved_role,
        language=resolved_lang,
        jd_text=jd_text,
        job_url=resolved_url,
        app_date=app_date,
        doc_label=resolved_doc_label,
        location=resolved_location,
        work_mode=resolved_work_mode,
        salary=resolved_salary,
        platform=resolved_platform,
        config=cfg,
    )
    console.print(f"[green]Created application folder:[/green] {app_dir}")


@app.command("verify")
def verify_cmd(
    app_ref: str = typer.Argument(..., help="Application path, ID (YYYY-MM/company_role), or unique name"),
    master: Optional[Path] = typer.Option(None, "--master", help="Path to master_cv.yaml"),
) -> None:
    """Run schema & programmatic truthfulness checks on tailored_cv.yaml and cover_letter.yaml."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    try:
        app_dir = resolve_application_dir(project_root, app_ref, config=cfg)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    master_cv = load_master_cv(_resolve_master(master))
    tailored = load_tailored_cv(app_dir / "tailored_cv.yaml")

    cv_res = verify_tailored_cv(master_cv, tailored)
    all_errors = list(cv_res.errors)
    all_warnings = list(cv_res.warnings)

    cl_path = app_dir / "cover_letter.yaml"
    if cl_path.exists():
        cover_letter = load_cover_letter(cl_path)
        cl_res = verify_cover_letter(tailored, cover_letter, master_cv)
        all_errors.extend(cl_res.errors)
        all_warnings.extend(cl_res.warnings)

    for w in all_warnings:
        console.print(f"[yellow]WARNING:[/yellow] {w}")

    if all_errors:
        for err in all_errors:
            console.print(f"[red]ERROR:[/red] {err}")
        raise typer.Exit(code=1)

    console.print(
        f"[green]VERIFIED[/green] {app_dir.name} passed truthfulness & schema checks "
        f"({len(all_warnings)} warning(s))."
    )


@app.command("build")
def build_cmd(
    app_ref: str = typer.Argument(..., help="Application path, ID (YYYY-MM/company_role), or unique name"),
    master: Optional[Path] = typer.Option(None, "--master", help="Path to master_cv.yaml"),
    allow_multipage: bool = typer.Option(
        False, "--allow-multipage", help="Allow tailored resume PDF to exceed 1 page"
    ),
    skip_cover_letter: bool = typer.Option(
        False, "--skip-cover-letter", help="Only build the resume (skip cover_letter.yaml)"
    ),
    no_docx: bool = typer.Option(False, "--no-docx", help="Skip .docx generation (build PDF only)"),
    no_export: bool = typer.Option(False, "--no-export", help="Skip syncing built deliverables to Google Drive"),
    doc_label: Optional[str] = typer.Option(None, "--doc-label", help="Override filename label: CV or Resume"),
    fit_score: Optional[str] = typer.Option(None, "--fit-score", help="Record fit score in status.yaml"),
    status: Optional[str] = typer.Option(None, "--status", help="Update status in status.yaml"),
) -> None:
    """Verify truthfulness, export clean PDF (+ optional DOCX), audit ATS output, sync tracker & Drive."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    try:
        app_dir = resolve_application_dir(project_root, app_ref, config=cfg)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    master_cv = load_master_cv(_resolve_master(master))
    tailored = load_tailored_cv(app_dir / "tailored_cv.yaml")

    cv_res = verify_tailored_cv(master_cv, tailored)
    for w in cv_res.warnings:
        console.print(f"[yellow]WARNING:[/yellow] {w}")
    if not cv_res.passed:
        for err in cv_res.errors:
            console.print(f"[red]TRUTHFULNESS ERROR:[/red] {err}")
        raise typer.Exit(code=1)

    status_path = app_dir / "status.yaml"
    existing_status = load_status(status_path) if status_path.exists() else None

    if doc_label:
        resolved_doc_label = normalize_doc_label(doc_label)
    elif tailored.meta.doc_label:
        resolved_doc_label = tailored.meta.doc_label
    elif existing_status is not None:
        resolved_doc_label = existing_status.doc_label
    else:
        resolved_doc_label = cfg.default_doc_label

    build_docx = cfg.default_build_docx and not no_docx
    prefix = _candidate_file_prefix(master_cv.personal.ascii_name)
    dist_dir = app_dir / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)

    cv_pdf_name = artifact_filename(
        prefix,
        "resume",
        resolved_doc_label,
        tailored.meta.company,
        tailored.meta.role_title,
        "pdf",
        max_company_len=cfg.max_company_file_len,
        max_role_len=cfg.max_role_file_len,
    )
    cv_docx_name = artifact_filename(
        prefix,
        "resume",
        resolved_doc_label,
        tailored.meta.company,
        tailored.meta.role_title,
        "docx",
        max_company_len=cfg.max_company_file_len,
        max_role_len=cfg.max_role_file_len,
    )
    cv_pdf = dist_dir / cv_pdf_name
    cv_docx = dist_dir / cv_docx_name

    keep_resume = {cv_pdf_name}
    if build_docx:
        keep_resume.add(cv_docx_name)
    _clean_stale_dist(dist_dir, "resume", keep_resume)

    render_resume_pdf(tailored, cv_pdf)
    if build_docx:
        render_resume_docx(tailored, cv_docx)

    pdf_audit = verify_pdf(
        cv_pdf,
        tailored.contact.full_name,
        expected_headers=expected_resume_headers(tailored),
        allow_multipage=allow_multipage,
    )
    if not pdf_audit.passed:
        for err in pdf_audit.errors:
            console.print(f"[red]PDF AUDIT ERROR:[/red] {err}")
        raise typer.Exit(code=1)

    console.print(f"[green]Built {resolved_doc_label} PDF ({pdf_audit.page_count} page):[/green] {cv_pdf}")
    if build_docx:
        console.print(f"[green]Built {resolved_doc_label} DOCX:[/green] {cv_docx}")

    cl_path = app_dir / "cover_letter.yaml"
    if not skip_cover_letter and cl_path.exists():
        letter = load_cover_letter(cl_path)
        cl_check = verify_cover_letter(tailored, letter, master_cv)
        for w in cl_check.warnings:
            console.print(f"[yellow]WARNING:[/yellow] {w}")
        if not cl_check.passed:
            for err in cl_check.errors:
                console.print(f"[red]COVER LETTER ERROR:[/red] {err}")
            raise typer.Exit(code=1)

        cl_pdf_name = artifact_filename(
            prefix,
            "cover_letter",
            resolved_doc_label,
            tailored.meta.company,
            tailored.meta.role_title,
            "pdf",
            max_company_len=cfg.max_company_file_len,
            max_role_len=cfg.max_role_file_len,
        )
        cl_docx_name = artifact_filename(
            prefix,
            "cover_letter",
            resolved_doc_label,
            tailored.meta.company,
            tailored.meta.role_title,
            "docx",
            max_company_len=cfg.max_company_file_len,
            max_role_len=cfg.max_role_file_len,
        )
        cl_pdf = dist_dir / cl_pdf_name
        cl_docx = dist_dir / cl_docx_name

        keep_cl = {cl_pdf_name}
        if build_docx:
            keep_cl.add(cl_docx_name)
        _clean_stale_dist(dist_dir, "cover_letter", keep_cl)

        render_cover_letter_pdf(tailored, letter, cl_pdf)
        if build_docx:
            render_cover_letter_docx(tailored, letter, cl_docx)

        cl_audit = verify_pdf(cl_pdf, tailored.contact.full_name, allow_multipage=False)
        if not cl_audit.passed:
            for err in cl_audit.errors:
                console.print(f"[red]COVER LETTER PDF AUDIT ERROR:[/red] {err}")
            raise typer.Exit(code=1)

        console.print(f"[green]Built Cover Letter PDF ({cl_audit.page_count} page):[/green] {cl_pdf}")
        if build_docx:
            console.print(f"[green]Built Cover Letter DOCX:[/green] {cl_docx}")

    if existing_status is not None:
        # Only promote draft -> ready automatically; never downgrade sent/interview/etc.
        target_status: str | None = status
        if target_status is None and existing_status.status == "draft":
            target_status = "ready"
        update_status_file(
            app_dir,
            status=target_status,
            fit_score=fit_score,
            doc_label=resolved_doc_label,
        )

    should_export = cfg.export_enabled and not no_export
    if should_export:
        exp_res = export_application_to_drive(project_root, app_dir, config=cfg)
        if exp_res.skipped_reason:
            console.print(f"[yellow]Drive Export Skipped:[/yellow] {exp_res.skipped_reason}")
        else:
            console.print(
                f"[green]Exported to Drive:[/green] {len(exp_res.exported_files)} copied, "
                f"{exp_res.skipped_unchanged} unchanged, {len(exp_res.pruned_files)} pruned"
            )

    sync_res = sync_tracker(
        project_root,
        config=cfg,
        import_edits=False,
        export_drive=should_export,
    )
    for w in sync_res.warnings:
        console.print(f"[yellow]WARNING:[/yellow] {w}")
    console.print(f"[green]Updated trackers:[/green] {sync_res.xlsx_path} & {sync_res.csv_path}")


@app.command("set-status")
def set_status_cmd(
    app_ref: str = typer.Argument(..., help="Application path, ID (YYYY-MM/company_role), or unique name"),
    status: Optional[str] = typer.Option(
        None,
        "--status",
        help="draft|ready|sent|received|viewed|in_process|interview|offer|accepted|not_selected|ghosted|withdrawn",
    ),
    fit_score: Optional[str] = typer.Option(None, "--fit-score", help="Fit score label (e.g. '85% — Strong Fit')"),
    applied_date: Optional[str] = typer.Option(None, "--applied-date", help="Date submitted (YYYY-MM-DD)"),
    doc_label: Optional[str] = typer.Option(None, "--doc-label", help="CV or Resume"),
    platform: Optional[str] = typer.Option(None, "--platform", help="Source platform"),
    location: Optional[str] = typer.Option(None, "--location", help="Location"),
    work_mode: Optional[str] = typer.Option(None, "--work-mode", help="Remote / Hybrid / On-site"),
    salary: Optional[str] = typer.Option(None, "--salary", help="Salary range"),
    notes: Optional[str] = typer.Option(None, "--notes", help="Optional notes"),
    no_export: bool = typer.Option(False, "--no-export", help="Skip syncing tracker to Google Drive"),
) -> None:
    """Update status metadata for an application and refresh tracker.xlsx + index.csv."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    try:
        app_dir = resolve_application_dir(project_root, app_ref, config=cfg)
        updated = update_status_file(
            app_dir,
            status=status,
            fit_score=fit_score,
            applied_date=applied_date,
            doc_label=doc_label,
            platform=platform,
            location=location,
            work_mode=work_mode,
            salary=salary,
            notes=notes,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    sync_res = sync_tracker(
        project_root,
        config=cfg,
        import_edits=False,
        export_drive=cfg.export_enabled and not no_export,
    )
    label = STATUS_LABELS.get(updated.status, updated.status)
    console.print(
        f"[green]Updated[/green] {app_dir.name}: status={label}, "
        f"fit_score={updated.fit_score or '-'}, applied={updated.applied_date or '-'}"
    )
    if sync_res.drive_synced:
        console.print(f"[green]{sync_res.drive_message}[/green]")


@app.command("list")
def list_cmd(
    status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by status key or label"),
    lang: Optional[Lang] = typer.Option(None, "--lang", "-l", help="Filter by language (en|es)"),
    month: Optional[str] = typer.Option(None, "--month", "-m", help="Filter by month (YYYY-MM)"),
    platform: Optional[str] = typer.Option(None, "--platform", "-p", help="Filter by platform"),
    min_fit: Optional[int] = typer.Option(None, "--min-fit", help="Minimum numeric fit %"),
    search: Optional[str] = typer.Option(None, "--search", "-q", help="Search company, role, or notes"),
    sort: str = typer.Option("date", "--sort", help="Sort by: date|fit|company|status"),
    no_import: bool = typer.Option(False, "--no-import", help="Do not import Calc edits before listing"),
) -> None:
    """Display tracked job applications with filtering, sorting, and live status badges."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    sync_res = sync_tracker(project_root, config=cfg, import_edits=not no_import, export_drive=False)

    for imp in sync_res.imported_edits:
        console.print(f"[cyan]Imported Calc edit:[/cyan] {imp}")

    rows = collect_tracker_rows(project_root, config=cfg)

    if status:
        target_status = normalize_status(status)
        rows = [r for r in rows if r.status == target_status]
    if lang:
        rows = [r for r in rows if r.language == lang]
    if month:
        rows = [r for r in rows if r.month == month]
    if platform:
        rows = [r for r in rows if platform.lower() in r.platform.lower()]
    if min_fit is not None:
        rows = [r for r in rows if r.fit_pct is not None and r.fit_pct >= min_fit]
    if search:
        q = search.lower()
        rows = [
            r
            for r in rows
            if q in r.company.lower() or q in r.role.lower() or q in r.notes.lower()
        ]

    if sort == "fit":
        rows.sort(key=lambda r: (r.fit_pct if r.fit_pct is not None else -1), reverse=True)
    elif sort == "company":
        rows.sort(key=lambda r: (r.company.lower(), r.role.lower()))
    elif sort == "status":
        order_idx = {s: i for i, s in enumerate(STATUS_ORDER)}
        rows.sort(key=lambda r: (order_idx.get(r.status, 99), r.date))

    if not rows:
        console.print(f"No matching applications in {applications_root(project_root, cfg)}.")
        return

    table = Table(title=f"Tracked Job Applications ({len(rows)})")
    for col in ("Month", "Company", "Role", "Lang", "Doc", "Status", "Fit", "Platform", "ID"):
        table.add_column(col)

    for r in rows:
        style = RICH_STATUS_STYLES.get(r.status, "white")
        status_cell = f"[{style}]{r.status_label}[/{style}]"
        fit_cell = f"{r.fit_pct}%" if r.fit_pct is not None else (r.fit_label or "-")
        table.add_row(
            r.month,
            r.company,
            r.role,
            r.language.upper(),
            r.doc_label,
            status_cell,
            fit_cell,
            r.platform or "-",
            r.app_id,
        )
    console.print(table)


@app.command("sync-index")
def sync_index_cmd(
    import_edits: bool = typer.Option(True, "--import-edits/--no-import-edits", help="Import external Calc edits first"),
    export: bool = typer.Option(True, "--export/--no-export", help="Also sync tracker.xlsx + index.csv to Google Drive"),
) -> None:
    """Import Calc edits safely, rebuild tracker.xlsx & index.csv, and sync tracker to Drive."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    res = sync_tracker(
        project_root,
        config=cfg,
        import_edits=import_edits,
        export_drive=export and cfg.export_enabled,
    )
    for imp in res.imported_edits:
        console.print(f"[cyan]Imported edit:[/cyan] {imp}")
    for w in res.warnings:
        console.print(f"[yellow]WARNING:[/yellow] {w}")
    console.print(
        f"[green]Synced {res.row_count} application(s)[/green] -> {res.xlsx_path.name} & {res.csv_path.name}"
    )
    if res.drive_synced:
        console.print(f"[green]{res.drive_message}[/green]")


@app.command("export-drive")
def export_drive_cmd(
    app_ref: Optional[str] = typer.Argument(None, help="Optional single application to export (defaults to all)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview Drive sync without writing files"),
    include_report: Optional[bool] = typer.Option(None, "--include-report/--no-include-report", help="Include report.md in Drive"),
) -> None:
    """Export built deliverables and trackers to Google Drive."""
    project_root = _default_project_root()
    cfg = load_config(project_root)

    if app_ref:
        try:
            app_dir = resolve_application_dir(project_root, app_ref, config=cfg)
        except (FileNotFoundError, ValueError) as exc:
            console.print(f"[red]ERROR:[/red] {exc}")
            raise typer.Exit(code=1)
        results = [
            export_application_to_drive(
                project_root,
                app_dir,
                config=cfg,
                dry_run=dry_run,
                include_report=include_report,
            )
        ]
    else:
        results = export_all_to_drive(
            project_root,
            config=cfg,
            dry_run=dry_run,
            include_report=include_report,
        )

    copied = sum(len(r.exported_files) for r in results)
    unchanged = sum(r.skipped_unchanged for r in results)
    pruned = sum(len(r.pruned_files) for r in results)
    skipped = [r.skipped_reason for r in results if r.skipped_reason]

    if skipped:
        console.print(f"[yellow]Drive Export Blocked:[/yellow] {skipped[0]}")
        raise typer.Exit(code=2)

    prefix = "[DRY RUN] " if dry_run else ""
    console.print(
        f"[green]{prefix}Drive Export Complete:[/green] {len(results)} folder(s) checked | "
        f"{copied} copied, {unchanged} unchanged, {pruned} pruned."
    )
    if not dry_run:
        sync_res = sync_tracker(project_root, config=cfg, import_edits=False, export_drive=True)
        if sync_res.drive_synced:
            console.print(f"[green]{sync_res.drive_message}[/green]")


@app.command("stats")
def stats_cmd() -> None:
    """Display application funnel analytics, response rates, and follow-up reminders."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    rows = collect_tracker_rows(project_root, config=cfg)
    if not rows:
        console.print("No applications tracked yet.")
        return

    counts: dict[str, int] = {s: 0 for s in STATUS_ORDER}
    fit_vals: list[int] = []
    platforms: dict[str, int] = {}
    followups: list[tuple[str, int]] = []

    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
        if r.fit_pct is not None:
            fit_vals.append(r.fit_pct)
        plat = r.platform or "Unknown"
        platforms[plat] = platforms.get(plat, 0) + 1
        if r.status == "sent":
            anchor = r.applied_date or r.date
            try:
                days = (date.today() - date.fromisoformat(anchor)).days
                if days >= 14:
                    followups.append((f"{r.company} — {r.role}", days))
            except ValueError:
                pass

    funnel = Table(title="Application Funnel")
    funnel.add_column("Status")
    funnel.add_column("Count", justify="right")
    funnel.add_column("Share", justify="right")

    total = len(rows)
    for st in STATUS_ORDER:
        c = counts.get(st, 0)
        if c == 0:
            continue
        style = RICH_STATUS_STYLES.get(st, "white")
        funnel.add_row(f"[{style}]{STATUS_LABELS[st]}[/{style}]", str(c), f"{(c / total) * 100:.1f}%")
    console.print(funnel)

    submitted = sum(counts.get(s, 0) for s in SUBMITTED_STATUSES)
    responded = sum(counts.get(s, 0) for s in ("viewed", "in_process", "interview", "offer", "accepted"))
    avg_fit = f"{sum(fit_vals) / len(fit_vals):.1f}%" if fit_vals else "-"
    resp_rate = f"{(responded / submitted) * 100:.1f}%" if submitted else "0.0%"
    top_plats = ", ".join(f"{k}: {v}" for k, v in sorted(platforms.items(), key=lambda x: -x[1])[:5])

    console.print(
        f"\n[bold]Total:[/bold] {total} | [bold]Submitted:[/bold] {submitted} | "
        f"[bold]Response Rate:[/bold] {resp_rate} | [bold]Avg Fit:[/bold] {avg_fit}"
    )
    console.print(f"[bold]Top Platforms:[/bold] {top_plats}")

    if followups:
        console.print("\n[yellow]Follow-up Recommended (CV Sent >= 14 days ago):[/yellow]")
        for label, days in followups:
            console.print(f"  - {label} ({days}d)")


@app.command("ui")
def ui_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address"),
    port: int = typer.Option(8765, "--port", "-p", help="HTTP port"),
    no_open: bool = typer.Option(False, "--no-open", help="Do not auto-open browser"),
) -> None:
    """Launch the interactive local web dashboard for viewing and updating applications."""
    project_root = _default_project_root()
    server = create_dashboard_server(project_root, host=host, port=port)
    url = f"http://{host}:{server.server_address[1]}/"
    console.print(f"[green]cv-tailor dashboard running at:[/green] {url}")
    console.print("Press Ctrl+C to stop.")
    if not no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\nStopping dashboard server.")
    finally:
        server.server_close()


@app.command("open")
def open_cmd(
    app_ref: str = typer.Argument(..., help="Application path, ID, or unique substring"),
    target: str = typer.Option("pdf", "--target", "-t", help="pdf|cl|report|jd|folder|drive|url"),
) -> None:
    """Open an application PDF, report, folder, Drive copy, or job URL."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    try:
        app_dir = resolve_application_dir(project_root, app_ref, config=cfg)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    root = applications_root(project_root, cfg)
    rel_id = app_id_for(root, app_dir)
    st = load_status(app_dir / "status.yaml")

    if target == "url":
        if not st.job_url:
            console.print("[red]ERROR:[/red] No job_url recorded for this application.")
            raise typer.Exit(code=1)
        webbrowser.open(st.job_url)
        return

    chosen: Path | None = None
    if target == "folder":
        chosen = app_dir
    elif target == "drive":
        if not cfg.export_dir.strip():
            console.print("[red]ERROR:[/red] Export directory is not configured.")
            raise typer.Exit(code=1)
        chosen = cfg.resolve_export_dir() / rel_id
    elif target == "report":
        chosen = app_dir / "report.md"
    elif target == "jd":
        chosen = app_dir / "job_description.md"
    elif target in ("pdf", "cl"):
        dist = app_dir / "dist"
        if dist.exists():
            for f in sorted(dist.iterdir()):
                if f.suffix.lower() != ".pdf":
                    continue
                if target == "cl" and "_CoverLetter_" in f.name:
                    chosen = f
                    break
                if target == "pdf" and ("_Resume_" in f.name or "_CV_" in f.name):
                    chosen = f
                    break

    if chosen is None or not chosen.exists():
        console.print(f"[red]ERROR:[/red] Target '{target}' not found for {rel_id}.")
        raise typer.Exit(code=1)

    subprocess.Popen(["xdg-open", str(chosen)])
    console.print(f"[green]Opened:[/green] {chosen}")


@app.command("migrate")
def migrate_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview migration without moving or modifying files"),
    no_drive: bool = typer.Option(False, "--no-drive", help="Skip exporting migrated deliverables to Google Drive"),
    master: Optional[Path] = typer.Option(None, "--master", help="Path to master_cv.yaml"),
) -> None:
    """Migrate legacy YYYY-MM-DD_* folders to YYYY-MM/company_role and clean filenames."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    master_cv = load_master_cv(_resolve_master(master))

    report = migrate_applications(
        project_root,
        candidate_ascii_name=master_cv.personal.ascii_name,
        config=cfg,
        dry_run=dry_run,
        sync_drive=not no_drive,
    )

    title = "Migration Preview (Dry Run)" if dry_run else "Migration Complete"
    table = Table(title=f"{title} — {len(report.items)} Application(s)")
    table.add_column("Old Folder")
    table.add_column("New Folder")
    table.add_column("Status")
    table.add_column("Doc")
    table.add_column("Renamed Files", justify="right")

    for item in report.items:
        st_text = (
            f"{item.old_status} -> {item.new_status}"
            if item.old_status != item.new_status
            else item.new_status
        )
        table.add_row(
            item.old_rel,
            item.new_rel,
            st_text,
            item.doc_label,
            str(len(item.file_renames)),
        )
    console.print(table)

    if not dry_run and report.drive_message:
        console.print(f"[green]{report.drive_message}[/green] ({report.exported_count} file(s) copied)")


@app.command("email-setup")
def email_setup_cmd(
    email_addr: Optional[str] = typer.Option(None, "--email", help="Gmail address to monitor (read-only)"),
    mailbox: Optional[str] = typer.Option(None, "--mailbox", help="IMAP mailbox (e.g. INBOX or [Gmail]/All Mail)"),
    imap_host: Optional[str] = typer.Option(None, "--imap-host", help="IMAP server hostname"),
    imap_port: Optional[int] = typer.Option(None, "--imap-port", help="IMAP SSL port"),
    skip_test: bool = typer.Option(False, "--skip-test", help="Save credentials without testing login"),
) -> None:
    """Configure read-only Gmail IMAP credentials outside the repo (~/.config/cv-tailor/email.env)."""
    project_root = _default_project_root()
    cfg = load_config(project_root)

    default_email = ""
    try:
        default_email = load_master_cv(_resolve_master(None)).personal.email
    except Exception:
        pass

    console.print("[bold]cv-tailor Read-Only Gmail Setup[/bold]")
    console.print(
        "This integration is strictly [green]read-only[/green] (IMAP4_SSL + readonly=True + BODY.PEEK). "
        "It cannot send, reply, delete, or change unread status.\n"
        "Generate a 16-character Google App Password at: "
        "[cyan]https://myaccount.google.com/apppasswords[/cyan] (requires 2-Step Verification).\n"
    )

    chosen_email = email_addr or typer.prompt("Gmail address", default=default_email or None)
    chosen_mailbox = mailbox or typer.prompt("IMAP mailbox", default=cfg.email.mailbox)
    chosen_host = imap_host or cfg.email.imap_host
    chosen_port = imap_port or cfg.email.imap_port
    app_password = typer.prompt("Google App Password (16 chars, spaces allowed)", hide_input=True)

    if not app_password.strip():
        console.print("[red]ERROR:[/red] App Password cannot be empty.")
        raise typer.Exit(code=1)

    creds_path = write_email_credentials(
        cfg.email.resolve_credentials_path(),
        email=chosen_email,
        password=app_password,
        imap_host=chosen_host,
        imap_port=chosen_port,
        mailbox=chosen_mailbox,
    )
    console.print(f"[green]Saved read-only credentials (chmod 600):[/green] {creds_path}")

    if skip_test:
        return

    creds = load_email_credentials(cfg)
    if creds is None:
        console.print("[red]ERROR:[/red] Saved credentials could not be loaded back.")
        raise typer.Exit(code=1)

    try:
        info = test_imap_connection(creds)
    except Exception as exc:
        console.print(f"[red]IMAP connection test failed:[/red] {exc}")
        console.print("Check that IMAP is enabled in Gmail settings and the App Password is valid.")
        raise typer.Exit(code=1)

    console.print(
        f"[green]Connected (read-only):[/green] {info.email} @ {info.imap_host} "
        f"[{info.mailbox}] — {info.message_count} message(s)."
    )
    console.print("Next step: run [cyan].venv/bin/cv-tailor email-sync --days 14 --dry-run[/cyan] to preview matches.")


@app.command("email-test")
def email_test_cmd() -> None:
    """Verify read-only IMAP credentials and connection without modifying any files."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    creds = load_email_credentials(cfg)
    if creds is None:
        console.print("[yellow]Email sync not configured.[/yellow] Run '.venv/bin/cv-tailor email-setup'.")
        raise typer.Exit(code=1)

    if creds.permission_warning:
        console.print(f"[yellow]WARNING:[/yellow] {creds.permission_warning}")

    try:
        info = test_imap_connection(creds)
    except Exception as exc:
        console.print(f"[red]IMAP test failed:[/red] {exc}")
        raise typer.Exit(code=1)

    console.print(
        f"[green]OK (read-only IMAP)[/green] {info.email} via {info.imap_host} "
        f"({info.mailbox}, {info.message_count} messages, source={creds.source})"
    )


@app.command("email-sync")
def email_sync_cmd(
    days: Optional[int] = typer.Option(None, "--days", help="Override lookback window in days (forces re-scan of window)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview matches without modifying status.yaml or queue"),
    no_auto_apply: bool = typer.Option(False, "--no-auto-apply", help="Queue all updates for review instead of auto-applying Received/Viewed"),
    no_export: bool = typer.Option(False, "--no-export", help="Skip syncing tracker updates to Google Drive"),
    as_json: bool = typer.Option(False, "--json", help="Emit structured JSON output"),
) -> None:
    """Read recent job emails (read-only), auto-apply safe confirmations, and queue the rest."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    try:
        report = sync_email(
            project_root,
            config=cfg,
            days=days,
            dry_run=dry_run,
            auto_apply=not no_auto_apply,
            sync_drive=not no_export,
        )
    except Exception as exc:
        if as_json:
            typer.echo(json.dumps({"error": str(exc)}, indent=2))
        else:
            console.print(f"[red]Email sync failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if as_json:
        typer.echo(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return

    for w in report.warnings:
        console.print(f"[yellow]WARNING:[/yellow] {w}")

    prefix = "[DRY RUN] " if dry_run else ""
    console.print(
        f"[green]{prefix}Email Sync Complete:[/green] scanned {report.scanned_headers} header(s), "
        f"{report.candidate_messages} candidate(s) | "
        f"[bold]{len(report.auto_applied)}[/bold] auto-applied, "
        f"[bold]{len(report.queued)}[/bold] queued for review, "
        f"{report.skipped_duplicates} duplicate(s), {report.skipped_noise} noise."
    )

    if report.auto_applied:
        table = Table(title=f"{prefix}Auto-Applied Confirmations ({len(report.auto_applied)})")
        table.add_column("App ID")
        table.add_column("Company")
        table.add_column("Transition")
        table.add_column("Subject")
        for item in report.auto_applied:
            table.add_row(item.app_id, item.company, f"{item.old_status} -> {item.new_status}", item.subject[:56])
        console.print(table)

    if report.queued:
        q_table = Table(title=f"{prefix}Queued for 1-Click Review ({len(report.queued)})")
        q_table.add_column("ID")
        q_table.add_column("Kind")
        q_table.add_column("Company / Role")
        q_table.add_column("Suggested Status")
        q_table.add_column("Conf", justify="right")
        q_table.add_column("Subject")
        for q in report.queued:
            label = STATUS_LABELS.get(q.suggested_status, q.suggested_status)
            kind_lbl = "Untracked App" if q.kind == "untracked_application" else "Status Update"
            q_table.add_row(
                q.id,
                kind_lbl,
                f"{q.suggested_company} — {q.suggested_role}"[:42],
                label,
                f"{int(q.confidence * 100)}%",
                q.subject[:48],
            )
        console.print(q_table)
        console.print(
            "Review in browser via [cyan].venv/bin/cv-tailor ui[/cyan] or CLI via "
            "[cyan].venv/bin/cv-tailor email-review[/cyan]."
        )


@app.command("email-review")
def email_review_cmd(
    approve: Optional[str] = typer.Option(None, "--approve", help="Approve pending suggestion ID"),
    dismiss: Optional[str] = typer.Option(None, "--dismiss", help="Dismiss pending suggestion ID"),
    app_id: Optional[str] = typer.Option(None, "--app", help="Override target application ID when approving"),
    status: Optional[str] = typer.Option(None, "--status", help="Override status when approving"),
    company: Optional[str] = typer.Option(None, "--company", help="Override company for untracked app"),
    role: Optional[str] = typer.Option(None, "--role", help="Override role for untracked app"),
    no_export: bool = typer.Option(False, "--no-export", help="Skip syncing tracker to Drive"),
    as_json: bool = typer.Option(False, "--json", help="Emit pending queue as JSON"),
) -> None:
    """List, approve, or dismiss pending email updates from the CLI."""
    project_root = _default_project_root()
    cfg = load_config(project_root)

    if approve and dismiss:
        console.print("[red]ERROR:[/red] Use either --approve or --dismiss, not both.")
        raise typer.Exit(code=1)

    if approve:
        try:
            item, resolved_id, drive_synced = approve_suggestion(
                project_root,
                approve,
                config=cfg,
                app_id=app_id,
                status=status,
                company=company,
                role=role,
                sync_drive=not no_export,
            )
        except (FileNotFoundError, ValueError) as exc:
            console.print(f"[red]ERROR:[/red] {exc}")
            raise typer.Exit(code=1)
        action = "Created untracked application" if item.kind == "untracked_application" else "Updated application"
        console.print(
            f"[green]{action}:[/green] {resolved_id} "
            f"(Drive synced: {'yes' if drive_synced else 'no'})"
        )
        return

    if dismiss:
        try:
            dismiss_suggestion(project_root, dismiss, config=cfg)
        except FileNotFoundError as exc:
            console.print(f"[red]ERROR:[/red] {exc}")
            raise typer.Exit(code=1)
        console.print(f"[yellow]Dismissed suggestion:[/yellow] {dismiss}")
        return

    root = applications_root(project_root, cfg)
    pending = [item for item in load_email_queue(root) if item.state == "pending"]
    if as_json:
        typer.echo(json.dumps([p.model_dump() for p in pending], ensure_ascii=False, indent=2))
        return

    if not pending:
        console.print("[green]No pending email updates to review.[/green]")
        return

    table = Table(title=f"Pending Email Updates ({len(pending)})")
    table.add_column("ID")
    table.add_column("Date")
    table.add_column("Kind")
    table.add_column("Target / Suggested")
    table.add_column("Status")
    table.add_column("Subject")
    for p in pending:
        kind_lbl = "Untracked" if p.kind == "untracked_application" else ("Ambiguous" if p.ambiguous else "Update")
        target_str = p.matched_app_id or f"{p.suggested_company} — {p.suggested_role}"
        table.add_row(
            p.id,
            p.received_date,
            kind_lbl,
            target_str[:42],
            STATUS_LABELS.get(p.suggested_status, p.suggested_status),
            p.subject[:50],
        )
    console.print(table)
    console.print("Approve with: [cyan].venv/bin/cv-tailor email-review --approve <ID>[/cyan]")
    console.print("Dismiss with: [cyan].venv/bin/cv-tailor email-review --dismiss <ID>[/cyan]")


@app.command("email-timer")
def email_timer_cmd(
    action: str = typer.Argument(..., help="install | uninstall | status"),
    interval: str = typer.Option("30min", "--interval", help="systemd timer interval (e.g. 15min, 30min, 1h)"),
) -> None:
    """Install, remove, or inspect the optional user-level systemd background email-sync timer."""
    project_root = _default_project_root()
    systemd_dir = Path.home() / ".config" / "systemd" / "user"
    service_name = "cv-tailor-email-sync.service"
    timer_name = "cv-tailor-email-sync.timer"
    service_path = systemd_dir / service_name
    timer_path = systemd_dir / timer_name

    act = action.strip().lower()
    if act == "install":
        systemd_dir.mkdir(parents=True, exist_ok=True)
        cv_bin = project_root / ".venv" / "bin" / "cv-tailor"
        exec_cmd = f"{cv_bin} email-sync" if cv_bin.exists() else f"{sys.executable} -m cv_tailor.cli email-sync"
        service_content = (
            "[Unit]\n"
            "Description=cv-tailor read-only Gmail job application sync\n"
            "After=network-online.target\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"WorkingDirectory={project_root}\n"
            f"ExecStart={exec_cmd}\n"
        )
        timer_content = (
            "[Unit]\n"
            "Description=Periodic cv-tailor read-only Gmail sync\n\n"
            "[Timer]\n"
            "OnBootSec=2min\n"
            f"OnUnitActiveSec={interval}\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )
        service_path.write_text(service_content, encoding="utf-8")
        timer_path.write_text(timer_content, encoding="utf-8")
        console.print(f"[green]Wrote systemd units:[/green] {service_path} & {timer_path}")

        res1 = subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True)
        res2 = subprocess.run(["systemctl", "--user", "enable", "--now", timer_name], capture_output=True, text=True)
        if res1.returncode == 0 and res2.returncode == 0:
            console.print(f"[green]Enabled background timer ({interval}):[/green] {timer_name}")
        else:
            err = (res2.stderr or res1.stderr).strip()
            console.print(f"[yellow]Units written, but systemctl returned:[/yellow] {err}")
            console.print("Run manually in your desktop session: systemctl --user daemon-reload && systemctl --user enable --now cv-tailor-email-sync.timer")
        return

    if act == "uninstall":
        subprocess.run(["systemctl", "--user", "disable", "--now", timer_name], capture_output=True, text=True)
        for p in (timer_path, service_path):
            if p.exists():
                p.unlink()
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True)
        console.print("[green]Uninstalled cv-tailor email-sync systemd timer.[/green]")
        return

    if act == "status":
        console.print(f"Service file: {'present' if service_path.exists() else 'not installed'} ({service_path})")
        console.print(f"Timer file:   {'present' if timer_path.exists() else 'not installed'} ({timer_path})")
        res = subprocess.run(
            ["systemctl", "--user", "status", timer_name, "--no-pager"],
            capture_output=True,
            text=True,
        )
        output = (res.stdout or res.stderr).strip()
        if output:
            console.print(output)
        return

    console.print("[red]ERROR:[/red] Unknown action. Use: install, uninstall, or status.")
    raise typer.Exit(code=1)


_DASHBOARD_SVG_ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">
  <rect width="64" height="64" rx="14" fill="#0b0d12"/>
  <rect x="4" y="4" width="56" height="56" rx="11" stroke="#252c3d" stroke-width="2"/>
  <path d="M10 12 H54" stroke="#e8002d" stroke-width="4" stroke-linecap="round"/>
  <path d="M10 17 H36" stroke="#ff8000" stroke-width="2.5" stroke-linecap="round"/>
  <path d="M39 17 H54" stroke="#27f4d2" stroke-width="2.5" stroke-linecap="round"/>
  <rect x="14" y="36" width="8" height="16" rx="2" fill="#e8002d"/>
  <rect x="28" y="28" width="8" height="24" rx="2" fill="#ff8000"/>
  <rect x="42" y="22" width="8" height="30" rx="2" fill="#27f4d2"/>
  <path d="M16 30 L32 23 L48 19" stroke="#ffd700" stroke-width="2.2" stroke-linecap="round"/>
</svg>
"""


@app.command("install-launcher")
def install_launcher_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address for dashboard server"),
    port: int = typer.Option(8765, "--port", "-p", help="HTTP port for dashboard server"),
) -> None:
    """Install the desktop launcher ('PitWall') and global 'pitwall' / 'cv-dashboard' commands."""
    project_root = _default_project_root()
    cv_bin = project_root / ".venv" / "bin" / "cv-tailor"
    run_cmd = str(cv_bin) if cv_bin.exists() else f"{sys.executable} -m cv_tailor.cli"

    local_bin = Path.home() / ".local" / "bin"
    apps_dir = Path.home() / ".local" / "share" / "applications"
    icons_dir = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
    state_dir = Path.home() / ".local" / "state" / "cv-tailor"

    for d in (local_bin, apps_dir, icons_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)

    launcher_script = local_bin / "pitwall"
    legacy_alias = local_bin / "cv-dashboard"
    health_url = f"http://{host}:{port}/api/health"
    version_url = f"http://{host}:{port}/api/version"
    open_url = f"http://{host}:{port}/?autosync=1"
    log_file = state_dir / "dashboard.log"
    pid_file = state_dir / "dashboard.pid"

    if not re.fullmatch(r"[A-Za-z0-9._:-]+", host):
        console.print(f"[red]ERROR:[/red] Invalid host '{host}'.")
        raise typer.Exit(code=1)
    if not (1 <= port <= 65535):
        console.print(f"[red]ERROR:[/red] Invalid port {port}; expected 1..65535.")
        raise typer.Exit(code=1)

    q_health = shlex.quote(health_url)
    q_version = shlex.quote(version_url)
    q_open = shlex.quote(open_url)
    q_log = shlex.quote(str(log_file))
    q_pid = shlex.quote(str(pid_file))
    q_root = shlex.quote(str(project_root))
    q_py = shlex.quote(sys.executable)
    q_host = shlex.quote(host)
    q_port = shlex.quote(str(port))
    q_run = shlex.quote(str(cv_bin)) if cv_bin.exists() else f"{q_py} -m cv_tailor.cli"

    script_body = f"""#!/usr/bin/env bash
set -euo pipefail

HEALTH_URL={q_health}
VERSION_URL={q_version}
OPEN_URL={q_open}
LOG_FILE={q_log}
PID_FILE={q_pid}

is_up() {{
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 1 "$HEALTH_URL" >/dev/null 2>&1
  else
    {q_py} -c "import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=1)" "$HEALTH_URL" >/dev/null 2>&1
  fi
}}

is_stale() {{
  {q_py} -c "import json, sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=1) as r:
        data = json.loads(r.read().decode('utf-8'))
    raise SystemExit(0 if data.get('stale', False) else 1)
except Exception:
    raise SystemExit(0)
" "$VERSION_URL" >/dev/null 2>&1
}}

if is_up && is_stale; then
  if [ -f "$PID_FILE" ]; then
    OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
      kill "$OLD_PID" >/dev/null 2>&1 || true
    fi
  fi
  for _ in $(seq 1 15); do
    if ! is_up; then
      break
    fi
    sleep 0.2
  done
fi

if ! is_up; then
  cd {q_root}
  nohup {q_run} ui --no-open --host {q_host} --port {q_port} > "$LOG_FILE" 2>&1 < /dev/null &
  echo $! > "$PID_FILE"
  for _ in $(seq 1 25); do
    if is_up; then
      break
    fi
    sleep 0.2
  done
fi

if command -v omarchy-launch-webapp >/dev/null 2>&1; then
  exec omarchy-launch-webapp "$OPEN_URL"
elif command -v xdg-open >/dev/null 2>&1; then
  exec xdg-open "$OPEN_URL"
else
  echo "PitWall running at $OPEN_URL"
fi
"""
    launcher_script.write_text(script_body, encoding="utf-8")
    os.chmod(launcher_script, 0o755)

    # Keep cv-dashboard as a backwards-compatible alias to pitwall
    if legacy_alias.is_symlink() or legacy_alias.exists():
        legacy_alias.unlink()
    legacy_alias.symlink_to(launcher_script)

    if cv_bin.exists():
        cli_symlink = local_bin / "cv-tailor"
        if cli_symlink.is_symlink() or cli_symlink.exists():
            cli_symlink.unlink()
        cli_symlink.symlink_to(cv_bin)

    icon_path = icons_dir / "pitwall.svg"
    icon_path.write_text(_DASHBOARD_SVG_ICON, encoding="utf-8")

    desktop_path = apps_dir / "pitwall.desktop"
    wm_class = f"chrome-{host}__{port}-Default" if port != 80 else f"chrome-{host}__-Default"
    desktop_content = (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        "Name=PitWall\n"
        "Comment=Formula 1 Career Telemetry & Job Application Command Center\n"
        f"Exec={launcher_script}\n"
        f"Icon={icon_path}\n"
        "Categories=Office;Utility;\n"
        "Terminal=false\n"
        "StartupNotify=true\n"
        f"StartupWMClass={wm_class}\n"
    )
    desktop_path.write_text(desktop_content, encoding="utf-8")

    # Clean up legacy cv-tailor-dashboard desktop/icon files to avoid duplicate launcher entries
    for legacy_file in (
        apps_dir / "cv-tailor-dashboard.desktop",
        icons_dir / "cv-tailor-dashboard.svg",
    ):
        if legacy_file.is_symlink() or legacy_file.exists():
            legacy_file.unlink()

    subprocess.run(["update-desktop-database", str(apps_dir)], capture_output=True, text=True)

    console.print(f"[green]Installed command:[/green] {launcher_script} (alias: cv-dashboard)")
    if cv_bin.exists():
        console.print(f"[green]Linked CLI:[/green]        {local_bin / 'cv-tailor'} -> {cv_bin}")
    console.print(f"[green]Installed desktop:[/green] {desktop_path}")
    console.print("Launch anytime from your desktop app launcher ('PitWall') or run [cyan]pitwall[/cyan].")


@app.command("uninstall-launcher")
def uninstall_launcher_cmd() -> None:
    """Remove the PitWall desktop launcher entry and helper scripts."""
    targets = [
        Path.home() / ".local" / "bin" / "pitwall",
        Path.home() / ".local" / "bin" / "cv-dashboard",
        Path.home() / ".local" / "bin" / "cv-tailor",
        Path.home() / ".local" / "share" / "applications" / "pitwall.desktop",
        Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "pitwall.svg",
        Path.home() / ".local" / "share" / "applications" / "cv-tailor-dashboard.desktop",
        Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "cv-tailor-dashboard.svg",
    ]
    removed = 0
    for p in targets:
        if p.is_symlink() or p.exists():
            p.unlink()
            removed += 1
    subprocess.run(
        ["update-desktop-database", str(Path.home() / ".local" / "share" / "applications")],
        capture_output=True,
        text=True,
    )
    console.print(f"[green]Removed {removed} launcher file(s).[/green]")


@app.command("scan-save")
def scan_save_cmd(
    json_file: Optional[Path] = typer.Option(None, "--json-file", help="Path to scan results JSON file"),
    stdin: bool = typer.Option(False, "--stdin", help="Read scan results JSON from stdin"),
    replace: bool = typer.Option(True, "--replace/--append", help="Replace previous pending scan results"),
    summary: str = typer.Option("", "--summary", help="Optional scan summary note"),
    title: str = typer.Option("", "--title", help="Optional conversation title for this scan session"),
    status: str = typer.Option("ready", "--status", help="Active scan status (ready|scanning|applying|completed)"),
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Publish agent job scan results (Strong Matches & Notable Near-Misses) to PitWall."""
    project_root = _default_project_root()
    raw_text = ""
    if stdin:
        raw_text = sys.stdin.read()
    elif json_file is not None:
        if not json_file.exists():
            console.print(f"[red]ERROR:[/red] File not found: {json_file}")
            raise typer.Exit(code=1)
        raw_text = json_file.read_text(encoding="utf-8")
    else:
        console.print("[red]ERROR:[/red] Provide --json-file <path> or --stdin.")
        raise typer.Exit(code=1)

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        console.print(f"[red]ERROR:[/red] Invalid JSON: {exc}")
        raise typer.Exit(code=1)

    if isinstance(parsed, list):
        jobs_data = parsed
        eff_summary = summary
    elif isinstance(parsed, dict):
        jobs_data = parsed.get("jobs") or []
        eff_summary = summary or str(parsed.get("summary_note") or "")
    else:
        console.print("[red]ERROR:[/red] Scan JSON must be an object with 'jobs' or a JSON array.")
        raise typer.Exit(code=1)

    try:
        state = upsert_scan_results(
            project_root,
            jobs_data,
            replace=replace,
            summary_note=eff_summary,
            status=status,  # type: ignore[arg-type]
        )
    except ValueError as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    sync_runtime_scan_session(project_root, title=title, rename=True)
    payload = get_scan_dashboard_payload(project_root)
    if as_json:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    counts = payload["counts"]
    console.print(
        f"[green]Saved to PitWall:[/green] {counts['matches_pending']} strong match(es), "
        f"{counts['near_misses_pending']} near-miss(es) (total={len(state.jobs)})."
    )


@app.command("scan-mark")
def scan_mark_cmd(
    job_id: str = typer.Option(..., "--job-id", help="Scan job ID (e.g. job-1a2b3c4d5e)"),
    state: Optional[str] = typer.Option(None, "--state", help="pending|selected|applying|needs_action|applied|skipped"),
    app_id: Optional[str] = typer.Option(None, "--app-id", help="Linked application ID (YYYY-MM/company_role)"),
    doubts: Optional[str] = typer.Option(None, "--doubts", help="Updated doubts/gaps note"),
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Update the state or linked app_id of a PitWall scanned job."""
    project_root = _default_project_root()
    try:
        job, _ = update_scan_job_state(
            project_root,
            job_id,
            state=state,  # type: ignore[arg-type]
            app_id=app_id,
            doubts=doubts,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    if as_json:
        typer.echo(json.dumps(job.model_dump(mode="json"), indent=2, ensure_ascii=False))
        return
    console.print(f"[green]Updated {job.id}:[/green] {job.company} — {job.role} -> [bold]{job.state}[/bold]")


@app.command("scan-blocker")
def scan_blocker_cmd(
    kind: str = typer.Option("login", "--kind", help="login|questionnaire|captcha|manual_input"),
    title: str = typer.Option(..., "--title", help="Short Pit-Stop blocker title"),
    message: str = typer.Option("", "--message", help="Instructions or screening questions for the user"),
    url: str = typer.Option("", "--url", help="Portal URL for the Open Site button"),
    company: str = typer.Option("", "--company", help="Company name"),
    role: str = typer.Option("", "--role", help="Role title"),
    platform: str = typer.Option("", "--platform", help="Platform name"),
    job_id: str = typer.Option("", "--job-id", help="Optional ScanJob ID"),
    wait: bool = typer.Option(False, "--wait", help="Wait until the user clicks Continue in PitWall"),
    timeout: int = typer.Option(600, "--timeout", help="Wait timeout in seconds when --wait is set"),
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Report a login/questionnaire/CAPTCHA pit-stop to PitWall and optionally wait for Continue."""
    project_root = _default_project_root()
    if kind not in ("login", "questionnaire", "captcha", "manual_input"):
        console.print("[red]ERROR:[/red] --kind must be login, questionnaire, captcha, or manual_input.")
        raise typer.Exit(code=1)
    try:
        blk, _ = add_scan_blocker(
            project_root,
            kind=kind,  # type: ignore[arg-type]
            title=title,
            message=message,
            url=url,
            company=company,
            role=role,
            platform=platform,
            job_id=job_id,
            waiter_pid=os.getpid() if wait else None,
        )
    except ValueError as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    sync_runtime_scan_session(project_root, rename=True)
    if not wait:
        if as_json:
            typer.echo(json.dumps(blk.model_dump(mode="json"), indent=2, ensure_ascii=False))
        else:
            console.print(f"[yellow]Pit-Stop created ({blk.id}):[/yellow] {blk.title}")
        return

    if not as_json:
        console.print(f"[yellow]Pit-Stop waiting ({blk.id}):[/yellow] {blk.title} — click Continue in PitWall...")
    resumed = wait_for_blocker_resume(project_root, blk.id, timeout_seconds=timeout)
    if resumed is None:
        console.print(f"[red]Timed out waiting for PitWall Continue on {blk.id}.[/red]")
        raise typer.Exit(code=1)

    if as_json:
        typer.echo(json.dumps(resumed.model_dump(mode="json"), indent=2, ensure_ascii=False))
    else:
        console.print(f"[green]PitWall Continue received for {resumed.id}![/green]")
        if resumed.user_note:
            console.print(f"User note: {resumed.user_note}")


@app.command("scan-wait")
def scan_wait_cmd(
    blocker_id: str = typer.Argument(..., help="Blocker ID (e.g. blk-1a2b3c4d5e)"),
    timeout: int = typer.Option(600, "--timeout", help="Wait timeout in seconds"),
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Wait for an existing PitWall blocker to be resumed via Continue."""
    project_root = _default_project_root()
    try:
        resumed = wait_for_blocker_resume(project_root, blocker_id, timeout_seconds=timeout)
    except FileNotFoundError as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    if resumed is None:
        console.print(f"[red]Timed out waiting for PitWall Continue on {blocker_id}.[/red]")
        raise typer.Exit(code=1)

    if as_json:
        typer.echo(json.dumps(resumed.model_dump(mode="json"), indent=2, ensure_ascii=False))
    else:
        console.print(f"[green]Resumed {resumed.id}[/green]" + (f" — note: {resumed.user_note}" if resumed.user_note else ""))


@app.command("scan-blocker-resolve")
def scan_blocker_resolve_cmd(
    blocker_id: str = typer.Argument(..., help="Blocker ID"),
    applied: bool = typer.Option(False, "--applied", help="Also mark the linked ScanJob as applied"),
    app_id: str = typer.Option("", "--app-id", help="Optional linked application ID"),
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Mark a PitWall Pit-Stop blocker resolved."""
    project_root = _default_project_root()
    try:
        blk, _ = resolve_scan_blocker(project_root, blocker_id, mark_applied=applied, app_id=app_id)
    except FileNotFoundError as exc:
        console.print(f"[red]ERROR:[/red] {exc}")
        raise typer.Exit(code=1)

    if as_json:
        typer.echo(json.dumps(blk.model_dump(mode="json"), indent=2, ensure_ascii=False))
    else:
        console.print(f"[green]Resolved blocker {blk.id}[/green]" + (" (job marked applied)" if applied else ""))


@app.command("scan-show")
def scan_show_cmd(
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Show current PitWall scan results, near-misses, custom titles, and active blockers."""
    project_root = _default_project_root()
    payload = get_scan_dashboard_payload(project_root)
    if as_json:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    state = load_scan_state(project_root)
    counts = payload["counts"]
    console.print(
        f"[bold]PitWall Race Control:[/bold] status=[cyan]{state.active_scan.status}[/cyan] | "
        f"matches={counts['matches_pending']} | near_misses={counts['near_misses_pending']} | "
        f"blockers={counts['waiting_blockers']}"
    )
    if state.custom_titles:
        console.print(f"[bold]Custom Titles:[/bold] {', '.join(state.custom_titles)}")

    if state.jobs:
        tbl = Table(title="Scanned Jobs")
        tbl.add_column("ID")
        tbl.add_column("Bucket")
        tbl.add_column("Fit", justify="right")
        tbl.add_column("Company & Role")
        tbl.add_column("Platform")
        tbl.add_column("State")
        for j in state.jobs:
            tbl.add_row(
                j.id,
                j.bucket,
                f"{j.fit_pct}%" if j.fit_pct is not None else "-",
                f"{j.company} — {j.role}",
                j.platform or "-",
                j.state,
            )
        console.print(tbl)

    active_blks = [b for b in state.blockers if b.status != "resolved"]
    if active_blks:
        btbl = Table(title="Pit-Stop Blockers")
        btbl.add_column("ID")
        btbl.add_column("Kind")
        btbl.add_column("Status")
        btbl.add_column("Title")
        btbl.add_column("URL")
        for b in active_blks:
            btbl.add_row(b.id, b.kind, b.status, b.title, b.url or "-")
        console.print(btbl)


@app.command("init")
def init_cmd(
    force: bool = typer.Option(False, "--force", help="Overwrite existing master_cv.yaml or cv-tailor.toml"),
    agent: Optional[str] = typer.Option(
        None,
        "--agent",
        help="Optional initial agent preset (auto|antigravity|claude|codex|gemini|opencode|clipboard)",
    ),
) -> None:
    """Initialize a fresh workspace from *.example.* templates."""
    project_root = Path.cwd()
    pairs = [
        (project_root / "data" / "master_cv.example.yaml", project_root / "data" / "master_cv.yaml"),
        (project_root / "cv-tailor.example.toml", project_root / "cv-tailor.toml"),
    ]
    created: list[Path] = []
    for src, dst in pairs:
        if not src.exists():
            console.print(f"[yellow]SKIP:[/yellow] Template not found: {src}")
            continue
        if dst.exists() and not force:
            console.print(f"[yellow]KEEP:[/yellow] {dst} already exists (use --force to overwrite)")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        created.append(dst)
        console.print(f"[green]Created:[/green] {dst}")

    if agent is not None:
        cfg_path = project_root / "cv-tailor.toml"
        cfg = load_config(project_root)
        try:
            new_agent = AgentConfig.model_validate({**cfg.agent.model_dump(), "preset": agent.strip().lower()})
        except Exception as exc:
            console.print(f"[red]ERROR:[/red] Invalid --agent preset '{agent}': {exc}")
            raise typer.Exit(code=1)
        save_agent_config(cfg_path, new_agent)
        console.print(f"[green]Configured agent preset:[/green] {new_agent.preset}")

    console.print("\nNext steps:")
    console.print("  1. Edit [cyan]data/master_cv.yaml[/cyan] with your own verified experience and skills.")
    console.print("  2. Run  [cyan]uv run cv-tailor validate-master[/cyan]")
    console.print("  3. Run  [cyan]uv run cv-tailor agent-setup[/cyan] to choose your preferred AI agent CLI.")
    console.print("  4. Run  [cyan]uv run cv-tailor ui[/cyan] to open PitWall.")


@app.command("agent-status")
def agent_status_cmd(
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Show the configured and auto-detected AI agent CLIs."""
    project_root = _default_project_root()
    cfg = load_config(project_root)
    resolved = resolve_agent(cfg.agent)
    if as_json:
        typer.echo(json.dumps(resolved, indent=2))
        return

    console.print(
        f"[bold]Active Agent:[/bold] {resolved['name']} "
        f"(preset=[cyan]{resolved['preset']}[/cyan], configured=[cyan]{resolved['configured_preset']}[/cyan])"
    )
    console.print(
        f"  Mode: {resolved['mode']} | Resume: {resolved['supports_resume']} | "
        f"Browser: {resolved['browser_tool']} | Terminal: {resolved['terminal']}"
    )
    if resolved["binary"]:
        console.print(f"  Binary: {resolved['binary']}")

    tbl = Table(title="Detected Built-In Agent CLIs")
    tbl.add_column("Preset")
    tbl.add_column("Name")
    tbl.add_column("CLI")
    tbl.add_column("Installed")
    tbl.add_column("Path")
    for item in resolved["detected_agents"]:
        tbl.add_row(
            item["preset"],
            item["name"],
            item["binary"],
            "[green]yes[/green]" if item["installed"] else "no",
            item["path"] or "-",
        )
    console.print(tbl)


@app.command("agent-setup")
def agent_setup_cmd(
    preset: Optional[str] = typer.Option(
        None,
        "--preset",
        help="Agent preset: auto|antigravity|claude|codex|gemini|opencode|custom|clipboard",
    ),
    name: str = typer.Option("", "--name", help="Display name (for custom agent)"),
    command: Optional[str] = typer.Option(None, "--command", help="Custom command template (uses {prompt})"),
    resume_command: Optional[str] = typer.Option(
        None,
        "--resume-command",
        help="Custom resume command template (uses {session_id} and {prompt})",
    ),
    continue_command: Optional[str] = typer.Option(
        None,
        "--continue-command",
        help="Custom continue-latest command template (uses {prompt})",
    ),
    terminal: Optional[str] = typer.Option(None, "--terminal", help="Terminal emulator (auto|foot|kitty|...|none)"),
    browser: Optional[str] = typer.Option(
        None,
        "--browser",
        help="Browser tool guidance (auto|brave-devtools|playwright|chrome-devtools|manual)",
    ),
) -> None:
    """Configure which AI agent CLI PitWall launches (saved to [agent] in cv-tailor.toml)."""
    project_root = _default_project_root()
    cfg = load_config(project_root)

    if preset is None:
        detected = detect_installed_agents()
        console.print("[bold]Detected AI Agent CLIs:[/bold]")
        for item in detected:
            mark = "[green]installed[/green]" if item["installed"] else "[dim]not found[/dim]"
            console.print(f"  - {item['preset']:12s} ({item['name']}): {mark}")
        choices = f"auto, {', '.join(AUTO_DETECT_ORDER)}, custom, clipboard"
        chosen_preset = typer.prompt(f"Choose preset [{choices}]", default=cfg.agent.preset).strip().lower()
    else:
        chosen_preset = preset.strip().lower()

    cmd_list = shlex.split(command) if command is not None else (list(cfg.agent.command) if chosen_preset == "custom" else [])
    resume_list = (
        shlex.split(resume_command)
        if resume_command is not None
        else (list(cfg.agent.resume_command) if chosen_preset == "custom" else [])
    )
    cont_list = (
        shlex.split(continue_command)
        if continue_command is not None
        else (list(cfg.agent.continue_command) if chosen_preset == "custom" else [])
    )

    if chosen_preset == "custom" and not cmd_list:
        raw_cmd = typer.prompt('Custom command (use {prompt}, e.g. my-agent --prompt "{prompt}")')
        cmd_list = shlex.split(raw_cmd)

    chosen_terminal = (terminal if terminal is not None else cfg.agent.terminal).strip() or "auto"
    chosen_browser = (browser if browser is not None else cfg.agent.browser_tool).strip().lower() or "auto"

    try:
        new_agent = AgentConfig.model_validate(
            {
                "preset": chosen_preset,
                "name": name.strip() if name else (cfg.agent.name if chosen_preset == "custom" else ""),
                "command": cmd_list,
                "resume_command": resume_list,
                "continue_command": cont_list,
                "terminal": chosen_terminal,
                "browser_tool": chosen_browser,
            }
        )
    except Exception as exc:
        console.print(f"[red]ERROR:[/red] Invalid agent configuration: {exc}")
        raise typer.Exit(code=1)

    cfg_path = project_root / "cv-tailor.toml"
    save_agent_config(cfg_path, new_agent)
    resolved = resolve_agent(new_agent)
    console.print(f"[green]Saved [agent] config to {cfg_path}[/green]")
    console.print(
        f"Active agent: [bold]{resolved['name']}[/bold] "
        f"(preset={resolved['preset']}, mode={resolved['mode']}, browser={resolved['browser_tool']})"
    )


@app.command("scan-session")
def scan_session_cmd(
    title: str = typer.Option("", "--title", help="Conversation title (defaults to 'Job Scan — YYYY-MM-DD (Platforms)')"),
    no_rename: bool = typer.Option(False, "--no-rename", help="Record session ID without renaming the conversation"),
    as_json: bool = typer.Option(False, "--json", help="Print JSON output"),
) -> None:
    """Register the active agent conversation ID with PitWall and rename it to the scan date/platforms."""
    project_root = _default_project_root()
    info = sync_runtime_scan_session(project_root, title=title, rename=not no_rename)
    if as_json:
        typer.echo(json.dumps(info, indent=2, ensure_ascii=False))
        return
    console.print(
        f"[green]Scan session synced:[/green] title=[bold]{info['session_title']}[/bold]"
        + (f" | id={info['session_id']}" if info["session_id"] else "")
    )
    if info["rename_message"]:
        console.print(f"  {info['rename_message']}")


if __name__ == "__main__":
    app()
