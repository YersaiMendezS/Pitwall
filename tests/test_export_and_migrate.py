"""Tests for Google Drive export, mount safety, build status preservation, and migration."""

from __future__ import annotations

from pathlib import Path

import yaml
from typer.testing import CliRunner

from cv_tailor.archive import export_application_to_drive, migrate_applications
from cv_tailor.cli import app
from cv_tailor.config import check_export_mount
from cv_tailor.schema import load_status
from test_verify import MASTER_PATH, _sample_en_tailored_dict


def test_mount_safety_blocks_unmounted_googledrive_path(tmp_path: Path) -> None:
    fake_gdrive = tmp_path / "GoogleDrive" / "user@gmail.com" / "Applications"
    ok, msg = check_export_mount(fake_gdrive)
    assert not ok
    assert "mount" in msg.lower()


def test_export_to_drive_mirrors_flat_files_and_prunes_stale(tmp_path: Path, monkeypatch) -> None:
    export_root = tmp_path / "drive_export"
    monkeypatch.setenv("CV_TAILOR_EXPORT_DIR", str(export_root))

    app_dir = tmp_path / "applications" / "2026-12" / "ibm_qa-test-developer"
    dist = app_dir / "dist"
    dist.mkdir(parents=True)
    (app_dir / "status.yaml").write_text(
        yaml.safe_dump(
            {
                "company": "IBM",
                "role_title": "QA Test Developer",
                "language": "en",
                "doc_label": "Resume",
                "date": "2026-12-07",
                "status": "ready",
            }
        ),
        encoding="utf-8",
    )
    (dist / "Alex_Rivera_Resume_IBM_QA-Test-Developer.pdf").write_bytes(b"%PDF-1.4\nnew")
    (dist / "Alex_Rivera_Resume_IBM_QA-Test-Developer.docx").write_bytes(b"PKdocx")

    # Pre-seed stale file in Drive target
    drive_app = export_root / "2026-12" / "ibm_qa-test-developer"
    drive_app.mkdir(parents=True)
    (drive_app / "Old_Stale_CV.pdf").write_bytes(b"old")

    res1 = export_application_to_drive(tmp_path, app_dir)
    assert len(res1.exported_files) == 2
    assert len(res1.pruned_files) == 1
    assert not (drive_app / "Old_Stale_CV.pdf").exists()
    assert not (drive_app / "dist").exists()
    assert (drive_app / "Alex_Rivera_Resume_IBM_QA-Test-Developer.pdf").exists()

    # Second run skips unchanged files
    res2 = export_application_to_drive(tmp_path, app_dir)
    assert len(res2.exported_files) == 0
    assert res2.skipped_unchanged == 2


def test_export_to_drive_handles_oserror_gracefully(tmp_path: Path, monkeypatch) -> None:
    export_root = tmp_path / "drive_export"
    monkeypatch.setenv("CV_TAILOR_EXPORT_DIR", str(export_root))

    app_dir = tmp_path / "applications" / "2026-12" / "ibm_qa-test-developer"
    dist = app_dir / "dist"
    dist.mkdir(parents=True)
    (dist / "Alex_Rivera_CV_IBM_QA-Test-Developer.pdf").write_bytes(b"%PDF-1.4\nx")

    orig_mkdir = Path.mkdir

    def fail_mkdir(self, *args, **kwargs):
        if "drive_export" in str(self):
            raise OSError(5, "Input/output error")
        return orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)
    res = export_application_to_drive(tmp_path, app_dir)
    assert "Input/output error" in res.skipped_reason


def test_build_preserves_sent_status_and_cleans_stale_dist(tmp_path: Path, monkeypatch) -> None:
    export_root = tmp_path / "drive_export"
    monkeypatch.setenv("CV_TAILOR_EXPORT_DIR", str(export_root))
    monkeypatch.setattr("cv_tailor.cli._default_project_root", lambda: tmp_path)

    app_dir = tmp_path / "applications" / "2026-11" / "contoso-cloud_junior-net-backend-developer"
    dist = app_dir / "dist"
    dist.mkdir(parents=True)
    (dist / "Alex_Rivera_CV_OldName_OldRole.pdf").write_bytes(b"stale")
    (app_dir / "status.yaml").write_text(
        yaml.safe_dump(
            {
                "company": "Contoso Cloud",
                "role_title": "Junior .NET Backend Developer",
                "language": "en",
                "doc_label": "Resume",
                "date": "2026-11-26",
                "status": "sent",
            }
        ),
        encoding="utf-8",
    )
    (app_dir / "tailored_cv.yaml").write_text(
        yaml.safe_dump(_sample_en_tailored_dict(), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    runner = CliRunner()
    res = runner.invoke(
        app,
        ["build", str(app_dir), "--master", str(MASTER_PATH), "--skip-cover-letter"],
    )
    assert res.exit_code == 0, res.output
    assert not (dist / "Alex_Rivera_CV_OldName_OldRole.pdf").exists()
    assert (dist / "Alex_Rivera_Resume_Contoso-Cloud_Junior-NET-Backend-Developer.pdf").exists()
    assert (export_root / "2026-11" / "contoso-cloud_junior-net-backend-developer" / "Alex_Rivera_Resume_Contoso-Cloud_Junior-NET-Backend-Developer.pdf").exists()
    assert (export_root / "tracker.xlsx").exists()

    st = load_status(app_dir / "status.yaml")
    assert st.status == "sent"


def test_migrate_legacy_folders_dry_run_and_apply(tmp_path: Path, monkeypatch) -> None:
    export_root = tmp_path / "drive_export"
    monkeypatch.setenv("CV_TAILOR_EXPORT_DIR", str(export_root))

    legacy = tmp_path / "applications" / "2026-11-28_ttec_specialist-wfm-real-time"
    dist = legacy / "dist"
    dist.mkdir(parents=True)
    (legacy / "status.yaml").write_text(
        yaml.safe_dump(
            {
                "company": "TTEC",
                "role_title": "Specialist WFM Real Time",
                "language": "en",
                "date": "2026-11-28",
                "status": "applied",
                "fit_score": "72% — Good Fit",
                "job_url": "https://www.linkedin.com/jobs/view/123/",
                "notes": "Submitted online",
            }
        ),
        encoding="utf-8",
    )
    (dist / "Alex_Rivera_Resume_TTEC_SpecialistWFMRealTime.pdf").write_bytes(b"%PDF-1.4\nttec")
    (dist / "Alex_Rivera_CV_TTEC_SpecialistWFMRealTime.docx").write_bytes(b"PKdocx")

    dry = migrate_applications(tmp_path, candidate_ascii_name="Alex Rivera", dry_run=True, sync_drive=False)
    assert len(dry.items) == 1
    assert dry.items[0].new_rel == "2026-11/ttec_specialist-wfm-real-time"
    assert dry.items[0].doc_label == "Resume"
    assert legacy.exists()

    applied = migrate_applications(tmp_path, candidate_ascii_name="Alex Rivera", dry_run=False, sync_drive=True)
    assert not legacy.exists()
    migrated = tmp_path / "applications" / "2026-11" / "ttec_specialist-wfm-real-time"
    assert migrated.exists()
    assert (migrated / "dist" / "Alex_Rivera_Resume_TTEC_Specialist-WFM-Real-Time.pdf").exists()
    assert (migrated / "dist" / "Alex_Rivera_Resume_TTEC_Specialist-WFM-Real-Time.docx").exists()

    st = load_status(migrated / "status.yaml")
    assert st.status == "sent"
    assert st.fit_score_pct == 72
    assert st.platform == "LinkedIn"
    assert applied.exported_count == 2
    assert (export_root / "2026-11" / "ttec_specialist-wfm-real-time" / "Alex_Rivera_Resume_TTEC_Specialist-WFM-Real-Time.pdf").exists()


def test_default_config_skips_export_safely(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CV_TAILOR_EXPORT_DIR", raising=False)
    monkeypatch.delenv("CV_TAILOR_DISABLE_EXPORT", raising=False)

    app_dir = tmp_path / "applications" / "2026-12" / "acme_backend-dev"
    dist = app_dir / "dist"
    dist.mkdir(parents=True)
    (dist / "Alex_Rivera_CV_Acme_Backend-Dev.pdf").write_bytes(b"%PDF-1.4\nx")

    res = export_application_to_drive(tmp_path, app_dir)
    assert res.exported_files == []
    assert "disabled" in res.skipped_reason.lower() or "not configured" in res.skipped_reason.lower()
