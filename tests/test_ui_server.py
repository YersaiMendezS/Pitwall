"""Tests for the interactive local web dashboard HTTP server and security guards."""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from cv_tailor.archive import create_application
from cv_tailor.config import EmailCredentials
from cv_tailor.email_imap import EmailMessageRecord, ImapFetchBatch
from cv_tailor.email_sync import sync_email
from cv_tailor.scan_state import add_scan_blocker, start_scan_run
from cv_tailor.schema import load_status
from cv_tailor.ui_server import create_dashboard_server

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _open(url_or_req):
    return _NO_PROXY_OPENER.open(url_or_req)


def _fetch_csrf_token(base: str) -> tuple[str, str]:
    with _open(f"{base}/") as resp:
        html_page = resp.read().decode("utf-8")
    m = re.search(r'<meta name="cv-tailor-token" content="([^"]+)"', html_page)
    assert m is not None, "Missing CSRF token meta tag in dashboard HTML"
    return m.group(1), html_page


def _json_req(url: str, body: dict, *, method: str = "POST", token: str = "", extra_headers: dict | None = None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-CV-Tailor-Token"] = token
    if extra_headers:
        headers.update(extra_headers)
    return urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method=method,
        headers=headers,
    )


def test_ui_server_api_update_doc_and_traversal_guard(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    app_dir = create_application(
        tmp_path,
        company="BairesDev",
        role="Junior Fullstack Developer",
        language="en",
        doc_label="Resume",
        jd_text="Build React and Node services.",
        app_date="2026-12-07",
    )
    (app_dir / "report.md").write_text("# Fit Report\n\n85% — Strong Fit\n", encoding="utf-8")
    pdf_path = app_dir / "dist" / "Alex_Rivera_Resume_BairesDev_Junior-Fullstack-Developer.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\nhello")

    server = create_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"

        # 1. HTML dashboard (PitWall F1 theme + Scan Platforms button + CSRF token)
        token, html_home = _fetch_csrf_token(base)
        assert "PitWall" in html_home
        assert "Scan Platforms" in html_home

        # 2. Health, Version & List API with analytics
        with _open(f"{base}/api/health") as resp:
            assert json.loads(resp.read().decode("utf-8")) == {"ok": True}

        with _open(f"{base}/api/version") as resp:
            ver_data = json.loads(resp.read().decode("utf-8"))
        assert ver_data["ok"] is True
        assert ver_data["scan_api"] is True
        assert ver_data["stale"] is False

        with _open(f"{base}/api/applications") as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["summary"]["total"] == 1
        assert "funnel" in data["analytics"]
        assert "by_platform" in data["analytics"]
        assert "by_date" in data["analytics"]
        assert data["analytics"]["by_language"]["en"] == 1
        assert "agent" in data
        app_id = data["applications"][0]["id"]

        # 3. PATCH status + notes (with CSRF token)
        req = _json_req(
            f"{base}/api/applications/{urllib.parse.quote(app_id, safe='')}",
            {"status": "interview", "notes": "Tech screen Friday"},
            method="PATCH",
            token=token,
        )
        with _open(req) as resp:
            updated_payload = json.loads(resp.read().decode("utf-8"))
        assert updated_payload["summary"]["interviews"] == 1
        st = load_status(app_dir / "status.yaml")
        assert st.status == "interview"
        assert st.notes == "Tech screen Friday"

        # 4. Report doc endpoint includes rendered HTML + raw Markdown
        with _open(f"{base}/api/applications/{urllib.parse.quote(app_id, safe='')}/doc/report") as resp:
            doc_json = json.loads(resp.read().decode("utf-8"))
        assert "Strong Fit" in doc_json["content"]
        assert "<h1>Fit Report</h1>" in doc_json["html"]

        # 5. /files/ returns X-Content-Type-Options: nosniff and blocks path traversal
        rel_pdf = f"{app_id}/dist/{pdf_path.name}"
        with _open(f"{base}/files/{rel_pdf}") as resp:
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.read().startswith(b"%PDF-1.4")

        try:
            _open(f"{base}/files/../../etc/passwd")
            assert False, "Expected HTTP 403/404 for path traversal"
        except urllib.error.HTTPError as err:
            assert err.code in (403, 404)
    finally:
        server.shutdown()
        server.server_close()


def test_ui_server_security_guards_block_csrf_origin_host_and_large_body(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    server = create_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        token, _ = _fetch_csrf_token(base)

        # Missing CSRF token -> 403
        try:
            _open(_json_req(f"{base}/api/scan/titles", {"title": "Evil"}))
            assert False, "Expected 403 for missing CSRF token"
        except urllib.error.HTTPError as err:
            assert err.code == 403

        # Cross-origin Origin -> 403
        try:
            _open(
                _json_req(
                    f"{base}/api/scan/titles",
                    {"title": "Evil"},
                    token=token,
                    extra_headers={"Origin": "https://evil.example"},
                )
            )
            assert False, "Expected 403 for cross-origin request"
        except urllib.error.HTTPError as err:
            assert err.code == 403

        # Invalid Host -> 403
        req_host = urllib.request.Request(f"{base}/api/health", headers={"Host": "evil.example"})
        try:
            _open(req_host)
            assert False, "Expected 403 for invalid Host header"
        except urllib.error.HTTPError as err:
            assert err.code == 403

        # Oversized Content-Length -> 413
        req_big = urllib.request.Request(
            f"{base}/api/scan/titles",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-CV-Tailor-Token": token,
                "Content-Length": str(3 * 1024 * 1024),
            },
        )
        try:
            _open(req_big)
            assert False, "Expected 413 for oversized Content-Length"
        except urllib.error.HTTPError as err:
            assert err.code == 413
    finally:
        server.shutdown()
        server.server_close()


def test_ui_server_email_queue_approve_and_dismiss(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    app_dir = create_application(
        tmp_path,
        company="BairesDev",
        role="Junior Fullstack Developer",
        language="en",
        app_date="2026-12-10",
    )

    creds = EmailCredentials(
        email="alex.rivera@example.com",
        password="testpassword",
        imap_host="imap.gmail.com",
        imap_port=993,
        mailbox="INBOX",
        source="test",
    )
    messages = [
        EmailMessageRecord(
            uid=1,
            message_id="<int-1@bairesdev.com>",
            gmail_id="1a25111111111111",
            received_date="2026-12-14",
            sender_name="BairesDev Recruiting",
            sender_email="talent@bairesdev.com",
            subject="Interview Invitation: Junior Fullstack Developer",
            body_text="We would like to invite you to an interview at BairesDev.",
            snippet="We would like to invite you to an interview at BairesDev.",
        ),
        EmailMessageRecord(
            uid=2,
            message_id="<untracked-2@computrabajo.com>",
            gmail_id="1a25222222222222",
            received_date="2026-12-14",
            sender_name="Computrabajo",
            sender_email="seguimiento@computrabajo.com",
            subject="Lumina Software ha visto tu CV para Desarrollador",
            body_text="Lumina Software vio tu CV para Desarrollador en Computrabajo.",
            snippet="Lumina Software vio tu CV para Desarrollador.",
        ),
    ]

    def fake_fetcher(*_args, **_kwargs) -> ImapFetchBatch:
        return ImapFetchBatch(uidvalidity="42", highest_uid=2, scanned_headers=2, messages=messages)

    sync_email(tmp_path, fetcher=fake_fetcher, creds_override=creds)

    server = create_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        token, _ = _fetch_csrf_token(base)
        with _open(f"{base}/api/applications") as resp:
            data = json.loads(resp.read().decode("utf-8"))

        assert data["email"]["readonly"] is True
        assert data["email"]["pending_count"] == 2
        pending = data["email"]["pending_items"]
        status_item = next(p for p in pending if p["kind"] == "status_update")
        untracked_item = next(p for p in pending if p["kind"] == "untracked_application")

        req = _json_req(f"{base}/api/email/queue/{status_item['id']}/approve", {"status": "interview"}, token=token)
        with _open(req) as resp:
            after_approve = json.loads(resp.read().decode("utf-8"))
        assert after_approve["state"]["summary"]["interviews"] == 1
        assert after_approve["state"]["email"]["pending_count"] == 1
        assert load_status(app_dir / "status.yaml").status == "interview"

        req2 = _json_req(f"{base}/api/email/queue/{untracked_item['id']}/dismiss", {}, token=token)
        with _open(req2) as resp:
            after_dismiss = json.loads(resp.read().decode("utf-8"))
        assert after_dismiss["state"]["email"]["pending_count"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_ui_server_platform_grouping_and_location_column(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    samples = [
        ("Indeed Corp", "Backend Dev", "Indeed", "CDMX"),
        ("LinkedIn Corp", "Frontend Dev", "LinkedIn", "Remote"),
        ("Banco Multiva", "QA Analyst", "Pandape", "Mexico City"),
        ("IBM", "QA Test Developer", "Company Site", "Guadalajara"),
        ("BBVA", "Java Developer", "Workday", "CDMX"),
        ("BairesDev", "Fullstack Dev", "BairesDev", "Remote"),
        ("JPMorganChase", "Software Engineer", "Oracle Cloud", "CDMX"),
    ]
    for idx, (comp, role, plat, loc) in enumerate(samples, start=1):
        create_application(
            tmp_path,
            company=comp,
            role=role,
            language="en",
            platform=plat,
            location=loc,
            salary="$20,000 MXN",
            app_date=f"2026-12-0{idx}",
        )

    server = create_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        _, html_page = _fetch_csrf_token(base)
        assert "setSort('location')" in html_page
        assert ">Location</th>" in html_page
        assert "a.salary" not in html_page

        with _open(f"{base}/api/applications") as resp:
            data = json.loads(resp.read().decode("utf-8"))

        plat_rows = {p["platform"]: p for p in data["analytics"]["by_platform"]}
        assert "Indeed" in plat_rows
        assert "LinkedIn" in plat_rows
        assert "Pandape" in plat_rows
        assert "Company Website" in plat_rows
        for bundled in ("Company Site", "Workday", "BairesDev", "Oracle Cloud"):
            assert bundled not in plat_rows

        cw = plat_rows["Company Website"]
        assert cw["count"] == 4
        assert cw["is_group"] is True
        assert {c["company"] for c in cw["companies"]} == {"IBM", "BBVA", "BairesDev", "JPMorganChase"}
    finally:
        server.shutdown()
        server.server_close()


def test_ui_server_agent_config_and_job_hunt_launch(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    calls: list[dict] = []

    def fake_launch(project_root: Path, prompt: str, **kwargs) -> dict:
        calls.append({"root": project_root, "prompt": prompt, **kwargs})
        return {
            "launched": True,
            "mode": "resumed_session" if kwargs.get("continue_session") and kwargs.get("session_id") else "new_session",
            "agent_preset": "claude",
            "agent_name": "Claude Code",
            "terminal": "foot",
            "pid": 9999,
            "prompt": prompt,
            "session_id": kwargs.get("session_id") or "sess-pre-1",
            "session_title": kwargs.get("session_title") or "",
        }

    monkeypatch.setattr("cv_tailor.ui_server.launch_agent_session", fake_launch)

    server = create_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        token, _ = _fetch_csrf_token(base)

        # Save agent config via API
        with _open(
            _json_req(
                f"{base}/api/agent/config",
                {"preset": "claude", "browser_tool": "playwright", "terminal": "foot"},
                token=token,
            )
        ) as resp:
            ag_res = json.loads(resp.read().decode("utf-8"))
        assert ag_res["agent"]["preset"] == "claude"
        assert ag_res["agent"]["browser_tool"] == "playwright"
        assert (tmp_path / "cv-tailor.toml").exists()

        # Empty selection -> HTTP 400
        try:
            _open(_json_req(f"{base}/api/job-hunt/prompt", {"platforms": [], "custom_urls": ""}, token=token))
            assert False, "Expected HTTP 400 for empty platform selection"
        except urllib.error.HTTPError as err:
            assert err.code == 400

        # Valid prompt build
        with _open(
            _json_req(f"{base}/api/job-hunt/prompt", {"platforms": ["linkedin", "indeed"], "recency": "24h"}, token=token)
        ) as resp:
            prompt_res = json.loads(resp.read().decode("utf-8"))
        assert "LinkedIn" in prompt_res["prompt"]
        assert "Playwright" in prompt_res["prompt"]
        assert "Job Scan —" in prompt_res["session_title"]

        # Launch scan (mocked) records session_id and session_title
        with _open(
            _json_req(f"{base}/api/job-hunt/launch", {"platforms": ["computrabajo"], "mode": "tailor"}, token=token)
        ) as resp:
            launch_res = json.loads(resp.read().decode("utf-8"))
        assert launch_res["launched"] is True
        assert launch_res["scan"]["active_scan"]["session_id"] == "sess-pre-1"
        assert "Computrabajo" in launch_res["scan"]["active_scan"]["session_title"]
        assert calls[-1]["continue_session"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_ui_server_race_control_resumes_same_scan_session(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CV_TAILOR_DISABLE_EXPORT", "1")
    launched_calls: list[dict] = []

    def fake_launch(project_root: Path, prompt: str, **kwargs) -> dict:
        launched_calls.append({"root": project_root, "prompt": prompt, **kwargs})
        return {
            "launched": True,
            "mode": "resumed_session" if kwargs.get("continue_session") and kwargs.get("session_id") else "new_session",
            "agent_preset": "antigravity",
            "agent_name": "Antigravity",
            "terminal": "foot",
            "pid": 8888,
            "prompt": prompt,
            "session_id": kwargs.get("session_id") or "",
            "session_title": kwargs.get("session_title") or "",
        }

    monkeypatch.setattr("cv_tailor.ui_server.launch_agent_session", fake_launch)

    server = create_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        token, html_page = _fetch_csrf_token(base)
        assert "Scan Results &amp; Race Control" in html_page
        assert "Notable Near-Misses" in html_page
        assert "a.salary" not in html_page

        def _post(path: str, body: dict) -> dict:
            with _open(_json_req(f"{base}{path}", body, token=token)) as resp:
                return json.loads(resp.read().decode("utf-8"))

        # Seed active scan with recorded conversation ID
        start_scan_run(
            tmp_path,
            platforms=["linkedin", "occ"],
            session_id="conv-scan-777",
            session_agent="antigravity",
            session_title="Job Scan — 2026-12-29 (LinkedIn, OCCMundial)",
        )

        # Custom titles
        t_res = _post("/api/scan/titles", {"title": "Analista de Bases de Datos SQL"})
        assert t_res["scan"]["custom_titles"] == ["Analista de Bases de Datos SQL"]
        _post("/api/scan/titles", {"title": "Technical Support Engineer"})
        _post("/api/scan/titles/remove", {"title": "Technical Support Engineer"})

        # Publish scan results
        res = _post(
            "/api/scan/results",
            {
                "summary_note": "1 match, 1 near-miss",
                "jobs": [
                    {
                        "company": "Acme Corp",
                        "role": "Backend .NET Developer",
                        "platform": "LinkedIn",
                        "url": "https://www.linkedin.com/jobs/view/999/",
                        "fit_pct": 88,
                        "bucket": "match",
                    },
                    {
                        "company": "Venditatio Promociones",
                        "role": "Analista de Bases de Datos SQL",
                        "platform": "OCCMundial",
                        "url": "https://www.occ.com.mx/empleo/oferta/888/",
                        "fit_pct": 78,
                        "bucket": "near_miss",
                        "doubts": "Asks 2-3 yrs DBA + Dynamics 365",
                    },
                ],
            },
        )
        near_id = next(j["id"] for j in res["scan"]["jobs"] if j["bucket"] == "near_miss")
        match_id = next(j["id"] for j in res["scan"]["jobs"] if j["bucket"] == "match")

        # Apply resumes SAME scan conversation ID!
        app_res = _post("/api/scan/apply", {"scope": "selected", "job_ids": [near_id]})
        assert app_res["launched"] is True
        assert app_res["mode"] == "resumed_session"
        assert launched_calls[-1]["continue_session"] is True
        assert launched_calls[-1]["session_id"] == "conv-scan-777"
        assert "Venditatio Promociones" in launched_calls[-1]["prompt"]

        # Skip match
        assert _post(f"/api/scan/jobs/{match_id}/state", {"state": "skipped"})["job"]["state"] == "skipped"

        # Detached blocker continue ALSO resumes SAME scan conversation ID!
        blk_res = _post(
            "/api/scan/blockers",
            {
                "kind": "login",
                "title": "Sign in to OCC",
                "url": "https://www.occ.com.mx/login",
                "company": "Venditatio Promociones",
                "role": "Analista de Bases de Datos SQL",
                "job_id": near_id,
            },
        )
        blk_id = blk_res["blocker"]["id"]
        cont_res = _post(f"/api/scan/blockers/{blk_id}/continue", {"user_note": "Signed in"})
        assert cont_res["resumed"] is True
        assert cont_res["mode"] == "resumed_session"
        assert launched_calls[-1]["continue_session"] is True
        assert launched_calls[-1]["session_id"] == "conv-scan-777"

        # Active waiter blocker signals waiter without launching new terminal
        live_blk, _ = add_scan_blocker(
            tmp_path,
            kind="questionnaire",
            title="Salary question",
            url="https://www.occ.com.mx/q",
            waiter_pid=os.getpid(),
        )
        prev_len = len(launched_calls)
        cont_live = _post(f"/api/scan/blockers/{live_blk.id}/continue", {"user_note": "$18k"})
        assert cont_live["mode"] == "signaled_waiter"
        assert len(launched_calls) == prev_len

        _post(f"/api/scan/blockers/{live_blk.id}/resolve", {"mark_applied": False})
        with _open(f"{base}/api/scan") as resp:
            scan_data = json.loads(resp.read().decode("utf-8"))
        assert scan_data["counts"]["waiting_blockers"] == 0
    finally:
        server.shutdown()
        server.server_close()
