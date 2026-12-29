"""Tests for pitwall init, agent-setup, agent-status, scan-session, and TOML config persistence."""

from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path

from typer.testing import CliRunner

from pitwall.cli import app
from pitwall.config import AgentConfig, load_config, save_agent_config
from pitwall.scan_state import load_scan_state

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_save_agent_config_preserves_other_toml_sections(tmp_path: Path) -> None:
    cfg_file = tmp_path / "pitwall.toml"
    cfg_file.write_text(
        'applications_dir = "applications"\nexport_enabled = false\n\n[email]\nenabled = false\nimap_port = 993\n',
        encoding="utf-8",
    )
    save_agent_config(
        cfg_file,
        AgentConfig(
            preset="claude",
            terminal="kitty",
            browser_tool="playwright",
        ),
    )
    parsed = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    assert parsed["applications_dir"] == "applications"
    assert parsed["email"]["imap_port"] == 993
    assert parsed["agent"]["preset"] == "claude"
    assert parsed["agent"]["terminal"] == "kitty"
    assert parsed["agent"]["browser_tool"] == "playwright"

    # Overwriting existing [agent] preserves [email]
    save_agent_config(
        cfg_file,
        AgentConfig(preset="custom", name="MyBot", command=["mybot", "{prompt}"], terminal="none"),
    )
    parsed2 = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    assert parsed2["email"]["imap_port"] == 993
    assert parsed2["agent"]["preset"] == "custom"
    assert parsed2["agent"]["command"] == ["mybot", "{prompt}"]


def test_init_creates_templates_without_overwriting(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "data").mkdir()
    shutil.copy2(PROJECT_ROOT / "data" / "master_cv.example.yaml", tmp_path / "data" / "master_cv.example.yaml")
    shutil.copy2(PROJECT_ROOT / "pitwall.example.toml", tmp_path / "pitwall.example.toml")
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    res = runner.invoke(app, ["init", "--agent", "clipboard"])
    assert res.exit_code == 0, res.output
    assert (tmp_path / "data" / "master_cv.yaml").exists()
    assert (tmp_path / "pitwall.toml").exists()
    assert load_config(tmp_path).agent.preset == "clipboard"

    # Modifying master_cv.yaml must not be overwritten without --force
    marker = tmp_path / "data" / "master_cv.yaml"
    marker.write_text("# custom user data\n", encoding="utf-8")
    res2 = runner.invoke(app, ["init"])
    assert res2.exit_code == 0
    assert marker.read_text(encoding="utf-8") == "# custom user data\n"


def test_agent_setup_status_and_scan_session(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("pitwall.cli._default_project_root", lambda: tmp_path)
    runner = CliRunner()

    setup = runner.invoke(
        app,
        ["agent-setup", "--preset", "codex", "--browser", "playwright", "--terminal", "alacritty"],
    )
    assert setup.exit_code == 0, setup.output

    status = runner.invoke(app, ["agent-status", "--json"])
    assert status.exit_code == 0, status.output
    data = json.loads(status.output)
    assert data["configured_preset"] == "codex"
    assert data["browser_tool"] == "playwright"
    assert data["terminal"] == "alacritty"

    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_SESSION_ID", "cl-session-42")
    sess = runner.invoke(app, ["scan-session", "--title", "Job Scan — 2026-12-29 (LinkedIn)", "--no-rename", "--json"])
    assert sess.exit_code == 0, sess.output
    sess_data = json.loads(sess.output)
    assert sess_data["session_id"] == "cl-session-42"
    assert sess_data["session_title"] == "Job Scan — 2026-12-29 (LinkedIn)"
    assert load_scan_state(tmp_path).active_scan.session_id == "cl-session-42"


def test_legacy_config_and_env_fallbacks(tmp_path: Path, monkeypatch) -> None:
    legacy_cfg = tmp_path / "cv-tailor.toml"
    legacy_cfg.write_text('default_doc_label = "Resume"\n[agent]\npreset = "codex"\n', encoding="utf-8")
    monkeypatch.delenv("PITWALL_AGENT_PRESET", raising=False)
    monkeypatch.setenv("CV_TAILOR_AGENT_TERMINAL", "kitty")

    cfg = load_config(tmp_path)
    assert cfg.default_doc_label == "Resume"
    assert cfg.agent.preset == "codex"
    assert cfg.agent.terminal == "kitty"

    # pitwall.toml overrides legacy cv-tailor.toml
    (tmp_path / "pitwall.toml").write_text('default_doc_label = "CV"\n', encoding="utf-8")
    cfg2 = load_config(tmp_path)
    assert cfg2.default_doc_label == "CV"
    assert cfg2.agent.preset == "codex"
