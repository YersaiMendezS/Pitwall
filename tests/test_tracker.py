"""Tests for tracker.xlsx, index.csv, status normalization, lock safety, and Calc edit import."""

from __future__ import annotations

import os
import time
from pathlib import Path

from openpyxl import load_workbook

from cv_tailor.archive import create_application
from cv_tailor.schema import STATUS_LABELS, load_status, normalize_status
from cv_tailor.tracker import sync_tracker


def test_status_normalization_aliases() -> None:
    assert normalize_status("applied") == "sent"
    assert normalize_status("CV Sent") == "sent"
    assert normalize_status("rejected") == "not_selected"
    assert normalize_status("Not Selected") == "not_selected"
    assert normalize_status("In Process") == "in_process"
    assert normalize_status("ghosted") == "ghosted"


def test_tracker_xlsx_structure_and_bidirectional_calc_import(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    app_dir = create_application(
        tmp_path,
        company="IBM",
        role="QA Test Developer",
        language="en",
        doc_label="Resume",
        job_url="https://careers.ibm.com/job/147873",
        app_date="2026-12-07",
    )
    # Create dummy PDF so hyperlink populates
    pdf_path = app_dir / "dist" / "Alex_Rivera_Resume_IBM_QA-Test-Developer.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%fake\n")

    res = sync_tracker(tmp_path, import_edits=False, export_drive=False)
    assert res.row_count == 1
    assert res.xlsx_path.exists()
    assert res.csv_path.exists()

    wb = load_workbook(res.xlsx_path)
    assert "Applications" in wb.sheetnames
    assert "Summary" in wb.sheetnames

    ws = wb["Applications"]
    assert ws.cell(row=2, column=2).value == "IBM"
    assert ws.cell(row=2, column=5).value == STATUS_LABELS["draft"]
    cv_cell = ws.cell(row=2, column=11)
    assert cv_cell.value == "Resume"
    assert cv_cell.hyperlink is not None
    assert "dist/Alex_Rivera_Resume_IBM_QA-Test-Developer.pdf" in cv_cell.hyperlink.target

    # Simulate editing status and notes in LibreOffice Calc, then saving
    ws.cell(row=2, column=5).value = "CV Sent"
    ws.cell(row=2, column=17).value = "Applied on company portal"
    wb.save(res.xlsx_path)
    future = time.time() + 5.0
    os.utime(res.xlsx_path, (future, future))

    res2 = sync_tracker(tmp_path, import_edits=True, export_drive=False)
    assert len(res2.imported_edits) == 1

    st = load_status(app_dir / "status.yaml")
    assert st.status == "sent"
    assert st.notes == "Applied on company portal"
    assert st.applied_date != ""


def test_tracker_skips_locked_spreadsheet(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    create_application(
        tmp_path,
        company="Acme",
        role="Backend Dev",
        language="en",
        app_date="2026-12-07",
    )
    lock_file = tmp_path / "applications" / ".~lock.tracker.xlsx#"
    lock_file.write_text(",user,localhost,", encoding="utf-8")

    res = sync_tracker(tmp_path, import_edits=True, export_drive=False)
    assert any("LibreOffice" in w for w in res.warnings)
