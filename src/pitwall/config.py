"""Configuration loader, email credential helpers, and Google Drive mount-safety helpers."""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DEFAULT_USER_CONFIG_PATH = Path.home() / ".config" / "pitwall" / "config.toml"
LEGACY_USER_CONFIG_PATH = Path.home() / ".config" / "cv-tailor" / "config.toml"
DEFAULT_EMAIL_CREDENTIALS_PATH = "~/.config/pitwall/email.env"
LEGACY_EMAIL_CREDENTIALS_PATH = "~/.config/cv-tailor/email.env"


def _env_get(primary: str, legacy: str) -> str:
    return os.environ.get(primary) or os.environ.get(legacy) or ""


AgentPreset = Literal[
    "auto",
    "antigravity",
    "claude",
    "codex",
    "gemini",
    "opencode",
    "custom",
    "clipboard",
]
BrowserTool = Literal["auto", "brave-devtools", "playwright", "chrome-devtools", "manual"]


class AgentConfig(BaseModel):
    """Pluggable CLI agent launcher and browser-tool settings."""

    preset: AgentPreset = "auto"
    name: str = ""
    command: list[str] = Field(default_factory=list)
    resume_command: list[str] = Field(default_factory=list)
    continue_command: list[str] = Field(default_factory=list)
    terminal: str = "auto"
    browser_tool: BrowserTool = "auto"


class EmailConfig(BaseModel):
    """Read-only IMAP email sync settings (credentials stay outside the repo)."""

    enabled: bool = True
    imap_host: str = "imap.gmail.com"
    imap_port: int = Field(default=993, ge=1, le=65535)
    mailbox: str = "INBOX"
    lookback_days: int = Field(default=14, ge=1, le=180)
    max_messages_per_sync: int = Field(default=200, ge=10, le=1000)
    auto_apply_statuses: list[str] = Field(default_factory=lambda: ["received", "viewed"])
    auto_apply_min_confidence: float = Field(default=0.85, ge=0.5, le=1.0)
    credentials_file: str = DEFAULT_EMAIL_CREDENTIALS_PATH

    def resolve_credentials_path(self) -> Path:
        return Path(self.credentials_file).expanduser()


@dataclass(frozen=True)
class EmailCredentials:
    """Resolved read-only IMAP credentials."""

    email: str
    password: str
    imap_host: str
    imap_port: int
    mailbox: str
    source: str
    permission_warning: str = ""


class PitWallConfig(BaseModel):
    """Runtime settings for storage, naming limits, agent launcher, email sync, and export."""

    applications_dir: str = "applications"
    export_dir: str = ""
    export_enabled: bool = False
    export_include_docx: bool = True
    export_include_report: bool = False
    export_sync_tracker: bool = True

    default_build_docx: bool = True
    default_doc_label: Literal["CV", "Resume"] = "CV"

    max_company_slug_len: int = Field(default=24, ge=8, le=80)
    max_role_slug_len: int = Field(default=32, ge=8, le=80)
    max_company_file_len: int = Field(default=22, ge=8, le=80)
    max_role_file_len: int = Field(default=30, ge=8, le=80)

    agent: AgentConfig = Field(default_factory=AgentConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)

    def resolve_applications_dir(self, project_root: Path) -> Path:
        raw = Path(self.applications_dir).expanduser()
        return raw if raw.is_absolute() else (project_root / raw)

    def resolve_export_dir(self) -> Path:
        return Path(self.export_dir).expanduser()


# Backwards-compatible alias for legacy callers
CvTailorConfig = PitWallConfig


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines from a local credentials env file."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _check_credentials_permissions(path: Path) -> str:
    """Warn if credentials file is readable by group/others."""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return ""
    if mode & 0o077:
        return (
            f"Credentials file {path} has permissions {oct(mode)}; "
            "recommended: chmod 600 for owner-only access."
        )
    return ""


def load_email_credentials(cfg: PitWallConfig) -> EmailCredentials | None:
    """Load read-only IMAP credentials from env vars or ~/.config/pitwall/email.env (with legacy fallback)."""
    if not cfg.email.enabled:
        return None

    env_user = _env_get("PITWALL_EMAIL_USER", "CV_TAILOR_EMAIL_USER").strip()
    env_pass = _env_get("PITWALL_EMAIL_PASSWORD", "CV_TAILOR_EMAIL_PASSWORD").strip()
    env_host = _env_get("PITWALL_IMAP_HOST", "CV_TAILOR_IMAP_HOST").strip()
    env_port = _env_get("PITWALL_IMAP_PORT", "CV_TAILOR_IMAP_PORT").strip()
    env_mailbox = _env_get("PITWALL_EMAIL_MAILBOX", "CV_TAILOR_EMAIL_MAILBOX").strip()

    creds_path = cfg.email.resolve_credentials_path()
    explicit_env_creds = bool(_env_get("PITWALL_EMAIL_CREDENTIALS_FILE", "CV_TAILOR_EMAIL_CREDENTIALS_FILE").strip())
    if (
        not creds_path.exists()
        and not explicit_env_creds
        and cfg.email.credentials_file == DEFAULT_EMAIL_CREDENTIALS_PATH
    ):
        legacy_path = Path(LEGACY_EMAIL_CREDENTIALS_PATH).expanduser()
        if legacy_path.exists():
            creds_path = legacy_path

    file_vals: dict[str, str] = {}
    perm_warn = ""
    if creds_path.exists():
        file_vals = _parse_env_file(creds_path)
        perm_warn = _check_credentials_permissions(creds_path)

    user = env_user or (file_vals.get("PITWALL_EMAIL_USER") or file_vals.get("CV_TAILOR_EMAIL_USER") or "").strip()
    password = (
        env_pass
        or (file_vals.get("PITWALL_EMAIL_PASSWORD") or file_vals.get("CV_TAILOR_EMAIL_PASSWORD") or "").strip()
    )
    if not user or not password:
        return None

    # Normalize Google's 4x4 space-separated App Password format
    password = "".join(password.split())

    host = (
        env_host
        or (file_vals.get("PITWALL_IMAP_HOST") or file_vals.get("CV_TAILOR_IMAP_HOST") or "").strip()
        or cfg.email.imap_host
    )
    port_raw = (
        env_port or (file_vals.get("PITWALL_IMAP_PORT") or file_vals.get("CV_TAILOR_IMAP_PORT") or "").strip()
    )
    try:
        port = int(port_raw) if port_raw else cfg.email.imap_port
    except ValueError:
        port = cfg.email.imap_port
    mailbox = (
        env_mailbox
        or (file_vals.get("PITWALL_EMAIL_MAILBOX") or file_vals.get("CV_TAILOR_EMAIL_MAILBOX") or "").strip()
        or cfg.email.mailbox
    )
    source = "environment" if (env_user and env_pass) else str(creds_path)

    return EmailCredentials(
        email=user,
        password=password,
        imap_host=host,
        imap_port=port,
        mailbox=mailbox,
        source=source,
        permission_warning=perm_warn,
    )


def write_email_credentials(
    path: Path,
    *,
    email: str,
    password: str,
    imap_host: str = "imap.gmail.com",
    imap_port: int = 993,
    mailbox: str = "INBOX",
) -> Path:
    """Persist read-only IMAP credentials outside the repo with strict 0600 permissions."""
    resolved = path.expanduser()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    clean_password = "".join(password.split())
    lines = [
        "# pitwall read-only Gmail IMAP credentials (never commit this file)",
        f'PITWALL_EMAIL_USER="{email.strip()}"',
        f'PITWALL_EMAIL_PASSWORD="{clean_password}"',
        f'PITWALL_IMAP_HOST="{imap_host.strip()}"',
        f'PITWALL_IMAP_PORT="{imap_port}"',
        f'PITWALL_EMAIL_MAILBOX="{mailbox.strip()}"',
        "",
    ]
    # Write via os.open with 0o600 so the file is never world-readable even briefly
    fd = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
    finally:
        try:
            os.chmod(resolved, 0o600)
        except OSError:
            pass
    return resolved


def _load_toml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


def load_config(
    project_root: Path,
    *,
    user_config_path: Path | None = None,
) -> PitWallConfig:
    """Load config with precedence: env vars > pitwall.toml > legacy cv-tailor.toml > user config > defaults."""
    merged: dict = {}
    sources: list[Path] = []
    if user_config_path is not None:
        sources.append(user_config_path)
    else:
        if not DEFAULT_USER_CONFIG_PATH.exists() and LEGACY_USER_CONFIG_PATH.exists():
            sources.append(LEGACY_USER_CONFIG_PATH)
        sources.append(DEFAULT_USER_CONFIG_PATH)
    sources.extend([project_root / "cv-tailor.toml", project_root / "pitwall.toml"])

    for src_path in sources:
        for key, value in _load_toml(src_path).items():
            if key in ("email", "agent") and isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = {**merged[key], **value}
            else:
                merged[key] = value

    if env_apps := _env_get("PITWALL_APPLICATIONS_DIR", "CV_TAILOR_APPLICATIONS_DIR"):
        merged["applications_dir"] = env_apps
    if env_export := _env_get("PITWALL_EXPORT_DIR", "CV_TAILOR_EXPORT_DIR"):
        merged["export_dir"] = env_export
        if "export_enabled" not in merged:
            merged["export_enabled"] = True
    if _env_get("PITWALL_DISABLE_EXPORT", "CV_TAILOR_DISABLE_EXPORT").strip().lower() in ("1", "true", "yes"):
        merged["export_enabled"] = False
    if _env_get("PITWALL_DISABLE_EMAIL", "CV_TAILOR_DISABLE_EMAIL").strip().lower() in ("1", "true", "yes"):
        merged["email"] = {**(merged.get("email") if isinstance(merged.get("email"), dict) else {}), "enabled": False}
    if env_creds := _env_get("PITWALL_EMAIL_CREDENTIALS_FILE", "CV_TAILOR_EMAIL_CREDENTIALS_FILE"):
        merged["email"] = {
            **(merged.get("email") if isinstance(merged.get("email"), dict) else {}),
            "credentials_file": env_creds,
        }

    if env_agent := _env_get("PITWALL_AGENT_PRESET", "CV_TAILOR_AGENT_PRESET").strip().lower():
        merged["agent"] = {
            **(merged.get("agent") if isinstance(merged.get("agent"), dict) else {}),
            "preset": env_agent,
        }
    if env_term := _env_get("PITWALL_AGENT_TERMINAL", "CV_TAILOR_AGENT_TERMINAL").strip():
        merged["agent"] = {
            **(merged.get("agent") if isinstance(merged.get("agent"), dict) else {}),
            "terminal": env_term,
        }

    return PitWallConfig.model_validate(merged)


def _format_agent_toml_block(agent: AgentConfig) -> str:
    """Serialize AgentConfig as a clean TOML [agent] section."""
    lines = [
        "[agent]",
        f"preset = {json.dumps(agent.preset)}",
        f"name = {json.dumps(agent.name)}",
        f"command = {json.dumps(agent.command)}",
        f"resume_command = {json.dumps(agent.resume_command)}",
        f"continue_command = {json.dumps(agent.continue_command)}",
        f"terminal = {json.dumps(agent.terminal)}",
        f"browser_tool = {json.dumps(agent.browser_tool)}",
    ]
    return "\n".join(lines) + "\n"


def save_agent_config(config_path: Path, agent: AgentConfig) -> Path:
    """Write or replace the [agent] section in a TOML config file, preserving other sections."""
    block = _format_agent_toml_block(agent)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if not config_path.exists():
        config_path.write_text(block, encoding="utf-8")
        return config_path

    content = config_path.read_text(encoding="utf-8")
    pattern = re.compile(r"(?ms)^\[agent\]\s*\n.*?(?=^\[[^\n]+\]\s*$|\Z)")
    if pattern.search(content):
        updated = pattern.sub(block + "\n", content, count=1).rstrip() + "\n"
    else:
        sep = "\n\n" if content.strip() else ""
        updated = content.rstrip() + sep + block

    # Sanity-check valid TOML before writing
    tomllib.loads(updated)
    config_path.write_text(updated, encoding="utf-8")
    return config_path


def _read_proc_mounts() -> dict[Path, str]:
    mounts: dict[Path, str] = {}
    proc_mounts = Path("/proc/mounts")
    if not proc_mounts.exists():
        return mounts
    try:
        for line in proc_mounts.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 3:
                mount_point = Path(parts[1].replace("\\040", " "))
                fs_type = parts[2]
                mounts[mount_point] = fs_type
    except OSError:
        return {}
    return mounts


def check_export_mount(export_dir: Path) -> tuple[bool, str]:
    """Verify Google Drive / rclone FUSE mount is active before exporting files.

    If `export_dir` sits under a `GoogleDrive` directory (typical rclone FUSE setup),
    require an active mount point on one of its ancestor directories so we never write
    into an unmounted local shadow folder. For regular local/test directories outside
    `GoogleDrive`, return True as long as the path is writable or creatable.
    """
    resolved = export_dir.expanduser().resolve(strict=False)
    parts_lower = [p.lower() for p in resolved.parts]
    if "googledrive" not in parts_lower:
        return True, f"Local export target ready: {resolved}"

    gd_idx = parts_lower.index("googledrive")
    gd_root = Path(*resolved.parts[: gd_idx + 1])

    mounts = _read_proc_mounts()
    curr = resolved
    while True:
        if curr in mounts or os.path.ismount(curr):
            fs_type = mounts.get(curr, "mount")
            return True, f"Google Drive mount active at {curr} ({fs_type})"
        if curr == gd_root or curr.parent == curr:
            break
        curr = curr.parent

    return (
        False,
        f"Google Drive rclone mount is not active for {resolved}. Skipping Drive export to avoid creating shadow local files.",
    )
