"""Hybrid email sync engine, persistent review queue, and 1-click apply/dismiss."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from cv_tailor.archive import (
    app_id_for,
    applications_root,
    create_application,
    resolve_application_dir,
    update_status_file,
)
from cv_tailor.config import CvTailorConfig, EmailCredentials, load_config, load_email_credentials
from cv_tailor.email_classifier import (
    classify_email,
    evaluate_status_transition,
    extract_untracked_app_hint,
    match_email_to_applications,
)
from cv_tailor.email_imap import EmailMessageRecord, ImapFetchBatch, fetch_recent_job_emails
from cv_tailor.formatting import Lang
from cv_tailor.schema import (
    ApplicationStatusValue,
    STATUS_LABELS,
    SUBMITTED_STATUSES,
    load_status,
    normalize_status,
)
from cv_tailor.tracker import collect_tracker_rows, sync_tracker

EMAIL_STATE_FILENAME = ".email_state.json"
EMAIL_QUEUE_FILENAME = ".email_queue.json"
MAX_PROCESSED_IDS = 3000
MAX_AUDIT_ENTRIES = 60

SuggestionKind = Literal["status_update", "untracked_application"]
SuggestionState = Literal["pending", "approved", "dismissed"]

EmailFetcher = Callable[..., ImapFetchBatch]


class EmailCandidateOption(BaseModel):
    app_id: str
    company: str
    role: str
    current_status: str
    score: float


class EmailSuggestion(BaseModel):
    """Queued email update or untracked external application awaiting user review."""

    id: str
    kind: SuggestionKind
    state: SuggestionState = "pending"
    created_at: str
    message_id: str
    gmail_id: str = ""
    received_date: str
    sender_name: str
    sender_email: str
    subject: str
    snippet: str
    matched_app_id: str = ""
    current_status: str = ""
    candidates: list[EmailCandidateOption] = Field(default_factory=list)
    ambiguous: bool = False
    suggested_status: ApplicationStatusValue
    suggested_company: str = ""
    suggested_role: str = ""
    suggested_platform: str = ""
    suggested_language: Lang = "en"
    confidence: float = 0.0
    reason: str = ""
    action_url: str = ""
    action_label: str = ""
    gmail_url: str = ""
    matched_job_url: str = ""


class EmailAuditEntry(BaseModel):
    timestamp: str
    action: Literal["auto_applied", "approved", "created_untracked", "dismissed"]
    app_id: str = ""
    company: str = ""
    role: str = ""
    old_status: str = ""
    new_status: str = ""
    subject: str = ""
    gmail_id: str = ""


class EmailSyncState(BaseModel):
    uidvalidity: str = ""
    last_uid: int = 0
    last_sync_at: str = ""
    processed_message_ids: list[str] = Field(default_factory=list)
    recent_audit: list[EmailAuditEntry] = Field(default_factory=list)


@dataclass
class EmailSyncReport:
    scanned_headers: int = 0
    candidate_messages: int = 0
    skipped_duplicates: int = 0
    skipped_noise: int = 0
    skipped_noop_or_downgrade: int = 0
    auto_applied: list[EmailAuditEntry] = field(default_factory=list)
    queued: list[EmailSuggestion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dry_run: bool = False
    drive_synced: bool = False
    last_sync_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned_headers": self.scanned_headers,
            "candidate_messages": self.candidate_messages,
            "skipped_duplicates": self.skipped_duplicates,
            "skipped_noise": self.skipped_noise,
            "skipped_noop_or_downgrade": self.skipped_noop_or_downgrade,
            "auto_applied": [a.model_dump() for a in self.auto_applied],
            "queued": [q.model_dump() for q in self.queued],
            "warnings": self.warnings,
            "dry_run": self.dry_run,
            "drive_synced": self.drive_synced,
            "last_sync_at": self.last_sync_at,
        }


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_email_state(root: Path) -> EmailSyncState:
    path = root / EMAIL_STATE_FILENAME
    if not path.exists():
        return EmailSyncState()
    try:
        return EmailSyncState.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        return EmailSyncState()


def save_email_state(root: Path, state: EmailSyncState) -> None:
    if len(state.processed_message_ids) > MAX_PROCESSED_IDS:
        state.processed_message_ids = state.processed_message_ids[-MAX_PROCESSED_IDS:]
    if len(state.recent_audit) > MAX_AUDIT_ENTRIES:
        state.recent_audit = state.recent_audit[-MAX_AUDIT_ENTRIES:]
    _atomic_write_json(root / EMAIL_STATE_FILENAME, state.model_dump())


def load_email_queue(root: Path) -> list[EmailSuggestion]:
    path = root / EMAIL_QUEUE_FILENAME
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        return [EmailSuggestion.model_validate(item) for item in raw]
    except Exception:
        return []


def save_email_queue(root: Path, items: list[EmailSuggestion]) -> None:
    _atomic_write_json(root / EMAIL_QUEUE_FILENAME, [item.model_dump() for item in items])


def _suggestion_id(message_id: str, kind: str) -> str:
    digest = hashlib.sha256(f"{kind}:{message_id}".encode("utf-8")).hexdigest()
    return digest[:12]


def _build_email_note(
    *,
    status_key: ApplicationStatusValue,
    received_date: str,
    platform: str,
    sender_email: str,
    gmail_id: str,
    subject: str = "",
) -> str:
    label = STATUS_LABELS.get(status_key, status_key)
    source = platform if platform and platform != "Company Site" else sender_email
    id_part = f" (Gmail ID {gmail_id})" if gmail_id else ""
    if status_key in ("interview", "offer", "in_process", "not_selected") and subject:
        short_subj = subject.strip()[:60]
        return f"Email {label} {received_date} via {source}: '{short_subj}'{id_part}"
    return f"Email {label} {received_date} via {source}{id_part}"


def _append_note(existing: str, addition: str) -> str:
    base = (existing or "").strip()
    if not base:
        return addition
    if addition in base:
        return base
    return f"{base} | {addition}"


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _dedup_key(msg: EmailMessageRecord) -> str:
    if msg.message_id:
        return msg.message_id.strip()
    if msg.gmail_id:
        return f"gmail:{msg.gmail_id}"
    return f"uid:{msg.uid}"


def _semantic_queue_key(
    *,
    kind: SuggestionKind,
    target_key: str,
    received_date: str,
    suggested_status: str,
) -> tuple[str, str, str, str]:
    normalized_target = " ".join((target_key or "").lower().split())
    return (kind, normalized_target, received_date, suggested_status)


def _gmail_url(gmail_id: str) -> str:
    return f"https://mail.google.com/mail/u/0/#all/{gmail_id}" if gmail_id else ""


def sync_email(
    project_root: Path,
    *,
    config: CvTailorConfig | None = None,
    days: int | None = None,
    dry_run: bool = False,
    auto_apply: bool = True,
    sync_drive: bool = True,
    fetcher: EmailFetcher | None = None,
    creds_override: EmailCredentials | None = None,
) -> EmailSyncReport:
    """Fetch recent job emails (read-only), auto-apply safe confirmations, and queue the rest."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    report = EmailSyncReport(dry_run=dry_run)

    creds = creds_override or load_email_credentials(cfg)
    if creds is None:
        raise RuntimeError(
            "Email sync is not configured. Run 'cv-tailor email-setup' to configure read-only Gmail IMAP credentials."
        )
    if creds.permission_warning:
        report.warnings.append(creds.permission_warning)

    state = load_email_state(root)
    queue = load_email_queue(root)
    processed_set = set(state.processed_message_ids)
    queued_msg_ids = {item.message_id for item in queue}
    pending_semantic_keys = {
        _semantic_queue_key(
            kind=item.kind,
            target_key=item.matched_app_id or item.suggested_role,
            received_date=item.received_date,
            suggested_status=item.suggested_status,
        )
        for item in queue
        if item.state == "pending"
    }

    rows = collect_tracker_rows(project_root, config=cfg)
    rows_by_id = {r.app_id: r for r in rows}
    tracked_companies = [r.company for r in rows]

    lookback = days if days is not None else cfg.email.lookback_days
    use_last_uid = 0 if days is not None else state.last_uid
    use_uidvalidity = "" if days is not None else state.uidvalidity

    fetch_fn = fetcher or fetch_recent_job_emails
    batch = fetch_fn(
        creds,
        lookback_days=lookback,
        last_uid=use_last_uid,
        last_uidvalidity=use_uidvalidity,
        max_messages=cfg.email.max_messages_per_sync,
        tracked_companies=tracked_companies,
    )

    report.scanned_headers = batch.scanned_headers
    report.candidate_messages = len(batch.messages)

    auto_statuses = {normalize_status(s) for s in cfg.email.auto_apply_statuses}
    min_conf = cfg.email.auto_apply_min_confidence
    now_str = _now_iso()
    any_app_modified = False

    for msg in batch.messages:
        key = _dedup_key(msg)
        if key in processed_set or key in queued_msg_ids:
            report.skipped_duplicates += 1
            continue

        classification = classify_email(msg)
        if classification.is_noise or classification.status is None:
            report.skipped_noise += 1
            if not dry_run:
                processed_set.add(key)
                state.processed_message_ids.append(key)
            continue

        match = match_email_to_applications(msg, rows, detected_platform=classification.platform)

        # Case A: Matched to an existing tracked application
        if match.best is not None:
            best = match.best
            row = rows_by_id[best.app_id]
            transition = evaluate_status_transition(row.status, classification.status)

            if transition in ("noop", "downgrade") and not match.ambiguous:
                report.skipped_noop_or_downgrade += 1
                if not dry_run:
                    processed_set.add(key)
                    state.processed_message_ids.append(key)
                continue

            combined_conf = round((classification.confidence * 0.65) + (best.score * 0.35), 2)
            role_only_match = "role_and_platform_match" in best.reasons
            can_auto_apply = (
                auto_apply
                and not match.ambiguous
                and not role_only_match
                and transition == "forward"
                and classification.status in auto_statuses
                and combined_conf >= min_conf
            )

            if can_auto_apply:
                note_addition = _build_email_note(
                    status_key=classification.status,
                    received_date=msg.received_date,
                    platform=classification.platform,
                    sender_email=msg.sender_email,
                    gmail_id=msg.gmail_id,
                    subject=msg.subject,
                )
                audit = EmailAuditEntry(
                    timestamp=now_str,
                    action="auto_applied",
                    app_id=row.app_id,
                    company=row.company,
                    role=row.role,
                    old_status=row.status,
                    new_status=classification.status,
                    subject=msg.subject,
                    gmail_id=msg.gmail_id,
                )
                report.auto_applied.append(audit)

                if not dry_run:
                    applied_date = row.applied_date or (
                        msg.received_date if classification.status in SUBMITTED_STATUSES else None
                    )
                    update_status_file(
                        row.app_dir,
                        status=classification.status,
                        applied_date=applied_date,
                        notes=_append_note(row.notes, note_addition),
                    )
                    # Update in-memory row so subsequent emails in the same batch see latest status
                    row.status = classification.status
                    row.notes = _append_note(row.notes, note_addition)
                    any_app_modified = True
                    processed_set.add(key)
                    state.processed_message_ids.append(key)
                    state.recent_audit.append(audit)
                continue

            sem_key = _semantic_queue_key(
                kind="status_update",
                target_key=best.app_id,
                received_date=msg.received_date,
                suggested_status=classification.status,
            )
            if sem_key in pending_semantic_keys:
                report.skipped_duplicates += 1
                if not dry_run:
                    processed_set.add(key)
                    state.processed_message_ids.append(key)
                continue

            # Otherwise queue for 1-click user review
            suggestion = EmailSuggestion(
                id=_suggestion_id(key, "status_update"),
                kind="status_update",
                state="pending",
                created_at=now_str,
                message_id=key,
                gmail_id=msg.gmail_id,
                received_date=msg.received_date,
                sender_name=msg.sender_name,
                sender_email=msg.sender_email,
                subject=msg.subject,
                snippet=msg.snippet,
                matched_app_id=best.app_id,
                current_status=row.status,
                candidates=[
                    EmailCandidateOption(
                        app_id=c.app_id,
                        company=c.company,
                        role=c.role,
                        current_status=c.current_status,
                        score=c.score,
                    )
                    for c in match.candidates
                ],
                ambiguous=match.ambiguous,
                suggested_status=classification.status,
                suggested_company=row.company,
                suggested_role=row.role,
                suggested_platform=classification.platform,
                suggested_language=classification.language,
                confidence=combined_conf,
                reason=f"{classification.reason}; match={','.join(best.reasons)}"
                + (" (ambiguous multi-role match)" if match.ambiguous else ""),
                action_url=msg.action_url,
                action_label=msg.action_label,
                gmail_url=_gmail_url(msg.gmail_id),
                matched_job_url=row.job_url,
            )
            report.queued.append(suggestion)
            pending_semantic_keys.add(sem_key)
            if not dry_run:
                queue.append(suggestion)
                queued_msg_ids.add(key)
                processed_set.add(key)
                state.processed_message_ids.append(key)
            continue

        # Case B: Unmatched job email -> surface as suggested Untracked Application
        if classification.status in ("received", "viewed", "in_process", "interview", "offer") and (
            classification.confidence >= 0.78
        ):
            hint = extract_untracked_app_hint(msg, classification)
            sem_key = _semantic_queue_key(
                kind="untracked_application",
                target_key=hint.role,
                received_date=msg.received_date,
                suggested_status=classification.status,
            )
            if sem_key in pending_semantic_keys:
                report.skipped_duplicates += 1
                if not dry_run:
                    processed_set.add(key)
                    state.processed_message_ids.append(key)
                continue

            suggestion = EmailSuggestion(
                id=_suggestion_id(key, "untracked_application"),
                kind="untracked_application",
                state="pending",
                created_at=now_str,
                message_id=key,
                gmail_id=msg.gmail_id,
                received_date=msg.received_date,
                sender_name=msg.sender_name,
                sender_email=msg.sender_email,
                subject=msg.subject,
                snippet=msg.snippet,
                suggested_status=classification.status,
                suggested_company=hint.company,
                suggested_role=hint.role,
                suggested_platform=hint.platform,
                suggested_language=hint.language,
                confidence=classification.confidence,
                reason=f"{classification.reason}; no tracked application matched",
                action_url=msg.action_url,
                action_label=msg.action_label,
                gmail_url=_gmail_url(msg.gmail_id),
            )
            report.queued.append(suggestion)
            pending_semantic_keys.add(sem_key)
            if not dry_run:
                queue.append(suggestion)
                queued_msg_ids.add(key)
                processed_set.add(key)
                state.processed_message_ids.append(key)
        else:
            report.skipped_noise += 1
            if not dry_run:
                processed_set.add(key)
                state.processed_message_ids.append(key)

    report.last_sync_at = now_str

    if not dry_run:
        if batch.uidvalidity:
            state.uidvalidity = batch.uidvalidity
        if batch.highest_uid > state.last_uid or (batch.uidvalidity and batch.uidvalidity != use_uidvalidity):
            state.last_uid = max(batch.highest_uid, state.last_uid if batch.uidvalidity == use_uidvalidity else 0)
        state.last_sync_at = now_str
        save_email_state(root, state)
        save_email_queue(root, queue)

        if any_app_modified:
            sync_res = sync_tracker(
                project_root,
                config=cfg,
                import_edits=False,
                export_drive=sync_drive and cfg.export_enabled and cfg.export_sync_tracker,
            )
            report.drive_synced = sync_res.drive_synced
            report.warnings.extend(sync_res.warnings)

    return report


def approve_suggestion(
    project_root: Path,
    suggestion_id: str,
    *,
    config: CvTailorConfig | None = None,
    app_id: str | None = None,
    status: str | None = None,
    company: str | None = None,
    role: str | None = None,
    platform: str | None = None,
    language: Lang | None = None,
    notes: str | None = None,
    sync_drive: bool = True,
) -> tuple[EmailSuggestion, str, bool]:
    """Approve a pending email suggestion (status update or new untracked application)."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    queue = load_email_queue(root)
    state = load_email_state(root)

    target: EmailSuggestion | None = None
    for item in queue:
        if item.id == suggestion_id:
            target = item
            break
    if target is None:
        raise FileNotFoundError(f"Email suggestion not found: '{suggestion_id}'")
    if target.state != "pending":
        raise ValueError(f"Email suggestion '{suggestion_id}' is already {target.state}.")

    resolved_status = normalize_status(status) if status else target.suggested_status
    note_addition = notes or _build_email_note(
        status_key=resolved_status,
        received_date=target.received_date,
        platform=platform or target.suggested_platform,
        sender_email=target.sender_email,
        gmail_id=target.gmail_id,
        subject=target.subject,
    )
    now_str = _now_iso()

    if target.kind == "status_update":
        chosen_app_ref = (app_id or target.matched_app_id).strip()
        if not chosen_app_ref:
            raise ValueError("An application ID is required to approve this status update.")
        app_dir = resolve_application_dir(project_root, chosen_app_ref, config=cfg)
        current = load_status(app_dir / "status.yaml")
        applied_date = current.applied_date or (
            target.received_date if resolved_status in SUBMITTED_STATUSES else None
        )
        updated = update_status_file(
            app_dir,
            status=resolved_status,
            applied_date=applied_date,
            notes=_append_note(current.notes, note_addition),
        )
        resolved_app_id = app_id_for(root, app_dir)
        audit = EmailAuditEntry(
            timestamp=now_str,
            action="approved",
            app_id=resolved_app_id,
            company=updated.company,
            role=updated.role_title,
            old_status=current.status,
            new_status=updated.status,
            subject=target.subject,
            gmail_id=target.gmail_id,
        )
    else:
        chosen_company = (company or target.suggested_company).strip()
        chosen_role = (role or target.suggested_role).strip()
        if not chosen_company or not chosen_role:
            raise ValueError("Both company and role are required to create an untracked application.")
        chosen_lang: Lang = language or target.suggested_language
        chosen_platform = (platform or target.suggested_platform).strip()
        app_dir = create_application(
            project_root,
            company=chosen_company,
            role=chosen_role,
            language=chosen_lang,
            jd_text=f"External application detected from email:\n\nSubject: {target.subject}\n\n{target.snippet}",
            app_date=target.received_date,
            platform=chosen_platform,
            config=cfg,
        )
        updated = update_status_file(
            app_dir,
            status=resolved_status,
            applied_date=target.received_date if resolved_status in SUBMITTED_STATUSES else None,
            platform=chosen_platform,
            notes=note_addition,
        )
        resolved_app_id = app_id_for(root, app_dir)
        audit = EmailAuditEntry(
            timestamp=now_str,
            action="created_untracked",
            app_id=resolved_app_id,
            company=updated.company,
            role=updated.role_title,
            old_status="",
            new_status=updated.status,
            subject=target.subject,
            gmail_id=target.gmail_id,
        )

    target.state = "approved"
    state.recent_audit.append(audit)
    save_email_queue(root, queue)
    save_email_state(root, state)

    sync_res = sync_tracker(
        project_root,
        config=cfg,
        import_edits=False,
        export_drive=sync_drive and cfg.export_enabled and cfg.export_sync_tracker,
    )
    return target, resolved_app_id, sync_res.drive_synced


def dismiss_suggestion(
    project_root: Path,
    suggestion_id: str,
    *,
    config: CvTailorConfig | None = None,
) -> EmailSuggestion:
    """Dismiss a pending email suggestion so it won't be re-queued."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    queue = load_email_queue(root)
    state = load_email_state(root)

    target: EmailSuggestion | None = None
    for item in queue:
        if item.id == suggestion_id:
            target = item
            break
    if target is None:
        raise FileNotFoundError(f"Email suggestion not found: '{suggestion_id}'")

    target.state = "dismissed"
    state.recent_audit.append(
        EmailAuditEntry(
            timestamp=_now_iso(),
            action="dismissed",
            app_id=target.matched_app_id,
            company=target.suggested_company,
            role=target.suggested_role,
            old_status=target.current_status,
            new_status=target.suggested_status,
            subject=target.subject,
            gmail_id=target.gmail_id,
        )
    )
    save_email_queue(root, queue)
    save_email_state(root, state)
    return target


def get_email_dashboard_summary(
    project_root: Path,
    *,
    config: CvTailorConfig | None = None,
) -> dict[str, Any]:
    """Build JSON payload describing email sync configuration, pending queue, and recent audit."""
    cfg = config or load_config(project_root)
    root = applications_root(project_root, cfg)
    creds = load_email_credentials(cfg)
    state = load_email_state(root)
    queue = load_email_queue(root)
    pending = [item.model_dump() for item in queue if item.state == "pending"]

    return {
        "enabled": cfg.email.enabled,
        "configured": creds is not None,
        "email": creds.email if creds else "",
        "mailbox": creds.mailbox if creds else cfg.email.mailbox,
        "readonly": True,
        "last_sync_at": state.last_sync_at,
        "pending_count": len(pending),
        "pending_items": pending,
        "recent_audit": [entry.model_dump() for entry in reversed(state.recent_audit[-10:])],
    }
