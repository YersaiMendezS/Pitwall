"""Tracker generation (styled tracker.xlsx + index.csv) and bidirectional Calc edit sync."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from cv_tailor.archive import (
    app_id_for,
    applications_root,
    find_dist_artifacts,
    iter_application_dirs,
    update_status_file,
)
from cv_tailor.config import CvTailorConfig, check_export_mount, load_config
from cv_tailor.schema import (
    STATUS_LABELS,
    STATUS_ORDER,
    load_status,
    normalize_status,
)

INDEX_COLUMNS = [
    "id",
    "date",
    "applied_date",
    "company",
    "role",
    "language",
    "doc_label",
    "status",
    "fit_pct",
    "fit_label",
    "platform",
    "work_mode",
    "location",
    "salary",
    "cv_pdf",
    "cl_pdf",
    "report",
    "job_url",
    "notes",
    "updated_at",
]

# Status badge palette: (fill_hex, font_hex)
STATUS_COLORS: dict[str, tuple[str, str]] = {
    "Draft": ("E2E8F0", "334155"),
    "Ready": ("DBEAFE", "1E40AF"),
    "CV Sent": ("E0E7FF", "3730A3"),
    "Received": ("CFFAFE", "155E75"),
    "Viewed": ("BAE6FD", "0369A1"),
    "In Process": ("FEF3C7", "92400E"),
    "Interview": ("F3E8FF", "6B21A8"),
    "Offer": ("DCFCE7", "166534"),
    "Accepted": ("BBF7D0", "14532D"),
    "Not Selected": ("FEE2E2", "991B1B"),
    "Ghosted": ("F1F5F9", "475569"),
    "Withdrawn": ("F3F4F6", "4B5563"),
}

SYNC_STATE_FILENAME = ".sync_state.json"


@dataclass
class TrackerRow:
    app_id: str
    app_dir: Path
    date: str
    month: str
    applied_date: str
    updated_at: str
    company: str
    role: str
    language: str
    doc_label: str
    status: str
    status_label: str
    fit_pct: int | None
    fit_label: str
    fit_score: str
    platform: str
    work_mode: str
    location: str
    salary: str
    cv_pdf: str
    cv_docx: str
    cl_pdf: str
    cl_docx: str
    report_md: str
    job_url: str
    notes: str


@dataclass
class SyncResult:
    csv_path: Path
    xlsx_path: Path
    row_count: int
    imported_edits: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    drive_synced: bool = False
    drive_message: str = ""


def _is_locked(path: Path) -> bool:
    return (path.parent / f".~lock.{path.name}#").exists()


def _load_sync_state(root: Path) -> dict[str, Any]:
    state_path = root / SYNC_STATE_FILENAME
    if not state_path.exists():
        return {"rows": {}, "files": {}}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"rows": {}, "files": {}}


def _save_sync_state(root: Path, rows: list[TrackerRow], csv_path: Path, xlsx_path: Path) -> None:
    state_path = root / SYNC_STATE_FILENAME
    payload = {
        "rows": {
            r.app_id: {
                "status": r.status,
                "applied_date": r.applied_date,
                "notes": r.notes,
                "salary": r.salary,
                "work_mode": r.work_mode,
                "location": r.location,
            }
            for r in rows
        },
        "files": {
            "csv_mtime": csv_path.stat().st_mtime if csv_path.exists() else 0.0,
            "xlsx_mtime": xlsx_path.stat().st_mtime if xlsx_path.exists() else 0.0,
        },
    }
    state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def collect_tracker_rows(project_root: Path, *, config: CvTailorConfig | None = None) -> list[TrackerRow]:
    """Scan all application folders and build normalized TrackerRow records."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    rows: list[TrackerRow] = []

    for app_dir in iter_application_dirs(root):
        st = load_status(app_dir / "status.yaml")
        app_id = app_id_for(root, app_dir)
        artifacts = find_dist_artifacts(app_dir, root)
        rows.append(
            TrackerRow(
                app_id=app_id,
                app_dir=app_dir,
                date=st.date,
                month=st.date[:7] if len(st.date) >= 7 else "",
                applied_date=st.applied_date,
                updated_at=st.updated_at,
                company=st.company,
                role=st.role_title,
                language=st.language,
                doc_label=st.doc_label,
                status=st.status,
                status_label=STATUS_LABELS.get(st.status, st.status),
                fit_pct=st.fit_score_pct,
                fit_label=st.fit_label,
                fit_score=st.fit_score,
                platform=st.platform,
                work_mode=st.work_mode,
                location=st.location,
                salary=st.salary,
                cv_pdf=artifacts["cv_pdf"],
                cv_docx=artifacts["cv_docx"],
                cl_pdf=artifacts["cover_letter_pdf"],
                cl_docx=artifacts["cover_letter_docx"],
                report_md=artifacts["report_md"],
                job_url=st.job_url,
                notes=st.notes,
            )
        )

    rows.sort(key=lambda r: (r.date, r.company.lower(), r.role.lower()), reverse=True)
    return rows


def _read_xlsx_edits(xlsx_path: Path) -> dict[str, dict[str, str]]:
    wb = load_workbook(xlsx_path, data_only=True)
    if "Applications" not in wb.sheetnames:
        return {}
    ws = wb["Applications"]
    headers = [str(cell.value or "").strip() for cell in ws[1]]
    col_idx = {name: i for i, name in enumerate(headers)}
    if "ID" not in col_idx or "Status" not in col_idx:
        return {}

    records: dict[str, dict[str, str]] = {}
    for row_vals in ws.iter_rows(min_row=2, values_only=True):
        app_id = str(row_vals[col_idx["ID"]] or "").strip()
        if not app_id:
            continue

        def _val(col: str) -> str:
            idx = col_idx.get(col)
            if idx is None or idx >= len(row_vals) or row_vals[idx] is None:
                return ""
            raw = row_vals[idx]
            if hasattr(raw, "strftime"):
                return raw.strftime("%Y-%m-%d")
            return str(raw).strip()

        records[app_id] = {
            "status": _val("Status"),
            "applied_date": _val("Applied"),
            "notes": _val("Notes"),
            "salary": _val("Salary"),
            "work_mode": _val("Mode"),
            "location": _val("Location"),
        }
    return records


def _read_csv_edits(csv_path: Path) -> dict[str, dict[str, str]]:
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        records: dict[str, dict[str, str]] = {}
        for row in reader:
            app_id = (row.get("id") or row.get("folder") or "").strip()
            if not app_id:
                continue
            records[app_id] = {
                "status": (row.get("status") or "").strip(),
                "applied_date": (row.get("applied_date") or "").strip(),
                "notes": (row.get("notes") or "").strip(),
                "salary": (row.get("salary") or "").strip(),
                "work_mode": (row.get("work_mode") or "").strip(),
                "location": (row.get("location") or "").strip(),
            }
        return records


def import_tracker_edits(
    project_root: Path,
    *,
    config: CvTailorConfig | None = None,
) -> tuple[list[str], list[str]]:
    """Import user edits made externally in tracker.xlsx or index.csv back into status.yaml."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    state = _load_sync_state(root)
    prev_rows: dict[str, dict[str, str]] = state.get("rows", {})
    prev_files: dict[str, float] = state.get("files", {})

    if not prev_rows:
        return [], []

    xlsx_path = root / "tracker.xlsx"
    csv_path = root / "index.csv"
    edits_log: list[str] = []
    warnings: list[str] = []

    candidates: list[tuple[str, Path, float]] = []
    if xlsx_path.exists() and not _is_locked(xlsx_path):
        mtime = xlsx_path.stat().st_mtime
        if mtime > float(prev_files.get("xlsx_mtime", 0.0)) + 1.0:
            candidates.append(("tracker.xlsx", xlsx_path, mtime))
    if csv_path.exists() and not _is_locked(csv_path):
        mtime = csv_path.stat().st_mtime
        if mtime > float(prev_files.get("csv_mtime", 0.0)) + 1.0:
            candidates.append(("index.csv", csv_path, mtime))

    if not candidates:
        return [], []

    # Process the most recently modified spreadsheet source
    candidates.sort(key=lambda item: item[2], reverse=True)
    source_name, source_path, _ = candidates[0]

    try:
        parsed = _read_xlsx_edits(source_path) if source_name == "tracker.xlsx" else _read_csv_edits(source_path)
    except Exception as exc:
        warnings.append(f"Could not import edits from {source_name}: {exc}")
        return [], warnings

    dir_map = {app_id_for(root, d): d for d in iter_application_dirs(root)}

    for app_id, current_vals in parsed.items():
        if app_id not in prev_rows or app_id not in dir_map:
            continue
        prev = prev_rows[app_id]
        app_dir = dir_map[app_id]

        changed: dict[str, str] = {}
        raw_status = current_vals.get("status", "")
        if raw_status:
            try:
                norm_status = normalize_status(raw_status)
                if norm_status != prev.get("status"):
                    changed["status"] = norm_status
            except ValueError:
                warnings.append(f"Ignored invalid status '{raw_status}' for {app_id} in {source_name}.")

        for key in ("applied_date", "notes", "salary", "work_mode", "location"):
            val = current_vals.get(key, "")
            if val != prev.get(key, ""):
                changed[key] = val

        if changed:
            update_status_file(
                app_dir,
                status=changed.get("status"),
                applied_date=changed.get("applied_date"),
                notes=changed.get("notes"),
                salary=changed.get("salary"),
                work_mode=changed.get("work_mode"),
                location=changed.get("location"),
            )
            fields_desc = ", ".join(f"{k}={v!r}" for k, v in changed.items())
            edits_log.append(f"{app_id}: {fields_desc} (from {source_name})")

    return edits_log, warnings


def _write_csv(csv_path: Path, rows: list[TrackerRow], *, drive_mode: bool = False) -> None:
    def _drive_rel(local_rel: str) -> str:
        if not drive_mode or not local_rel:
            return local_rel
        return local_rel.replace("/dist/", "/")

    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=INDEX_COLUMNS)
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "id": r.app_id,
                    "date": r.date,
                    "applied_date": r.applied_date,
                    "company": r.company,
                    "role": r.role,
                    "language": r.language,
                    "doc_label": r.doc_label,
                    "status": r.status,
                    "fit_pct": "" if r.fit_pct is None else str(r.fit_pct),
                    "fit_label": r.fit_label,
                    "platform": r.platform,
                    "work_mode": r.work_mode,
                    "location": r.location,
                    "salary": r.salary,
                    "cv_pdf": _drive_rel(r.cv_pdf),
                    "cl_pdf": _drive_rel(r.cl_pdf),
                    "report": "" if drive_mode else r.report_md,
                    "job_url": r.job_url,
                    "notes": r.notes,
                    "updated_at": r.updated_at,
                }
            )


def _write_xlsx(
    xlsx_path: Path,
    rows: list[TrackerRow],
    *,
    drive_mode: bool = False,
    include_report_in_drive: bool = False,
) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Applications"

    headers = [
        "Month",
        "Company",
        "Role",
        "Lang",
        "Status",
        "Fit %",
        "Fit",
        "Platform",
        "Mode",
        "Applied",
        "CV",
        "Cover Letter",
        "Report",
        "Job Post",
        "Location",
        "Salary",
        "Notes",
        "ID",
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    thin_side = Side(style="thin", color="D9E2EC")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.row_dimensions[1].height = 24
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center" if col_idx in (1, 4, 5, 6, 10, 11, 12, 13, 14) else "left", vertical="center")
        cell.border = cell_border

    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    link_font = Font(name="Calibri", size=10, color="1D4ED8", underline="single")
    body_font = Font(name="Calibri", size=10, color="1F2933")
    muted_font = Font(name="Calibri", size=10, color="64748B")

    def _link_target(local_rel: str) -> str:
        if not local_rel:
            return ""
        return local_rel.replace("/dist/", "/") if drive_mode else local_rel

    for row_num, r in enumerate(rows, start=2):
        fit_fraction = (r.fit_pct / 100.0) if r.fit_pct is not None else None
        cv_target = _link_target(r.cv_pdf)
        cl_target = _link_target(r.cl_pdf)
        rep_target = "" if (drive_mode and not include_report_in_drive) else r.report_md

        row_values = [
            r.month,
            r.company,
            r.role,
            r.language.upper(),
            r.status_label,
            fit_fraction,
            r.fit_label,
            r.platform,
            r.work_mode,
            r.applied_date,
            r.doc_label if cv_target else "",
            "Cover Letter" if cl_target else "",
            "Report" if rep_target else "",
            (r.platform or "Open Link") if r.job_url else "",
            r.location,
            r.salary,
            r.notes,
            r.app_id,
        ]
        ws.append(row_values)
        ws.row_dimensions[row_num].height = 20

        base_fill = zebra_fill if row_num % 2 == 1 else white_fill
        for c_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_num, column=c_idx)
            cell.font = body_font
            cell.fill = base_fill
            cell.border = cell_border
            cell.alignment = Alignment(vertical="center", wrap_text=(c_idx == 17))

        # Center compact columns
        for c_idx in (1, 4, 5, 6, 10, 11, 12, 13, 14):
            ws.cell(row=row_num, column=c_idx).alignment = Alignment(horizontal="center", vertical="center")

        # Status badge styling
        st_cell = ws.cell(row=row_num, column=5)
        bg_hex, fg_hex = STATUS_COLORS.get(r.status_label, ("E2E8F0", "334155"))
        st_cell.fill = PatternFill(start_color=bg_hex, end_color=bg_hex, fill_type="solid")
        st_cell.font = Font(name="Calibri", size=10, bold=True, color=fg_hex)

        # Fit % formatting
        fit_cell = ws.cell(row=row_num, column=6)
        if fit_fraction is not None:
            fit_cell.number_format = "0%"
            if fit_fraction >= 0.80:
                fit_cell.fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
                fit_cell.font = Font(name="Calibri", size=10, bold=True, color="166534")
            elif fit_fraction >= 0.70:
                fit_cell.fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
                fit_cell.font = Font(name="Calibri", size=10, bold=True, color="92400E")
            else:
                fit_cell.fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
                fit_cell.font = Font(name="Calibri", size=10, bold=True, color="991B1B")

        # Compact clickable hyperlinks
        if cv_target:
            c_cv = ws.cell(row=row_num, column=11)
            c_cv.hyperlink = cv_target
            c_cv.font = link_font
        if cl_target:
            c_cl = ws.cell(row=row_num, column=12)
            c_cl.hyperlink = cl_target
            c_cl.font = link_font
        if rep_target:
            c_rep = ws.cell(row=row_num, column=13)
            c_rep.hyperlink = rep_target
            c_rep.font = link_font
        if r.job_url:
            c_url = ws.cell(row=row_num, column=14)
            c_url.hyperlink = r.job_url
            c_url.font = link_font

        ws.cell(row=row_num, column=18).font = muted_font

    max_data_row = max(len(rows) + 1, 2)
    validation_end = max(max_data_row + 100, 200)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:R{max_data_row}"

    # Interactive Status Dropdown Validation
    dropdown_formula = '"' + ",".join(STATUS_LABELS[s] for s in STATUS_ORDER) + '"'
    dv = DataValidation(type="list", formula1=dropdown_formula, allow_blank=False)
    dv.promptTitle = "Application Status"
    dv.prompt = "Select current stage for this application."
    ws.add_data_validation(dv)
    dv.add(f"E2:E{validation_end}")

    # Conditional formatting so changing Status in Calc updates badge color live
    for label, (bg_hex, fg_hex) in STATUS_COLORS.items():
        ws.conditional_formatting.add(
            f"E2:E{validation_end}",
            CellIsRule(
                operator="equal",
                formula=[f'"{label}"'],
                fill=PatternFill(start_color=bg_hex, end_color=bg_hex, fill_type="solid"),
                font=Font(name="Calibri", size=10, bold=True, color=fg_hex),
            ),
        )

    # Column widths + hide ID column cleanly
    col_widths = {
        1: 10,
        2: 26,
        3: 32,
        4: 7,
        5: 15,
        6: 8,
        7: 16,
        8: 14,
        9: 11,
        10: 12,
        11: 10,
        12: 13,
        13: 10,
        14: 14,
        15: 20,
        16: 18,
        17: 34,
        18: 36,
    }
    for idx, width in col_widths.items():
        col_letter = get_column_letter(idx)
        ws.column_dimensions[col_letter].width = width
    ws.column_dimensions["R"].hidden = True

    # Sheet 2: Dynamic Summary & Funnel
    ws_sum = wb.create_sheet("Summary")
    ws_sum["A1"] = "cv-tailor Application Summary"
    ws_sum["A1"].font = Font(name="Calibri", size=14, bold=True, color="1B365D")

    ws_sum["A3"] = "Status"
    ws_sum["B3"] = "Count"
    ws_sum["C3"] = "Share"
    for col_idx in (1, 2, 3):
        c = ws_sum.cell(row=3, column=col_idx)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")

    total_row = 4 + len(STATUS_ORDER)
    for offset, st_key in enumerate(STATUS_ORDER):
        r_idx = 4 + offset
        label = STATUS_LABELS[st_key]
        ws_sum.cell(row=r_idx, column=1, value=label)
        bg_hex, fg_hex = STATUS_COLORS.get(label, ("E2E8F0", "334155"))
        ws_sum.cell(row=r_idx, column=1).fill = PatternFill(start_color=bg_hex, end_color=bg_hex, fill_type="solid")
        ws_sum.cell(row=r_idx, column=1).font = Font(name="Calibri", size=10, bold=True, color=fg_hex)

        cnt_cell = ws_sum.cell(row=r_idx, column=2, value=f'=COUNTIF(Applications!$E$2:$E$1000, A{r_idx})')
        cnt_cell.alignment = Alignment(horizontal="center")

        pct_cell = ws_sum.cell(row=r_idx, column=3, value=f'=IF($B${total_row}=0, 0, B{r_idx}/$B${total_row})')
        pct_cell.number_format = "0.0%"
        pct_cell.alignment = Alignment(horizontal="center")

    ws_sum.cell(row=total_row, column=1, value="Total").font = Font(name="Calibri", size=10, bold=True)
    ws_sum.cell(row=total_row, column=2, value=f"=SUM(B4:B{total_row - 1})").font = Font(name="Calibri", size=10, bold=True)
    ws_sum.cell(row=total_row, column=2).alignment = Alignment(horizontal="center")
    ws_sum.cell(row=total_row, column=3, value="=1").number_format = "0.0%"
    ws_sum.cell(row=total_row, column=3).alignment = Alignment(horizontal="center")

    # Key KPI card next to status table
    ws_sum["E3"] = "Key Metric"
    ws_sum["F3"] = "Value"
    for col_idx in (5, 6):
        c = ws_sum.cell(row=3, column=col_idx)
        c.fill = header_fill
        c.font = header_font

    # Rows in status table: draft=4, ready=5, sent=6, received=7, viewed=8, in_process=9, interview=10, offer=11, accepted=12
    kpis = [
        ("Total Applications", f"=B{total_row}", "0"),
        ("Submitted (Sent+)", "=SUM(B6:B12)", "0"),
        ("Active Pipeline (Sent..Offer)", "=SUM(B6:B11)", "0"),
        ("Response Rate (Viewed+ / Submitted)", "=IF(F5=0, 0, SUM(B8:B12)/F5)", "0.0%"),
        ("Average Fit Score", "=IFERROR(AVERAGE(Applications!$F$2:$F$1000), 0)", "0.0%"),
        ("English Applications", '=COUNTIF(Applications!$D$2:$D$1000, "EN")', "0"),
        ("Spanish Applications", '=COUNTIF(Applications!$D$2:$D$1000, "ES")', "0"),
    ]
    for offset, (metric_name, formula, num_fmt) in enumerate(kpis):
        r_idx = 4 + offset
        ws_sum.cell(row=r_idx, column=5, value=metric_name).font = Font(name="Calibri", size=10, bold=True)
        val_cell = ws_sum.cell(row=r_idx, column=6, value=formula)
        val_cell.number_format = num_fmt
        val_cell.alignment = Alignment(horizontal="center")

    ws_sum.column_dimensions["A"].width = 18
    ws_sum.column_dimensions["B"].width = 10
    ws_sum.column_dimensions["C"].width = 10
    ws_sum.column_dimensions["D"].width = 4
    ws_sum.column_dimensions["E"].width = 34
    ws_sum.column_dimensions["F"].width = 14

    wb.save(xlsx_path)


def sync_tracker(
    project_root: Path,
    *,
    config: CvTailorConfig | None = None,
    import_edits: bool = True,
    export_drive: bool = False,
) -> SyncResult:
    """Import external Calc edits, rebuild index.csv + tracker.xlsx, and optionally sync to Drive."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)

    imported_edits: list[str] = []
    warnings: list[str] = []
    if import_edits:
        imported_edits, imp_warnings = import_tracker_edits(project_root, config=cfg)
        warnings.extend(imp_warnings)

    rows = collect_tracker_rows(project_root, config=cfg)
    csv_path = root / "index.csv"
    xlsx_path = root / "tracker.xlsx"

    if _is_locked(csv_path):
        warnings.append(f"Skipped updating {csv_path.name}: file is currently open in LibreOffice.")
    else:
        _write_csv(csv_path, rows, drive_mode=False)

    if _is_locked(xlsx_path):
        warnings.append(f"Skipped updating {xlsx_path.name}: file is currently open in LibreOffice.")
    else:
        _write_xlsx(xlsx_path, rows, drive_mode=False)

    _save_sync_state(root, rows, csv_path, xlsx_path)

    drive_synced = False
    drive_message = ""
    if export_drive and cfg.export_enabled and cfg.export_sync_tracker and cfg.export_dir.strip():
        export_dir = cfg.resolve_export_dir()
        ok, reason = check_export_mount(export_dir)
        if ok:
            try:
                export_dir.mkdir(parents=True, exist_ok=True)
                _write_csv(export_dir / "index.csv", rows, drive_mode=True)
                _write_xlsx(
                    export_dir / "tracker.xlsx",
                    rows,
                    drive_mode=True,
                    include_report_in_drive=cfg.export_include_report,
                )
                drive_synced = True
                drive_message = f"Synced tracker.xlsx & index.csv to {export_dir}"
            except OSError as exc:
                drive_message = f"Drive tracker sync error ({export_dir}): {exc}"
                warnings.append(drive_message)
        else:
            drive_message = reason
            warnings.append(reason)

    return SyncResult(
        csv_path=csv_path,
        xlsx_path=xlsx_path,
        row_count=len(rows),
        imported_edits=imported_edits,
        warnings=warnings,
        drive_synced=drive_synced,
        drive_message=drive_message,
    )
