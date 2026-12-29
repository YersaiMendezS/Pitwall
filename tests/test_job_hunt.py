"""Unit tests for job-hunt platform registry, prompt builder, pluggable agents, and session continuity."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from cv_tailor.config import AgentConfig
from cv_tailor.job_hunt import (
    JOB_HUNT_PLATFORMS,
    build_apply_prompt,
    build_blocker_resume_prompt,
    build_job_hunt_prompt,
    detect_runtime_session,
    launch_agent_session,
    launch_antigravity_scan,
    make_scan_session_title,
    rename_agent_conversation,
    resolve_agent,
    sync_runtime_scan_session,
)
from cv_tailor.scan_state import load_scan_state, start_scan_run


def test_build_job_hunt_prompt_shortlist_and_tailor_modes() -> None:
    prompt = build_job_hunt_prompt(
        platform_ids=["linkedin", "indeed", "computrabajo"],
        custom_urls="https://careers.bbva.com/mx, https://jobs.example.com/swe",
        role_focus="core_dev",
        recency="24h",
        mode="shortlist",
        extra_notes="Focus on CDMX hybrid or remote .NET",
        browser_tool="brave-devtools",
    )
    assert "LinkedIn" in prompt
    assert "https://www.linkedin.com/jobs/" in prompt
    assert "Indeed Mexico" in prompt
    assert "Computrabajo" in prompt
    assert "https://careers.bbva.com/mx" in prompt
    assert "https://jobs.example.com/swe" in prompt
    assert "job-search-expander" in prompt
    assert "applications/index.csv" in prompt
    assert "scan-session" in prompt
    assert "brave-devtools" in prompt
    assert "Past 24 hours" in prompt
    assert "Focus on CDMX hybrid or remote .NET" in prompt
    assert "Shortlist Mode" in prompt

    tailor_prompt = build_job_hunt_prompt(platform_ids=["occ"], mode="tailor", browser_tool="playwright")
    assert "OCCMundial" in tailor_prompt
    assert "Tailor Mode" in tailor_prompt
    assert "Playwright" in tailor_prompt
    assert "cv-tailor" in tailor_prompt


def test_build_job_hunt_prompt_validation_errors() -> None:
    with pytest.raises(ValueError):
        build_job_hunt_prompt(platform_ids=[], custom_urls="")

    with pytest.raises(ValueError):
        build_job_hunt_prompt(platform_ids=["linkedin"], custom_urls="javascript:alert(1)")


def test_launch_antigravity_scan_constructs_detached_foot_command(tmp_path: Path) -> None:
    captured: dict = {}

    class DummyProc:
        pid = 43210

    def fake_which(name: str) -> str | None:
        return {"agy": "/usr/local/bin/agy", "foot": "/usr/bin/foot"}.get(name)

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return DummyProc()

    res = launch_antigravity_scan(
        tmp_path,
        "Scan LinkedIn and Indeed",
        popen_fn=fake_popen,
        which_fn=fake_which,
    )
    assert res["launched"] is True
    assert res["terminal"] == "foot"
    assert res["pid"] == 43210
    assert captured["cmd"] == [
        "/usr/bin/foot",
        "-D",
        str(tmp_path),
        "-T",
        "PitWall — Antigravity Job Hunt",
        "-a",
        "org.omarchy.agy",
        "/usr/local/bin/agy",
        "-i",
        "Scan LinkedIn and Indeed",
    ]
    assert captured["kwargs"]["start_new_session"] is True
    assert len(JOB_HUNT_PLATFORMS) >= 8


def test_pluggable_agents_resume_and_clipboard_fallback(tmp_path: Path, monkeypatch) -> None:
    captured: list[list[str]] = []
    monkeypatch.setattr("cv_tailor.job_hunt._resolve_binary", lambda name, which, fallbacks=(): which(name))

    class DummyProc:
        pid = 11111

    def fake_popen(cmd, **_kwargs):
        captured.append(cmd)
        return DummyProc()

    # Auto falls back to clipboard when no CLI installed
    auto_none = resolve_agent(AgentConfig(preset="auto"), which_fn=lambda _n: None)
    assert auto_none["preset"] == "clipboard"
    assert auto_none["mode"] == "clipboard"

    clip_res = launch_agent_session(
        tmp_path,
        "Scan prompt",
        agent_config=AgentConfig(preset="clipboard"),
        popen_fn=fake_popen,
        which_fn=lambda _n: None,
    )
    assert clip_res["launched"] is False
    assert clip_res["mode"] == "clipboard"
    assert captured == []

    # Antigravity resume with explicit session_id
    agy_which = lambda name: {"agy": "/usr/local/bin/agy", "foot": "/usr/bin/foot"}.get(name)
    agy_res = launch_agent_session(
        tmp_path,
        "Apply to selected",
        agent_config=AgentConfig(preset="antigravity"),
        session_id="conv-abc-123",
        session_title="Job Scan — 2026-12-29 (LinkedIn)",
        continue_session=True,
        popen_fn=fake_popen,
        which_fn=agy_which,
    )
    assert agy_res["mode"] == "resumed_session"
    assert "-r" in captured[-1]
    assert "conv-abc-123" in captured[-1]

    # Claude Code new session preassigns UUID + --name, then resumes same UUID
    claude_which = lambda name: {"claude": "/usr/bin/claude", "kitty": "/usr/bin/kitty"}.get(name)
    claude_new = launch_agent_session(
        tmp_path,
        "Start scan",
        agent_config=AgentConfig(preset="claude"),
        session_title="Job Scan — 2026-12-29 (Indeed)",
        popen_fn=fake_popen,
        which_fn=claude_which,
    )
    assert claude_new["session_id"] != ""
    assert "--session-id" in captured[-1]
    assert "--name" in captured[-1]
    assert "Job Scan — 2026-12-29 (Indeed)" in captured[-1]

    claude_cont = launch_agent_session(
        tmp_path,
        "Continue apply",
        agent_config=AgentConfig(preset="claude"),
        session_id=claude_new["session_id"],
        continue_session=True,
        popen_fn=fake_popen,
        which_fn=claude_which,
    )
    assert claude_cont["mode"] == "resumed_session"
    assert "-r" in captured[-1]
    assert claude_new["session_id"] in captured[-1]

    # Codex continue latest when no session_id recorded yet
    codex_which = lambda name: {"codex": "/usr/bin/codex", "alacritty": "/usr/bin/alacritty"}.get(name)
    codex_cont = launch_agent_session(
        tmp_path,
        "Continue codex",
        agent_config=AgentConfig(preset="codex"),
        continue_session=True,
        popen_fn=fake_popen,
        which_fn=codex_which,
    )
    assert codex_cont["mode"] == "continued_latest"
    assert captured[-1][-3:] == ["resume", "--last", "Continue codex"]

    # Custom agent argv without shell=True
    custom_which = lambda name: {"my-agent": "/opt/bin/my-agent"}.get(name)
    custom_res = launch_agent_session(
        tmp_path,
        "Prompt with $(echo hi) && ; rm",
        agent_config=AgentConfig(
            preset="custom",
            name="MyAgent",
            command=["my-agent", "--prompt", "{prompt}"],
            resume_command=["my-agent", "--resume", "{session_id}", "{prompt}"],
            terminal="none",
        ),
        session_id="sess-42",
        continue_session=True,
        popen_fn=fake_popen,
        which_fn=custom_which,
    )
    assert custom_res["agent_name"] == "MyAgent"
    assert custom_res["mode"] == "resumed_session"
    assert captured[-1] == ["/opt/bin/my-agent", "--resume", "sess-42", "Prompt with $(echo hi) && ; rm"] or captured[-1] == [
        "my-agent",
        "--resume",
        "sess-42",
        "Prompt with $(echo hi) && ; rm",
    ]


def test_session_title_detection_and_antigravity_rename(tmp_path: Path) -> None:
    assert make_scan_session_title(["linkedin", "indeed"], local_date="2026-12-29") == (
        "Job Scan — 2026-12-29 (LinkedIn, Indeed Mexico)"
    )
    assert make_scan_session_title(["linkedin", "indeed", "occ", "wellfound"], local_date="2026-12-29") == (
        "Job Scan — 2026-12-29 (LinkedIn, Indeed Mexico +2)"
    )
    assert make_scan_session_title([], local_date="2026-12-29") == "Job Scan — 2026-12-29"

    assert detect_runtime_session({"ANTIGRAVITY_CONVERSATION_ID": "abc-999"}) == ("antigravity", "abc-999")
    assert detect_runtime_session({"CLAUDE_SESSION_ID": "cl-123"}) == ("claude", "cl-123")
    assert detect_runtime_session({}) == ("", "")

    received: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def do_POST(self):
            received["path"] = self.path
            received["csrf"] = self.headers.get("x-antigravity-csrf-token")
            length = int(self.headers.get("Content-Length", "0"))
            received["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        env = {
            "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}",
            "ANTIGRAVITY_CSRF_TOKEN": "tok-xyz",
            "ANTIGRAVITY_CONVERSATION_ID": "conv-1234",
        }
        start_scan_run(tmp_path, platforms=["linkedin"], session_title="Job Scan — 2026-12-29 (LinkedIn)")
        info = sync_runtime_scan_session(tmp_path, env=env)
        assert info["session_id"] == "conv-1234"
        assert info["session_agent"] == "antigravity"
        assert info["renamed"] is True
        assert received["path"] == "/product.v1.ConversationService/UpdateConversation"
        assert received["csrf"] == "tok-xyz"
        assert received["body"] == {
            "conversationId": "conv-1234",
            "annotations": {"title": "Job Scan — 2026-12-29 (LinkedIn)"},
        }

        state = load_scan_state(tmp_path)
        assert state.active_scan.session_id == "conv-1234"
        assert state.active_scan.session_title == "Job Scan — 2026-12-29 (LinkedIn)"

        # Missing env returns False without raising
        ok, _msg = rename_agent_conversation("Title", env={})
        assert ok is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_job_hunt_prompt_custom_titles_apply_and_blocker_resume() -> None:
    prompt = build_job_hunt_prompt(
        platform_ids=["occ", "linkedin"],
        mode="apply",
        custom_titles=["Analista de Bases de Datos SQL", "Technical Support Engineer"],
    )
    assert "Additional Target Job Titles:" in prompt
    assert "Analista de Bases de Datos SQL" in prompt
    assert "Technical Support Engineer" in prompt
    assert "scan-save" in prompt
    assert "scan-blocker" in prompt
    assert "Apply Mode" in prompt

    apply_prompt = build_apply_prompt(
        [
            {
                "id": "job-1234567890",
                "company": "GRG Banking",
                "role": "Technical Support Engineer",
                "platform": "LinkedIn",
                "fit_pct": 76,
                "url": "https://www.linkedin.com/jobs/view/333/",
                "apply_type": "external",
                "doubts": "1 yr min + ATM hardware",
            }
        ],
        extra_notes="Check if Docker is nice-to-have",
    )
    assert "job-1234567890" in apply_prompt
    assert "GRG Banking" in apply_prompt
    assert "1 yr min + ATM hardware" in apply_prompt
    assert "personal.date_of_birth" in apply_prompt
    assert "scan-blocker" in apply_prompt

    resume_prompt = build_blocker_resume_prompt(
        {
            "id": "blk-abcdef1234",
            "kind": "questionnaire",
            "title": "Answer salary question",
            "company": "Acme",
            "role": "Backend Dev",
            "platform": "Workday",
            "url": "https://acme.wd1.myworkdayjobs.com/apply",
            "message": "Expected salary?",
            "user_note": "$18,000 MXN",
            "job_id": "job-1234567890",
        }
    )
    assert "blk-abcdef1234" in resume_prompt
    assert "$18,000 MXN" in resume_prompt
    assert "scan-blocker-resolve blk-abcdef1234 --applied" in resume_prompt
