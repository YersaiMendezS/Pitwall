"""Integration tests for hybrid email sync, credentials security, and 1-click review queue."""

from __future__ import annotations

import stat
from pathlib import Path

from cv_tailor.archive import create_application, update_status_file
from cv_tailor.config import EmailCredentials, load_config, load_email_credentials, write_email_credentials
from cv_tailor.email_imap import EmailMessageRecord, ImapFetchBatch
from cv_tailor.email_sync import (
    approve_suggestion,
    dismiss_suggestion,
    load_email_queue,
    sync_email,
)
from cv_tailor.schema import load_status
from cv_tailor.tracker import collect_tracker_rows


def _fake_creds() -> EmailCredentials:
    return EmailCredentials(
        email="alex.rivera@example.com",
        password="abcd efgh ijkl mnop",
        imap_host="imap.gmail.com",
        imap_port=993,
        mailbox="INBOX",
        source="test",
    )


def test_credentials_written_with_0600_and_normalized(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CV_TAILOR_EMAIL_USER", raising=False)
    monkeypatch.delenv("CV_TAILOR_EMAIL_PASSWORD", raising=False)

    creds_file = tmp_path / "email.env"
    write_email_credentials(
        creds_file,
        email="alex.rivera@example.com",
        password="abcd efgh ijkl mnop",
    )
    mode = stat.S_IMODE(creds_file.stat().st_mode)
    assert mode == 0o600

    monkeypatch.setenv("CV_TAILOR_EMAIL_CREDENTIALS_FILE", str(creds_file))
    cfg = load_config(tmp_path)
    loaded = load_email_credentials(cfg)
    assert loaded is not None
    assert loaded.email == "alex.rivera@example.com"
    assert loaded.password == "abcdefghijklmnop"
    assert loaded.permission_warning == ""


def test_hybrid_sync_auto_applies_safe_and_queues_major_and_untracked(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")

    victaulic_dir = create_application(
        tmp_path,
        company="Victaulic",
        role="Service Desk Analyst I",
        language="en",
        platform="Indeed",
        app_date="2026-12-08",
    )
    update_status_file(victaulic_dir, status="sent", notes="Applied via Workday")

    ttec_dir = create_application(
        tmp_path,
        company="TTEC",
        role="Bilingual Customer Service Representative",
        language="en",
        platform="Company Site",
        app_date="2026-12-10",
    )
    update_status_file(ttec_dir, status="received")

    messages = [
        # 1. High-confidence Received confirmation -> should AUTO-APPLY (sent -> received)
        EmailMessageRecord(
            uid=101,
            message_id="<m101@myworkday.com>",
            gmail_id="1a257ab20ffc5eeb",
            received_date="2026-12-09",
            sender_name="Victaulic Workday",
            sender_email="victaulic@myworkday.com",
            subject="Thank you for applying to Service Desk Analyst I",
            body_text="We received your application for Service Desk Analyst I at Victaulic.",
            snippet="We received your application for Service Desk Analyst I at Victaulic.",
        ),
        # 2. Interview invite -> should QUEUE for 1-click review (not auto-apply)
        EmailMessageRecord(
            uid=102,
            message_id="<m102@ttec.com>",
            gmail_id="1a25ff9900112233",
            received_date="2026-12-14",
            sender_name="TTEC Recruiting",
            sender_email="recruiting@ttec.com",
            subject="Interview Invitation — Bilingual Customer Service Representative",
            body_text="Hi Alex, we would like to invite you to an interview for Bilingual Customer Service Representative at TTEC.",
            snippet="Hi Alex, we would like to invite you to an interview...",
        ),
        # 3. Untracked external Computrabajo app -> should QUEUE as untracked_application
        EmailMessageRecord(
            uid=103,
            message_id="<m103@computrabajo.com>",
            gmail_id="1a25b245b2b65be9",
            received_date="2026-12-13",
            sender_name="Computrabajo",
            sender_email="seguimiento@computrabajo.com",
            subject="TR Network ha visto tu CV para Desarrollador Backend",
            body_text="La empresa TR Network vio tu CV para Desarrollador Backend en Computrabajo.",
            snippet="La empresa TR Network vio tu CV para Desarrollador Backend...",
        ),
        # 4. Job alert digest -> should be skipped as noise
        EmailMessageRecord(
            uid=104,
            message_id="<m104@linkedin.com>",
            gmail_id="1a25000000000001",
            received_date="2026-12-14",
            sender_name="LinkedIn Job Alerts",
            sender_email="jobalerts-noreply@linkedin.com",
            subject="25 new jobs matching Software Engineer",
            body_text="Check out these new jobs in Mexico City.",
            snippet="Check out these new jobs...",
        ),
    ]

    def fake_fetcher(*_args, **_kwargs) -> ImapFetchBatch:
        return ImapFetchBatch(
            uidvalidity="999",
            highest_uid=104,
            scanned_headers=10,
            messages=messages,
        )

    # First verify dry-run touches nothing
    dry = sync_email(tmp_path, dry_run=True, fetcher=fake_fetcher, creds_override=_fake_creds())
    assert len(dry.auto_applied) == 1
    assert len(dry.queued) == 2
    assert load_status(victaulic_dir / "status.yaml").status == "sent"
    assert load_email_queue(tmp_path / "applications") == []

    # Real sync
    res = sync_email(tmp_path, dry_run=False, fetcher=fake_fetcher, creds_override=_fake_creds())
    assert len(res.auto_applied) == 1
    assert res.auto_applied[0].new_status == "received"
    assert len(res.queued) == 2
    assert res.skipped_noise == 1

    # Victaulic auto-updated with auditable note
    v_status = load_status(victaulic_dir / "status.yaml")
    assert v_status.status == "received"
    assert "Applied via Workday" in v_status.notes
    assert "1a257ab20ffc5eeb" in v_status.notes

    # TTEC remains 'received' until user approves interview
    assert load_status(ttec_dir / "status.yaml").status == "received"

    # Re-syncing identical messages is completely idempotent (all skipped as duplicates)
    res2 = sync_email(tmp_path, dry_run=False, fetcher=fake_fetcher, creds_override=_fake_creds())
    assert res2.skipped_duplicates == 4
    assert len(res2.auto_applied) == 0
    assert len(res2.queued) == 0

    # Approve TTEC interview suggestion
    pending = [q for q in load_email_queue(tmp_path / "applications") if q.state == "pending"]
    assert len(pending) == 2
    status_item = next(q for q in pending if q.kind == "status_update")
    untracked_item = next(q for q in pending if q.kind == "untracked_application")

    approve_suggestion(tmp_path, status_item.id)
    t_status = load_status(ttec_dir / "status.yaml")
    assert t_status.status == "interview"
    assert "1a25ff9900112233" in t_status.notes

    # Approve Untracked TR Network application -> creates folder & tracker row
    _item, created_id, _drive = approve_suggestion(tmp_path, untracked_item.id)
    assert "tr-network" in created_id
    all_rows = collect_tracker_rows(tmp_path)
    assert len(all_rows) == 3
    tr_row = next(r for r in all_rows if r.app_id == created_id)
    assert tr_row.status == "viewed"
    assert tr_row.platform == "Computrabajo"
    assert "1a25b245b2b65be9" in tr_row.notes


def test_dismiss_suggestion_prevents_requeue(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    msg = EmailMessageRecord(
        uid=201,
        message_id="<m201@computrabajo.com>",
        gmail_id="1a25deadbeef0001",
        received_date="2026-12-14",
        sender_name="Computrabajo",
        sender_email="seguimiento@computrabajo.com",
        subject="Nach ha visto tu CV para iOS Developer",
        body_text="Nach vio tu CV para iOS Developer.",
        snippet="Nach vio tu CV para iOS Developer.",
    )

    def fake_fetcher(*_args, **_kwargs) -> ImapFetchBatch:
        return ImapFetchBatch(uidvalidity="1", highest_uid=201, scanned_headers=1, messages=[msg])

    res = sync_email(tmp_path, fetcher=fake_fetcher, creds_override=_fake_creds())
    assert len(res.queued) == 1
    item_id = res.queued[0].id

    dismiss_suggestion(tmp_path, item_id)
    pending = [q for q in load_email_queue(tmp_path / "applications") if q.state == "pending"]
    assert pending == []

    # Re-syncing should NOT re-queue dismissed email
    res2 = sync_email(tmp_path, fetcher=fake_fetcher, creds_override=_fake_creds())
    assert res2.queued == []
    assert res2.skipped_duplicates == 1


def test_action_url_gmail_url_and_semantic_dedup_for_computrabajo_duplicates(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    app_dir = create_application(
        tmp_path,
        company="Smart Fit",
        role="Asistente en proyectos IT",
        language="es",
        platform="Computrabajo",
        job_url="https://mx.computrabajo.com/ofertas/123",
        app_date="2026-12-08",
    )
    update_status_file(app_dir, status="received")

    # Two separate Computrabajo notifications on the same day with different Message-IDs
    m1 = EmailMessageRecord(
        uid=301,
        message_id="<ct-dup-1@computrabajo.com>",
        gmail_id="1a257daeb4dd057d",
        received_date="2026-12-08",
        sender_name="Postulaciones Computrabajo",
        sender_email="postulaciones@computrabajo.com",
        subject="Alex, tienes novedades en tu postulación a Asistente en proyectos IT",
        body_text="Nuevo estado en Asistente en proyectos IT.",
        snippet="Nuevo estado en Asistente en proyectos IT.",
        action_url="https://mx.computrabajo.com/candidate/postulacion/abc",
        action_label="Ver mi postulación",
    )
    m2 = EmailMessageRecord(
        uid=302,
        message_id="<ct-dup-2@computrabajo.com>",
        gmail_id="1a257daff61c05e6",
        received_date="2026-12-08",
        sender_name="Postulaciones Computrabajo",
        sender_email="postulaciones@computrabajo.com",
        subject="Alex, tienes novedades en tu postulación a Asistente en proyectos IT",
        body_text="Nuevo estado en Asistente en proyectos IT.",
        snippet="Nuevo estado en Asistente en proyectos IT.",
        action_url="https://mx.computrabajo.com/candidate/postulacion/abc",
        action_label="Ver mi postulación",
    )

    def fake_fetcher(*_args, **_kwargs) -> ImapFetchBatch:
        return ImapFetchBatch(uidvalidity="1", highest_uid=302, scanned_headers=2, messages=[m1, m2])

    res = sync_email(tmp_path, fetcher=fake_fetcher, creds_override=_fake_creds())
    assert len(res.queued) == 1
    assert res.skipped_duplicates == 1

    queued_item = res.queued[0]
    assert queued_item.matched_app_id.endswith("smart-fit_asistente-en-proyectos-it")
    assert queued_item.action_url == "https://mx.computrabajo.com/candidate/postulacion/abc"
    assert queued_item.action_label == "Ver mi postulación"
    assert queued_item.gmail_url == "https://mail.google.com/mail/u/0/#all/1a257daeb4dd057d"
    assert queued_item.matched_job_url == "https://mx.computrabajo.com/ofertas/123"
