"""Local interactive HTTP dashboard server for cv-tailor."""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import re
import secrets
import urllib.parse
from datetime import date
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from cv_tailor.archive import (
    applications_root,
    export_all_to_drive,
    resolve_application_dir,
    update_status_file,
)
from cv_tailor.config import (
    AgentConfig,
    check_export_mount,
    load_config,
    load_email_credentials,
    save_agent_config,
)
from cv_tailor.email_sync import (
    approve_suggestion,
    dismiss_suggestion,
    get_email_dashboard_summary,
    sync_email,
)
from cv_tailor.job_hunt import (
    JOB_HUNT_PLATFORMS,
    build_apply_prompt,
    build_blocker_resume_prompt,
    build_job_hunt_prompt,
    launch_agent_session,
    make_scan_session_title,
    resolve_agent,
)
from cv_tailor.markdown_render import render_markdown_html
from cv_tailor.scan_state import (
    add_custom_title,
    add_scan_blocker,
    clear_scan_results,
    continue_scan_blocker,
    get_scan_dashboard_payload,
    load_scan_state,
    remove_custom_title,
    resolve_scan_blocker,
    select_jobs_for_apply,
    start_scan_run,
    update_scan_job_state,
    upsert_scan_results,
)
from cv_tailor.schema import STATUS_LABELS, STATUS_ORDER, SUBMITTED_STATUSES
from cv_tailor.tracker import TrackerRow, collect_tracker_rows, sync_tracker

TEMPLATE_PATH = Path(__file__).parent / "templates" / "dashboard.html"
MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024
_LOCAL_HOSTS: set[str] = {"127.0.0.1", "localhost", "::1"}
_CSRF_HEADER = "X-CV-Tailor-Token"


def _package_code_fingerprint() -> str:
    """Compute a fingerprint of Python modules in cv_tailor so stale servers can be detected."""
    h = hashlib.sha1()
    for py_path in sorted(Path(__file__).parent.glob("*.py")):
        try:
            st = py_path.stat()
            h.update(f"{py_path.name}:{st.st_mtime_ns}:{st.st_size};".encode("utf-8"))
        except OSError:
            continue
    return h.hexdigest()[:12]


_BOOT_FINGERPRINT = _package_code_fingerprint()

JOB_BOARD_SOURCES: set[str] = {
    "indeed",
    "linkedin",
    "computrabajo",
    "occmundial",
    "portal del empleo",
    "pandape",
    "glassdoor",
    "get on board",
    "wellfound",
    "bumeran",
    "ziprecruiter",
}


def _platform_group(platform: str) -> str:
    """Keep recognized job boards distinct and bundle direct company portals into 'Company Website'."""
    raw = (platform or "").strip()
    if not raw:
        return "Other"
    if raw.lower() in JOB_BOARD_SOURCES:
        return raw
    return "Company Website"


def _days_since(iso_str: str) -> int | None:
    if not iso_str:
        return None
    try:
        return (date.today() - date.fromisoformat(iso_str)).days
    except ValueError:
        return None


def _build_analytics(rows: list[TrackerRow], status_counts: dict[str, int]) -> dict[str, Any]:
    """Compute funnel stages, platform breakdown, activity timeline, and fit/language splits."""
    total = len(rows)

    def _pct(val: int) -> float:
        return round((val / total) * 100, 1) if total else 0.0

    # Strictly non-increasing funnel stages (including terminal outcomes that progressed past applied)
    submitted_statuses = [
        "sent",
        "received",
        "viewed",
        "in_process",
        "interview",
        "offer",
        "accepted",
        "not_selected",
        "ghosted",
    ]
    confirmed_statuses = ["received", "viewed", "in_process", "interview", "offer", "accepted"]
    active_statuses = ["in_process", "interview", "offer", "accepted"]
    interview_statuses = ["interview", "offer", "accepted"]
    offer_statuses = ["offer", "accepted"]

    submitted_cnt = sum(status_counts.get(s, 0) for s in submitted_statuses)
    confirmed_cnt = sum(status_counts.get(s, 0) for s in confirmed_statuses)
    active_cnt = sum(status_counts.get(s, 0) for s in active_statuses)
    interview_cnt = sum(status_counts.get(s, 0) for s in interview_statuses)
    offer_cnt = sum(status_counts.get(s, 0) for s in offer_statuses)

    funnel = [
        {"key": "all", "label": "Total Tracked", "count": total, "pct": _pct(total), "statuses": []},
        {
            "key": "submitted",
            "label": "Applied / Sent",
            "count": submitted_cnt,
            "pct": _pct(submitted_cnt),
            "statuses": submitted_statuses,
        },
        {
            "key": "confirmed",
            "label": "Confirmed / Viewed",
            "count": confirmed_cnt,
            "pct": _pct(confirmed_cnt),
            "statuses": confirmed_statuses,
        },
        {
            "key": "active",
            "label": "In Process+",
            "count": active_cnt,
            "pct": _pct(active_cnt),
            "statuses": active_statuses,
        },
        {
            "key": "interview",
            "label": "Interview+",
            "count": interview_cnt,
            "pct": _pct(interview_cnt),
            "statuses": interview_statuses,
        },
        {
            "key": "offer",
            "label": "Offer / Accepted",
            "count": offer_cnt,
            "pct": _pct(offer_cnt),
            "statuses": offer_statuses,
        },
    ]

    outcomes = {
        "not_selected": status_counts.get("not_selected", 0),
        "ghosted": status_counts.get("ghosted", 0),
        "withdrawn": status_counts.get("withdrawn", 0),
        "ready": status_counts.get("ready", 0),
        "draft": status_counts.get("draft", 0),
    }

    # Platform breakdown (direct company portals bundled under "Company Website")
    plat_counts: dict[str, int] = {}
    direct_companies: dict[str, dict[str, Any]] = {}
    date_counts: dict[str, int] = {}
    lang_counts: dict[str, int] = {"en": 0, "es": 0}
    fit_buckets: dict[str, int] = {"high": 0, "mid": 0, "low": 0, "unscored": 0}

    for r in rows:
        group = _platform_group(r.platform)
        plat_counts[group] = plat_counts.get(group, 0) + 1
        if group == "Company Website":
            entry = direct_companies.setdefault(r.company, {"count": 0, "platforms": set()})
            entry["count"] += 1
            if r.platform:
                entry["platforms"].add(r.platform)

        anchor = r.applied_date or r.date
        if anchor:
            date_counts[anchor] = date_counts.get(anchor, 0) + 1

        if r.language in lang_counts:
            lang_counts[r.language] += 1

        if r.fit_pct is None:
            fit_buckets["unscored"] += 1
        elif r.fit_pct >= 80:
            fit_buckets["high"] += 1
        elif r.fit_pct >= 70:
            fit_buckets["mid"] += 1
        else:
            fit_buckets["low"] += 1

    company_web_details = [
        {
            "company": comp,
            "count": info["count"],
            "platform": ", ".join(sorted(info["platforms"])),
        }
        for comp, info in sorted(direct_companies.items(), key=lambda kv: (-kv[1]["count"], kv[0].lower()))
    ]

    by_platform = [
        {
            "platform": p,
            "count": cnt,
            "pct": _pct(cnt),
            "is_group": p == "Company Website",
            "companies": company_web_details if p == "Company Website" else [],
        }
        for p, cnt in sorted(plat_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    ]

    sorted_dates = sorted(date_counts.items())
    if len(sorted_dates) > 12:
        # Bucket into ISO weeks when spanning more than 12 distinct active dates
        week_counts: dict[str, int] = {}
        for d_str, cnt in sorted_dates:
            try:
                iso_y, iso_w, _ = date.fromisoformat(d_str).isocalendar()
                w_lbl = f"{iso_y}-W{iso_w:02d}"
            except ValueError:
                w_lbl = d_str[:7]
            week_counts[w_lbl] = week_counts.get(w_lbl, 0) + cnt
        by_date = [{"label": lbl, "count": cnt} for lbl, cnt in sorted(week_counts.items())[-10:]]
    else:
        by_date = [{"label": d_str[5:] if len(d_str) == 10 else d_str, "count": cnt} for d_str, cnt in sorted_dates[-10:]]

    return {
        "funnel": funnel,
        "outcomes": outcomes,
        "by_platform": by_platform,
        "by_date": by_date,
        "by_language": lang_counts,
        "by_fit": fit_buckets,
    }


def build_dashboard_payload(project_root: Path) -> dict[str, Any]:
    """Assemble full dashboard state JSON (applications, KPI summary, Drive mount status)."""
    cfg = load_config(project_root)
    if cfg.export_dir.strip():
        export_dir: Path | None = cfg.resolve_export_dir()
        drive_ok, drive_msg = check_export_mount(export_dir)
    else:
        export_dir = None
        drive_ok = False
        drive_msg = "Export directory not configured"
    rows = collect_tracker_rows(project_root, config=cfg)

    items: list[dict[str, Any]] = []
    fit_values: list[int] = []
    status_counts: dict[str, int] = {s: 0 for s in STATUS_ORDER}
    followup_count = 0

    for r in rows:
        status_counts[r.status] = status_counts.get(r.status, 0) + 1
        if r.fit_pct is not None:
            fit_values.append(r.fit_pct)

        anchor_date = r.applied_date or r.date
        age_days = _days_since(anchor_date)
        needs_followup = r.status == "sent" and age_days is not None and age_days >= 14
        if needs_followup:
            followup_count += 1

        items.append(
            {
                "id": r.app_id,
                "date": r.date,
                "month": r.month,
                "applied_date": r.applied_date,
                "updated_at": r.updated_at,
                "company": r.company,
                "role": r.role,
                "language": r.language,
                "doc_label": r.doc_label,
                "status": r.status,
                "status_label": r.status_label,
                "fit_pct": r.fit_pct,
                "fit_label": r.fit_label,
                "platform": r.platform,
                "platform_group": _platform_group(r.platform),
                "work_mode": r.work_mode,
                "location": r.location,
                "salary": r.salary,
                "cv_pdf": r.cv_pdf,
                "cv_docx": r.cv_docx,
                "cl_pdf": r.cl_pdf,
                "cl_docx": r.cl_docx,
                "report_md": r.report_md,
                "has_jd": (r.app_dir / "job_description.md").exists(),
                "job_url": r.job_url,
                "notes": r.notes,
                "needs_followup": needs_followup,
                "days_since": age_days,
                "drive_dir": str(export_dir / r.app_id) if export_dir else "",
            }
        )

    submitted = sum(status_counts.get(s, 0) for s in SUBMITTED_STATUSES)
    responded = sum(
        status_counts.get(s, 0)
        for s in ("viewed", "in_process", "interview", "offer", "accepted")
    )
    avg_fit = round(sum(fit_values) / len(fit_values), 1) if fit_values else None

    return {
        "applications": items,
        "statuses": [{"key": s, "label": STATUS_LABELS[s]} for s in STATUS_ORDER],
        "drive": {
            "enabled": cfg.export_enabled,
            "mounted": drive_ok,
            "message": drive_msg,
            "export_dir": str(export_dir) if export_dir else "",
        },
        "email": get_email_dashboard_summary(project_root, config=cfg),
        "analytics": _build_analytics(rows, status_counts),
        "job_hunt_platforms": JOB_HUNT_PLATFORMS,
        "agent": resolve_agent(cfg.agent),
        "scan": get_scan_dashboard_payload(project_root, config=cfg),
        "summary": {
            "total": len(items),
            "ready": status_counts.get("ready", 0),
            "submitted": submitted,
            "interviews": status_counts.get("interview", 0),
            "offers": status_counts.get("offer", 0) + status_counts.get("accepted", 0),
            "response_rate_pct": round((responded / submitted) * 100, 1) if submitted else 0.0,
            "avg_fit_pct": avg_fit,
            "needs_followup": followup_count,
            "by_status": status_counts,
        },
    }


def _parse_host_only(host_header: str) -> str:
    raw = (host_header or "").strip()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end].lower() if end != -1 else raw.lower()
    if ":" in raw:
        return raw.rsplit(":", 1)[0].lower()
    return raw.lower()


def _is_local_host(host_header: str) -> bool:
    return _parse_host_only(host_header) in _LOCAL_HOSTS


def _sanitize_disposition_filename(name: str) -> str:
    cleaned = re.sub(r'["\r\n\\]', "_", name).strip()
    return cleaned or "download"


class DashboardHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the cv-tailor dashboard and JSON API."""

    def __init__(self, *args: Any, project_root: Path, **kwargs: Any) -> None:
        self.project_root = project_root
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _server_csrf_token(self) -> str:
        return str(getattr(self.server, "csrf_token", ""))

    def _validate_request_security(self, *, require_csrf: bool) -> bool:
        host_hdr = self.headers.get("Host", "")
        if not _is_local_host(host_hdr):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header"})
            return False

        origin = self.headers.get("Origin", "").strip()
        if origin:
            parsed_origin = urllib.parse.urlparse(origin)
            origin_host = (parsed_origin.hostname or "").lower()
            server_port = self.server.server_address[1]
            if (
                parsed_origin.scheme not in ("http", "https")
                or origin_host not in _LOCAL_HOSTS
                or (parsed_origin.port is not None and parsed_origin.port != server_port)
            ):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cross-origin request blocked"})
                return False

        if require_csrf:
            fetch_site = self.headers.get("Sec-Fetch-Site", "").strip().lower()
            if fetch_site and fetch_site not in ("same-origin", "none"):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cross-site request blocked"})
                return False

            expected = self._server_csrf_token()
            provided = self.headers.get(_CSRF_HEADER, "")
            if not expected or not hmac.compare_digest(provided, expected):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Missing or invalid CSRF token"})
                return False

            raw_len = self.headers.get("Content-Length", "0").strip()
            try:
                content_len = int(raw_len) if raw_len else 0
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length header"})
                return False
            if content_len < 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length header"})
                return False
            if content_len > MAX_REQUEST_BODY_BYTES:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Request body too large"})
                return False
            if content_len > 0:
                ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Content-Type must be application/json"})
                    return False

        return True

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_text: str) -> None:
        body = html_text.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if not self._validate_request_security(require_csrf=False):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)

        if path == "/" or path == "/index.html":
            rendered = TEMPLATE_PATH.read_text(encoding="utf-8").replace(
                "{{CSRF_TOKEN}}", self._server_csrf_token()
            )
            self._send_html(rendered)
            return

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path == "/api/version":
            current_fp = _package_code_fingerprint()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "scan_api": True,
                    "boot_fingerprint": _BOOT_FINGERPRINT,
                    "current_fingerprint": current_fp,
                    "stale": current_fp != _BOOT_FINGERPRINT,
                },
            )
            return

        if path == "/api/applications":
            self._send_json(HTTPStatus.OK, build_dashboard_payload(self.project_root))
            return

        if path == "/api/scan":
            self._send_json(HTTPStatus.OK, get_scan_dashboard_payload(self.project_root))
            return

        if path.startswith("/api/applications/") and (path.endswith("/doc/report") or path.endswith("/doc/jd")):
            parts = path[len("/api/applications/") :].rsplit("/doc/", 1)
            app_id, doc_kind = parts[0], parts[1]
            try:
                cfg = load_config(self.project_root)
                app_dir = resolve_application_dir(self.project_root, app_id, config=cfg)
            except (FileNotFoundError, ValueError) as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            target = app_dir / ("report.md" if doc_kind == "report" else "job_description.md")
            if not target.exists():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"{target.name} not found"})
                return
            raw_content = target.read_text(encoding="utf-8")
            self._send_json(
                HTTPStatus.OK,
                {
                    "title": f"{app_id} — {target.name}",
                    "kind": doc_kind,
                    "content": raw_content,
                    "html": render_markdown_html(raw_content),
                },
            )
            return

        if path.startswith("/files/"):
            rel_str = path[len("/files/") :]
            cfg = load_config(self.project_root)
            root = applications_root(self.project_root, cfg).resolve()
            try:
                candidate = (root / rel_str).resolve()
            except OSError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid file path"})
                return

            if not candidate.is_relative_to(root):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Access denied outside applications directory"})
                return
            if not candidate.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found"})
                return

            ctype, _ = mimetypes.guess_type(str(candidate))
            content_type = ctype or "application/octet-stream"
            data = candidate.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if candidate.suffix.lower() == ".pdf":
                safe_name = _sanitize_disposition_filename(candidate.name)
                self.send_header("Content-Disposition", f'inline; filename="{safe_name}"')
            self.end_headers()
            self.wfile.write(data)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})

    def do_PATCH(self) -> None:  # noqa: N802
        if not self._validate_request_security(require_csrf=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        if not path.startswith("/api/applications/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown route"})
            return

        app_id = path[len("/api/applications/") :]
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
            return

        cfg = load_config(self.project_root)
        try:
            app_dir = resolve_application_dir(self.project_root, app_id, config=cfg)
            update_status_file(
                app_dir,
                status=body.get("status"),
                applied_date=body.get("applied_date"),
                doc_label=body.get("doc_label"),
                salary=body.get("salary"),
                work_mode=body.get("work_mode"),
                location=body.get("location"),
                notes=body.get("notes"),
            )
            sync_res = sync_tracker(
                self.project_root,
                config=cfg,
                import_edits=False,
                export_drive=cfg.export_enabled and cfg.export_sync_tracker,
            )
        except (FileNotFoundError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        payload = build_dashboard_payload(self.project_root)
        payload["drive_synced"] = sync_res.drive_synced
        payload["warnings"] = sync_res.warnings
        self._send_json(HTTPStatus.OK, payload)

    def _read_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length", "0").strip()
        try:
            length = int(raw_len) if raw_len else 0
        except ValueError:
            return None
        if length < 0 or length > MAX_REQUEST_BODY_BYTES:
            return None
        if length == 0:
            return {}
        try:
            parsed = json.loads(self.rfile.read(length).decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None

    def _merged_custom_titles(self, body: dict[str, Any]) -> list[str]:
        saved = load_scan_state(self.project_root).custom_titles
        raw = body.get("custom_titles")
        extra: list[str] = []
        if isinstance(raw, str):
            extra = [t.strip() for t in raw.replace("\n", ",").split(",") if t.strip()]
        elif isinstance(raw, list):
            extra = [str(t).strip() for t in raw if str(t).strip()]
        merged: list[str] = []
        seen: set[str] = set()
        for t in [*saved, *extra]:
            k = t.lower()
            if k not in seen:
                seen.add(k)
                merged.append(t)
        return merged

    def do_POST(self) -> None:  # noqa: N802
        if not self._validate_request_security(require_csrf=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path == "/api/agent/config":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            cfg = load_config(self.project_root)
            try:
                cmd_raw = body.get("command")
                if isinstance(cmd_raw, str):
                    import shlex

                    cmd_list = shlex.split(cmd_raw) if cmd_raw.strip() else []
                elif isinstance(cmd_raw, list):
                    cmd_list = [str(x) for x in cmd_raw if str(x).strip()]
                else:
                    cmd_list = list(cfg.agent.command)

                resume_raw = body.get("resume_command")
                if isinstance(resume_raw, str):
                    import shlex

                    resume_list = shlex.split(resume_raw) if resume_raw.strip() else []
                elif isinstance(resume_raw, list):
                    resume_list = [str(x) for x in resume_raw if str(x).strip()]
                else:
                    resume_list = list(cfg.agent.resume_command)

                cont_raw = body.get("continue_command")
                if isinstance(cont_raw, str):
                    import shlex

                    cont_list = shlex.split(cont_raw) if cont_raw.strip() else []
                elif isinstance(cont_raw, list):
                    cont_list = [str(x) for x in cont_raw if str(x).strip()]
                else:
                    cont_list = list(cfg.agent.continue_command)

                new_agent = AgentConfig.model_validate(
                    {
                        "preset": str(body.get("preset") or cfg.agent.preset),
                        "name": str(body.get("name") if "name" in body else cfg.agent.name).strip(),
                        "command": cmd_list,
                        "resume_command": resume_list,
                        "continue_command": cont_list,
                        "terminal": str(body.get("terminal") or cfg.agent.terminal).strip() or "auto",
                        "browser_tool": str(body.get("browser_tool") or cfg.agent.browser_tool),
                    }
                )
                save_agent_config(self.project_root / "cv-tailor.toml", new_agent)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            resolved = resolve_agent(new_agent)
            self._send_json(
                HTTPStatus.OK,
                {
                    "message": f"Saved agent config: {resolved['name']} ({resolved['preset']})",
                    "agent": resolved,
                    "state": build_dashboard_payload(self.project_root),
                },
            )
            return

        if path == "/api/sync-drive":
            cfg = load_config(self.project_root)
            results = export_all_to_drive(self.project_root, config=cfg, dry_run=False)
            sync_res = sync_tracker(self.project_root, config=cfg, import_edits=False, export_drive=True)
            copied = sum(len(r.exported_files) for r in results)
            self._send_json(
                HTTPStatus.OK,
                {
                    "copied_files": copied,
                    "drive_synced": sync_res.drive_synced,
                    "message": sync_res.drive_message,
                    "warnings": sync_res.warnings,
                    "state": build_dashboard_payload(self.project_root),
                },
            )
            return

        if path == "/api/email/sync":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            cfg = load_config(self.project_root)
            # Pick up any external Calc/CSV edits before syncing emails
            sync_tracker(self.project_root, config=cfg, import_edits=True, export_drive=False)

            if load_email_credentials(cfg) is None:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "skipped": True,
                        "message": "Email sync not configured — run 'cv-tailor email-setup'",
                        "state": build_dashboard_payload(self.project_root),
                    },
                )
                return

            days = body.get("days")
            try:
                report = sync_email(
                    self.project_root,
                    config=cfg,
                    days=int(days) if days is not None else None,
                    dry_run=False,
                    auto_apply=True,
                )
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            msg = (
                f"Email synced (read-only): {len(report.auto_applied)} auto-applied, "
                f"{len(report.queued)} pending review"
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "skipped": False,
                    "message": msg,
                    "report": report.to_dict(),
                    "state": build_dashboard_payload(self.project_root),
                },
            )
            return

        if path.startswith("/api/email/queue/") and path.endswith("/approve"):
            item_id = path[len("/api/email/queue/") : -len("/approve")].strip("/")
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            try:
                item, resolved_app_id, drive_synced = approve_suggestion(
                    self.project_root,
                    item_id,
                    app_id=body.get("app_id"),
                    status=body.get("status"),
                    company=body.get("company"),
                    role=body.get("role"),
                    platform=body.get("platform"),
                    language=body.get("language"),
                )
            except (FileNotFoundError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            action_lbl = "Added untracked app" if item.kind == "untracked_application" else "Updated"
            self._send_json(
                HTTPStatus.OK,
                {
                    "message": f"{action_lbl}: {resolved_app_id}" + (" + Drive synced" if drive_synced else ""),
                    "app_id": resolved_app_id,
                    "drive_synced": drive_synced,
                    "state": build_dashboard_payload(self.project_root),
                },
            )
            return

        if path.startswith("/api/email/queue/") and path.endswith("/dismiss"):
            item_id = path[len("/api/email/queue/") : -len("/dismiss")].strip("/")
            try:
                dismiss_suggestion(self.project_root, item_id)
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "message": "Dismissed email suggestion",
                    "state": build_dashboard_payload(self.project_root),
                },
            )
            return

        if path == "/api/job-hunt/prompt":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            cfg = load_config(self.project_root)
            resolved = resolve_agent(cfg.agent)
            try:
                platforms = body.get("platforms") or []
                custom_urls = body.get("custom_urls") or ""
                titles = self._merged_custom_titles(body)
                session_title = make_scan_session_title(platforms, custom_urls=custom_urls)
                prompt = build_job_hunt_prompt(
                    platform_ids=platforms,
                    custom_urls=custom_urls,
                    role_focus=str(body.get("role_focus") or "all"),
                    recency=str(body.get("recency") or "week"),
                    mode=str(body.get("mode") or "shortlist"),
                    extra_notes=str(body.get("extra_notes") or ""),
                    custom_titles=titles,
                    browser_tool=resolved["browser_tool"],
                    session_title=session_title,
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"prompt": prompt, "session_title": session_title})
            return

        if path == "/api/job-hunt/launch":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            prompt = ""
            cfg = load_config(self.project_root)
            resolved = resolve_agent(cfg.agent)
            try:
                platforms = body.get("platforms") or []
                custom_urls = body.get("custom_urls") or ""
                role_focus = str(body.get("role_focus") or "all")
                recency = str(body.get("recency") or "week")
                mode = str(body.get("mode") or "shortlist")
                titles = self._merged_custom_titles(body)
                session_title = make_scan_session_title(platforms, custom_urls=custom_urls)
                prompt = build_job_hunt_prompt(
                    platform_ids=platforms,
                    custom_urls=custom_urls,
                    role_focus=role_focus,
                    recency=recency,
                    mode=mode,
                    extra_notes=str(body.get("extra_notes") or ""),
                    custom_titles=titles,
                    browser_tool=resolved["browser_tool"],
                    session_title=session_title,
                )
                result = launch_agent_session(
                    self.project_root,
                    prompt,
                    agent_config=cfg.agent,
                    session_title=session_title,
                    continue_session=False,
                )
                start_scan_run(
                    self.project_root,
                    platforms=platforms,
                    role_focus=role_focus,
                    recency=recency,
                    mode=mode,
                    custom_titles=titles,
                    session_id=str(result.get("session_id") or ""),
                    session_agent=str(result.get("agent_preset") or resolved["preset"]),
                    session_title=session_title,
                )
            except (ValueError, FileNotFoundError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "prompt": prompt})
                return
            if not result.get("launched"):
                msg = "Agent set to Copy Prompt — scan prompt ready to paste!"
            else:
                msg = f"{result['agent_name']} job scan launched in {result['terminal']}!"
            self._send_json(
                HTTPStatus.OK,
                {
                    **result,
                    "message": msg,
                    "scan": get_scan_dashboard_payload(self.project_root),
                },
            )
            return

        if path == "/api/scan/results":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            jobs_data = body.get("jobs")
            if not isinstance(jobs_data, list):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "'jobs' must be a list"})
                return
            try:
                upsert_scan_results(
                    self.project_root,
                    jobs_data,
                    replace=bool(body.get("replace", True)),
                    scan_id=str(body.get("scan_id") or ""),
                    summary_note=str(body.get("summary_note") or ""),
                    status=str(body.get("status") or "ready"),  # type: ignore[arg-type]
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"scan": get_scan_dashboard_payload(self.project_root)})
            return

        if path.startswith("/api/scan/jobs/") and path.endswith("/state"):
            job_id = path[len("/api/scan/jobs/") : -len("/state")].strip("/")
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            try:
                job, _ = update_scan_job_state(
                    self.project_root,
                    job_id,
                    state=body.get("state"),
                    app_id=body.get("app_id"),
                    doubts=body.get("doubts"),
                    bucket=body.get("bucket"),
                )
            except (FileNotFoundError, ValueError) as exc:
                code = HTTPStatus.NOT_FOUND if isinstance(exc, FileNotFoundError) else HTTPStatus.BAD_REQUEST
                self._send_json(code, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "job": job.model_dump(mode="json"),
                    "scan": get_scan_dashboard_payload(self.project_root),
                },
            )
            return

        if path == "/api/scan/apply":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            dry_run = bool(body.get("dry_run", False))
            extra_notes = str(body.get("extra_notes") or "")
            job_ids = body.get("job_ids") or []
            scope = str(body.get("scope") or "selected")
            cfg = load_config(self.project_root)
            resolved = resolve_agent(cfg.agent)
            scan_state = load_scan_state(self.project_root)
            prompt = ""
            try:
                chosen, _ = select_jobs_for_apply(
                    self.project_root,
                    job_ids=job_ids,
                    scope=scope,
                    mutate=not dry_run,
                )
                prompt = build_apply_prompt(
                    [j.model_dump(mode="json") for j in chosen],
                    extra_notes=extra_notes,
                    browser_tool=resolved["browser_tool"],
                )
                if dry_run:
                    self._send_json(HTTPStatus.OK, {"prompt": prompt, "count": len(chosen)})
                    return
                result = launch_agent_session(
                    self.project_root,
                    prompt,
                    agent_config=cfg.agent,
                    session_id=scan_state.active_scan.session_id,
                    session_title=scan_state.active_scan.session_title,
                    continue_session=True,
                )
            except (ValueError, FileNotFoundError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "prompt": prompt})
                return
            if not result.get("launched"):
                msg = f"Apply prompt ready to copy for {len(chosen)} job(s)!"
            elif result.get("mode") == "resumed_session":
                msg = f"Resumed {result['agent_name']} scan session to apply to {len(chosen)} job(s)!"
            elif result.get("mode") == "continued_latest":
                msg = f"Continued {result['agent_name']} session to apply to {len(chosen)} job(s)!"
            else:
                msg = f"Launched {result['agent_name']} to apply to {len(chosen)} job(s)!"
            self._send_json(
                HTTPStatus.OK,
                {
                    **result,
                    "applied_count": len(chosen),
                    "message": msg,
                    "scan": get_scan_dashboard_payload(self.project_root),
                },
            )
            return

        if path == "/api/scan/titles":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            try:
                add_custom_title(self.project_root, str(body.get("title") or ""))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"scan": get_scan_dashboard_payload(self.project_root)})
            return

        if path == "/api/scan/titles/remove":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            remove_custom_title(self.project_root, str(body.get("title") or ""))
            self._send_json(HTTPStatus.OK, {"scan": get_scan_dashboard_payload(self.project_root)})
            return

        if path == "/api/scan/blockers":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            try:
                blk, _ = add_scan_blocker(
                    self.project_root,
                    kind=str(body.get("kind") or "login"),  # type: ignore[arg-type]
                    title=str(body.get("title") or ""),
                    message=str(body.get("message") or ""),
                    url=str(body.get("url") or ""),
                    company=str(body.get("company") or ""),
                    role=str(body.get("role") or ""),
                    platform=str(body.get("platform") or ""),
                    job_id=str(body.get("job_id") or ""),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "blocker": blk.model_dump(mode="json"),
                    "scan": get_scan_dashboard_payload(self.project_root),
                },
            )
            return

        if path.startswith("/api/scan/blockers/") and path.endswith("/continue"):
            blk_id = path[len("/api/scan/blockers/") : -len("/continue")].strip("/")
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            try:
                blk, waiter_alive, state = continue_scan_blocker(
                    self.project_root,
                    blk_id,
                    user_note=str(body.get("user_note") or ""),
                )
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            scan_payload = get_scan_dashboard_payload(self.project_root)
            if waiter_alive:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "resumed": True,
                        "mode": "signaled_waiter",
                        "message": "Signaled active Antigravity session to continue!",
                        "scan": scan_payload,
                    },
                )
                return

            cfg = load_config(self.project_root)
            resolved = resolve_agent(cfg.agent)
            linked_job = next(
                (j.model_dump(mode="json") for j in state.jobs if blk.job_id and j.id == blk.job_id),
                None,
            )
            prompt = build_blocker_resume_prompt(
                blk.model_dump(mode="json"),
                linked_job,
                browser_tool=resolved["browser_tool"],
            )
            try:
                launch_res = launch_agent_session(
                    self.project_root,
                    prompt,
                    agent_config=cfg.agent,
                    session_id=state.active_scan.session_id,
                    session_title=state.active_scan.session_title,
                    continue_session=True,
                )
            except (FileNotFoundError, OSError) as exc:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "resumed": True,
                        "mode": "prompt_fallback",
                        "launched": False,
                        "prompt": prompt,
                        "error": str(exc),
                        "message": f"Pit-stop resumed; copy prompt to continue in {resolved['name']}.",
                        "scan": scan_payload,
                    },
                )
                return

            if not launch_res.get("launched"):
                self._send_json(
                    HTTPStatus.OK,
                    {
                        **launch_res,
                        "resumed": True,
                        "mode": "prompt_fallback",
                        "message": "Pit-stop resumed; resume prompt copied to clipboard.",
                        "scan": scan_payload,
                    },
                )
                return

            self._send_json(
                HTTPStatus.OK,
                {
                    **launch_res,
                    "resumed": True,
                    "mode": launch_res.get("mode", "resumed_session"),
                    "message": (
                        f"Resumed {launch_res['agent_name']} scan session to continue application!"
                        if launch_res.get("mode") == "resumed_session"
                        else f"Continued {launch_res['agent_name']} to continue application!"
                    ),
                    "scan": scan_payload,
                },
            )
            return

        if path.startswith("/api/scan/blockers/") and path.endswith("/resolve"):
            blk_id = path[len("/api/scan/blockers/") : -len("/resolve")].strip("/")
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            try:
                resolve_scan_blocker(
                    self.project_root,
                    blk_id,
                    mark_applied=bool(body.get("mark_applied", False)),
                    app_id=str(body.get("app_id") or ""),
                )
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"scan": get_scan_dashboard_payload(self.project_root)})
            return

        if path == "/api/scan/clear":
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return
            scope = str(body.get("scope") or "finished")
            clear_scan_results(self.project_root, scope=scope)
            self._send_json(HTTPStatus.OK, {"scan": get_scan_dashboard_payload(self.project_root)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown route"})


def create_dashboard_server(
    project_root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    """Instantiate the ThreadingHTTPServer bound to host:port with a per-boot CSRF token."""
    handler = partial(DashboardHandler, project_root=project_root)
    server = ThreadingHTTPServer((host, port), handler)
    server.csrf_token = secrets.token_urlsafe(24)  # type: ignore[attr-defined]
    return server
