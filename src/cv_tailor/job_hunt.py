"""Job-hunt platform registry, prompt builder, session continuity, and pluggable agent launcher."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from cv_tailor.config import AgentConfig, CvTailorConfig
from cv_tailor.scan_state import load_scan_state, record_scan_session

JOB_HUNT_PLATFORMS: list[dict[str, Any]] = [
    {
        "id": "linkedin",
        "name": "LinkedIn",
        "url": "https://www.linkedin.com/jobs/",
        "domain": "linkedin.com",
        "default_checked": True,
        "team_color": "#3671C6",
        "team_name": "Red Bull",
    },
    {
        "id": "indeed",
        "name": "Indeed Mexico",
        "url": "https://mx.indeed.com/",
        "domain": "mx.indeed.com",
        "default_checked": True,
        "team_color": "#27F4D2",
        "team_name": "Mercedes",
    },
    {
        "id": "computrabajo",
        "name": "Computrabajo",
        "url": "https://mx.computrabajo.com/",
        "domain": "mx.computrabajo.com",
        "default_checked": True,
        "team_color": "#FF8000",
        "team_name": "McLaren",
    },
    {
        "id": "occ",
        "name": "OCCMundial",
        "url": "https://www.occ.com.mx/",
        "domain": "occ.com.mx",
        "default_checked": True,
        "team_color": "#E8002D",
        "team_name": "Ferrari",
    },
    {
        "id": "portal_empleo",
        "name": "Portal del Empleo",
        "url": "https://www.empleo.gob.mx/PortalDigital",
        "domain": "empleo.gob.mx",
        "default_checked": False,
        "team_color": "#229971",
        "team_name": "Aston Martin",
    },
    {
        "id": "wellfound",
        "name": "Wellfound",
        "url": "https://wellfound.com/jobs",
        "domain": "wellfound.com",
        "default_checked": False,
        "team_color": "#FF87BC",
        "team_name": "Alpine",
    },
    {
        "id": "getonbrd",
        "name": "Get on Board",
        "url": "https://www.getonbrd.com/",
        "domain": "getonbrd.com",
        "default_checked": False,
        "team_color": "#64C4FF",
        "team_name": "Williams",
    },
    {
        "id": "glassdoor",
        "name": "Glassdoor MX",
        "url": "https://www.glassdoor.com.mx/Job/",
        "domain": "glassdoor.com.mx",
        "default_checked": False,
        "team_color": "#52E252",
        "team_name": "Kick Sauber",
    },
]

PLATFORMS_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in JOB_HUNT_PLATFORMS}

ROLE_FOCUS_OPTIONS: dict[str, str] = {
    "all": "All Approved Targets (Dev, Support/Solutions, Data & QA per job-search-expander)",
    "core_dev": "Core Dev (.NET, C#, Backend, Full-Stack, React/Next.js)",
    "support_solutions": (
        "Support & Solutions (Application/Software Support, Technical Solutions, Implementation/Integration Engineer)"
    ),
    "data_qa": "Data & QA Pivots (Junior Data Engineer, QA Automation, SQL/Analytics)",
}

RECENCY_OPTIONS: dict[str, str] = {
    "24h": "Past 24 hours",
    "week": "Past Week",
    "any": "Any Recent",
}

MODE_OPTIONS: dict[str, str] = {
    "shortlist": "Scan & Send Results to PitWall (Review Before Applying)",
    "tailor": "Scan, Tailor CVs & Send to PitWall",
    "apply": "Scan, Tailor & Apply to Strong Matches (>=80%)",
}

AUTO_DETECT_ORDER: tuple[str, ...] = ("antigravity", "claude", "codex", "gemini", "opencode")

AGENT_PRESETS: dict[str, dict[str, Any]] = {
    "antigravity": {
        "name": "Antigravity",
        "binary": "agy",
        "fallbacks": (Path.home() / ".local" / "bin" / "agy",),
        "command": ["{bin}", "-i", "{prompt}"],
        "resume_command": ["{bin}", "-r", "{session_id}", "-i", "{prompt}"],
        "continue_command": ["{bin}", "-c", "-i", "{prompt}"],
        "preassign_session_id": False,
        "auto_browser_tool": "brave-devtools",
        "mode": "cli",
    },
    "claude": {
        "name": "Claude Code",
        "binary": "claude",
        "fallbacks": (Path.home() / ".local" / "bin" / "claude",),
        "command": ["{bin}", "--session-id", "{session_id}", "--name", "{session_title}", "{prompt}"],
        "resume_command": ["{bin}", "-r", "{session_id}", "{prompt}"],
        "continue_command": ["{bin}", "-c", "{prompt}"],
        "preassign_session_id": True,
        "auto_browser_tool": "manual",
        "mode": "cli",
    },
    "codex": {
        "name": "Codex",
        "binary": "codex",
        "fallbacks": (),
        "command": ["{bin}", "{prompt}"],
        "resume_command": ["{bin}", "resume", "{session_id}", "{prompt}"],
        "continue_command": ["{bin}", "resume", "--last", "{prompt}"],
        "preassign_session_id": False,
        "auto_browser_tool": "manual",
        "mode": "cli",
    },
    "gemini": {
        "name": "Gemini CLI",
        "binary": "gemini",
        "fallbacks": (),
        "command": ["{bin}", "-i", "{prompt}"],
        "resume_command": ["{bin}", "--resume", "{session_id}", "-i", "{prompt}"],
        "continue_command": ["{bin}", "--resume", "latest", "-i", "{prompt}"],
        "preassign_session_id": False,
        "auto_browser_tool": "manual",
        "mode": "cli",
    },
    "opencode": {
        "name": "OpenCode",
        "binary": "opencode",
        "fallbacks": (),
        "command": ["{bin}", "--prompt", "{prompt}"],
        "resume_command": ["{bin}", "--session", "{session_id}", "--prompt", "{prompt}"],
        "continue_command": ["{bin}", "--continue", "--prompt", "{prompt}"],
        "preassign_session_id": False,
        "auto_browser_tool": "manual",
        "mode": "cli",
    },
    "clipboard": {
        "name": "Copy Prompt",
        "binary": "",
        "fallbacks": (),
        "command": [],
        "resume_command": [],
        "continue_command": [],
        "preassign_session_id": False,
        "auto_browser_tool": "manual",
        "mode": "clipboard",
    },
}

_HTTP_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.I)

_SCAN_JSON_EXAMPLE = (
    '{"summary_note": "X strong matches, Y near-misses", "jobs": ['
    '{"company": "Acme", "role": "Backend .NET Developer", "platform": "LinkedIn", '
    '"url": "https://...", "fit_pct": 88, "bucket": "match", "location": "Remote / Hybrid", '
    '"work_mode": "Hybrid", "salary": "$80,000 USD", "language": "es", '
    '"apply_type": "in_site", "rationale": "Matches C#/.NET and SQL Server.", "doubts": ""}'
    "]}"
)


def parse_custom_urls(raw: str | Sequence[str] | None) -> list[str]:
    """Parse and validate optional custom http(s) URLs from string or list."""
    if raw is None:
        return []
    tokens: list[str]
    if isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[\n,]+", raw) if t.strip()]
    else:
        tokens = [str(t).strip() for t in raw if str(t).strip()]

    cleaned: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if not _HTTP_URL_RE.match(tok):
            raise ValueError(f"Invalid custom URL '{tok}': only http:// and https:// URLs are allowed.")
        if tok not in seen:
            seen.add(tok)
            cleaned.append(tok)
    return cleaned


def _resolve_binary(name: str, which_fn: Callable[[str], str | None], fallbacks: Sequence[Path] = ()) -> str | None:
    if not name:
        return None
    found = which_fn(name)
    if found:
        return found
    for candidate in fallbacks:
        if candidate.is_file():
            return str(candidate)
    return None


def detect_installed_agents(
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> list[dict[str, Any]]:
    """Return installation status for every built-in CLI agent preset."""
    which = which_fn or shutil.which
    detected: list[dict[str, Any]] = []
    for preset_id in AUTO_DETECT_ORDER:
        spec = AGENT_PRESETS[preset_id]
        path = _resolve_binary(spec["binary"], which, fallbacks=spec["fallbacks"])
        detected.append(
            {
                "preset": preset_id,
                "name": spec["name"],
                "binary": spec["binary"],
                "installed": bool(path),
                "path": path or "",
            }
        )
    return detected


def resolve_agent(
    agent_config: AgentConfig | None = None,
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Resolve the active agent preset, executable, resume capabilities, and browser tool."""
    cfg = agent_config or AgentConfig()
    which = which_fn or shutil.which
    detected = detect_installed_agents(which_fn=which)
    configured_preset = cfg.preset

    if configured_preset == "clipboard":
        spec = AGENT_PRESETS["clipboard"]
        eff_browser = spec["auto_browser_tool"] if cfg.browser_tool == "auto" else cfg.browser_tool
        return {
            "preset": "clipboard",
            "configured_preset": configured_preset,
            "name": cfg.name.strip() or spec["name"],
            "binary": "",
            "available": True,
            "mode": "clipboard",
            "preassign_session_id": False,
            "supports_resume": False,
            "browser_tool": eff_browser,
            "terminal": cfg.terminal,
            "command": list(cfg.command),
            "resume_command": list(cfg.resume_command),
            "continue_command": list(cfg.continue_command),
            "detected_agents": detected,
        }

    if configured_preset == "custom":
        raw_cmd = list(cfg.command)
        first = raw_cmd[0] if raw_cmd else ""
        if first and first != "{bin}":
            found = _resolve_binary(first, which, fallbacks=(Path(first).expanduser(),))
        else:
            found = None
        eff_browser = "manual" if cfg.browser_tool == "auto" else cfg.browser_tool
        return {
            "preset": "custom",
            "configured_preset": configured_preset,
            "name": cfg.name.strip() or (Path(first).name if first else "Custom Agent"),
            "binary": found or first,
            "available": bool(raw_cmd and found),
            "mode": "cli",
            "preassign_session_id": any("{session_id}" in part for part in raw_cmd),
            "supports_resume": bool(cfg.resume_command or cfg.continue_command),
            "browser_tool": eff_browser,
            "terminal": cfg.terminal,
            "command": raw_cmd,
            "resume_command": list(cfg.resume_command),
            "continue_command": list(cfg.continue_command),
            "detected_agents": detected,
        }

    chosen_preset = configured_preset
    if chosen_preset == "auto":
        first_installed = next((d["preset"] for d in detected if d["installed"]), None)
        if first_installed is None:
            spec = AGENT_PRESETS["clipboard"]
            eff_browser = spec["auto_browser_tool"] if cfg.browser_tool == "auto" else cfg.browser_tool
            return {
                "preset": "clipboard",
                "configured_preset": configured_preset,
                "name": cfg.name.strip() or spec["name"],
                "binary": "",
                "available": True,
                "mode": "clipboard",
                "preassign_session_id": False,
                "supports_resume": False,
                "browser_tool": eff_browser,
                "terminal": cfg.terminal,
                "command": [],
                "resume_command": [],
                "continue_command": [],
                "detected_agents": detected,
            }
        chosen_preset = first_installed

    spec = AGENT_PRESETS[chosen_preset]
    bin_path = _resolve_binary(spec["binary"], which, fallbacks=spec["fallbacks"])
    cmd = list(cfg.command) if cfg.command else list(spec["command"])
    resume_cmd = list(cfg.resume_command) if cfg.resume_command else list(spec["resume_command"])
    continue_cmd = list(cfg.continue_command) if cfg.continue_command else list(spec["continue_command"])
    eff_browser = spec["auto_browser_tool"] if cfg.browser_tool == "auto" else cfg.browser_tool

    return {
        "preset": chosen_preset,
        "configured_preset": configured_preset,
        "name": cfg.name.strip() or spec["name"],
        "binary": bin_path or "",
        "available": bool(bin_path),
        "mode": "cli",
        "preassign_session_id": bool(spec["preassign_session_id"]) and not cfg.command,
        "supports_resume": bool(resume_cmd or continue_cmd),
        "browser_tool": eff_browser,
        "terminal": cfg.terminal,
        "command": cmd,
        "resume_command": resume_cmd,
        "continue_command": continue_cmd,
        "detected_agents": detected,
    }


def make_scan_session_title(
    platform_ids: Sequence[str] = (),
    *,
    custom_urls: Sequence[str] | str | None = None,
    local_date: str | None = None,
) -> str:
    """Create a readable date-stamped conversation title for a job scan."""
    day = (local_date or date.today().isoformat()).strip()
    names: list[str] = []
    seen: set[str] = set()
    for pid in platform_ids:
        key = str(pid).strip()
        if not key:
            continue
        label = PLATFORMS_BY_ID[key]["name"] if key in PLATFORMS_BY_ID else key
        norm = label.lower()
        if norm not in seen:
            seen.add(norm)
            names.append(label)

    try:
        extra_urls = parse_custom_urls(custom_urls)
    except ValueError:
        extra_urls = []
    if extra_urls and not names:
        names.append("Custom URLs")

    if not names:
        return f"Job Scan — {day}"
    if len(names) <= 3:
        return f"Job Scan — {day} ({', '.join(names)})"
    shown = ", ".join(names[:2])
    return f"Job Scan — {day} ({shown} +{len(names) - 2})"


def detect_runtime_session(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Detect the calling agent's conversation/session ID from standard environment variables."""
    source = os.environ if env is None else env
    for agent_id, var_name in (
        ("antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
        ("claude", "CLAUDE_SESSION_ID"),
        ("codex", "CODEX_THREAD_ID"),
    ):
        val = (source.get(var_name) or "").strip()
        if val:
            return agent_id, val
    return "", ""


def rename_agent_conversation(
    title: str,
    *,
    session_id: str = "",
    env: Mapping[str, str] | None = None,
    timeout: float = 2.0,
    opener: Any | None = None,
) -> tuple[bool, str]:
    """Best-effort rename of the active Antigravity conversation via its local ConversationService."""
    clean_title = (title or "").strip()
    if not clean_title:
        return False, "Empty conversation title."

    source = os.environ if env is None else env
    ls_addr = (source.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (source.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    conv_id = (session_id or source.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()

    if not ls_addr or not csrf or not conv_id:
        return False, "Conversation rename environment variables not available."

    url = f"http://{ls_addr}/product.v1.ConversationService/UpdateConversation"
    body = json.dumps(
        {
            "conversationId": conv_id,
            "annotations": {"title": clean_title},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
    )
    http_opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with http_opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if 200 <= status < 300:
                return True, f"Renamed conversation to '{clean_title}'."
            return False, f"Conversation rename returned HTTP {status}."
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"Conversation rename skipped ({exc})."


def sync_runtime_scan_session(
    project_root: Path,
    *,
    title: str = "",
    rename: bool = True,
    env: Mapping[str, str] | None = None,
    config: CvTailorConfig | None = None,
) -> dict[str, Any]:
    """Capture the active agent session ID into .scan_state.json and rename the conversation if supported."""
    runtime_agent, runtime_id = detect_runtime_session(env)
    state = load_scan_state(project_root, config)
    effective_title = (
        (title or "").strip()
        or state.active_scan.session_title.strip()
        or make_scan_session_title(state.active_scan.platforms)
    )
    effective_agent = runtime_agent or state.active_scan.session_agent
    effective_id = runtime_id or state.active_scan.session_id

    if runtime_id or effective_title:
        record_scan_session(
            project_root,
            session_id=runtime_id,
            session_agent=runtime_agent,
            session_title=effective_title,
            config=config,
        )

    renamed = False
    rename_msg = ""
    if rename and effective_title and runtime_agent == "antigravity":
        renamed, rename_msg = rename_agent_conversation(
            effective_title,
            session_id=runtime_id,
            env=env,
        )

    return {
        "session_id": effective_id,
        "session_agent": effective_agent,
        "session_title": effective_title,
        "renamed": renamed,
        "rename_message": rename_msg,
    }


def _browser_instruction(browser_tool: str, *, context: str) -> str:
    if browser_tool == "brave-devtools":
        if context == "scan":
            return "Use `brave-devtools` on my open Brave browser to inspect the selected platforms above."
        if context == "apply":
            return (
                "For each job above, open/inspect the posting URL in Brave via `brave-devtools`, tailor and build a "
                "verified 1-page CV + Cover Letter via `cv-tailor` (if not already built), and complete the application form."
            )
        return "Use `brave-devtools` to locate or open the portal URL in Brave and verify the sign-in / input is ready."
    if browser_tool == "playwright":
        if context == "scan":
            return "Use your Playwright browser tools to inspect the selected platforms above."
        if context == "apply":
            return (
                "For each job above, open/inspect the posting URL with Playwright, tailor and build a "
                "verified 1-page CV + Cover Letter via `cv-tailor` (if not already built), and complete the application form."
            )
        return "Use Playwright to locate or open the portal URL and verify the sign-in / input is ready."
    if browser_tool == "chrome-devtools":
        if context == "scan":
            return "Use Chrome DevTools MCP (`chrome-devtools`) to inspect the selected platforms above."
        if context == "apply":
            return (
                "For each job above, open/inspect the posting URL via `chrome-devtools`, tailor and build a "
                "verified 1-page CV + Cover Letter via `cv-tailor` (if not already built), and complete the application form."
            )
        return "Use `chrome-devtools` to locate or open the portal URL and verify the sign-in / input is ready."

    # auto / manual
    if context == "scan":
        return (
            "Use your available browser MCP tool (or `.venv/bin/cv-tailor fetch-jd` for public career pages) "
            "to inspect the selected platforms above."
        )
    if context == "apply":
        return (
            "For each job above, inspect the posting URL (via your browser tool, `cv-tailor fetch-jd`, or pasted JD), "
            "tailor and build a verified 1-page CV + Cover Letter via `cv-tailor` (if not already built), and complete "
            "the application form."
        )
    return "Use your browser tool (if available) to locate or open the portal URL and verify the sign-in / input is ready."


def build_job_hunt_prompt(
    *,
    platform_ids: Sequence[str] = (),
    custom_urls: str | Sequence[str] | None = None,
    role_focus: str = "all",
    recency: str = "week",
    mode: str = "shortlist",
    extra_notes: str = "",
    custom_titles: Sequence[str] = (),
    browser_tool: str = "auto",
    session_title: str = "",
) -> str:
    """Build a structured agent job-hunt prompt for the selected platforms and filters."""
    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for pid in platform_ids:
        pid_clean = str(pid).strip()
        if pid_clean in PLATFORMS_BY_ID and pid_clean not in seen_ids:
            seen_ids.add(pid_clean)
            selected.append(PLATFORMS_BY_ID[pid_clean])

    parsed_custom = parse_custom_urls(custom_urls)
    if not selected and not parsed_custom:
        raise ValueError("Select at least one job platform or enter a valid custom career URL.")

    focus_desc = ROLE_FOCUS_OPTIONS.get(role_focus, ROLE_FOCUS_OPTIONS["all"])
    recency_desc = RECENCY_OPTIONS.get(recency, RECENCY_OPTIONS["week"])
    mode_key = mode if mode in MODE_OPTIONS else "shortlist"
    eff_title = (session_title or "").strip() or make_scan_session_title(
        [p["id"] for p in selected],
        custom_urls=parsed_custom,
    )

    target_lines = [f"- **{p['name']}**: {p['url']}" for p in selected]
    for url in parsed_custom:
        target_lines.append(f"- **Custom Target**: {url}")

    cleaned_titles: list[str] = []
    seen_titles: set[str] = set()
    for t in custom_titles:
        clean_t = re.sub(r"\s+", " ", str(t or "")).strip()
        if clean_t and clean_t.lower() not in seen_titles:
            seen_titles.add(clean_t.lower())
            cleaned_titles.append(clean_t)

    if mode_key == "shortlist":
        mode_step = (
            "7. **Output (Shortlist Mode)**: Publish all strong matches (`bucket: \"match\"`) and notable "
            "near-misses (`bucket: \"near_miss\"`, with explicit `doubts` explaining the gap) to PitWall via "
            "`scan-save`, summarize them briefly here, and wait for me to choose which ones to apply to in PitWall."
        )
    elif mode_key == "tailor":
        mode_step = (
            "7. **Output (Tailor Mode)**: Publish all strong matches and notable near-misses to PitWall via "
            "`scan-save`, tailor ATS-friendly CV + Cover Letter drafts using `cv-tailor` for the strong matches "
            "(>=80% fit), and let me review and click Apply in PitWall."
        )
    else:
        mode_step = (
            "7. **Output (Apply Mode)**: Publish all strong matches (`bucket: \"match\"`) and notable near-misses "
            "(`bucket: \"near_miss\"`) to PitWall via `scan-save`. Then tailor verified 1-page CVs + Cover Letters "
            "for the strong matches (>=80% fit) and submit them (using `scan-blocker --wait` whenever a portal needs "
            "sign-in or questionnaire input, and `scan-mark --state applied` after submission)."
        )

    lines = [
        "Please scan the selected job platforms for fresh opportunities matching my profile:",
        "",
        "### Platforms to Scan",
        *target_lines,
        "",
        "### Search Criteria",
        f"- **Session Title:** {eff_title}",
        f"- **Role Focus:** {focus_desc}",
        f"- **Recency:** {recency_desc}",
        "- **Experience Level:** Entry-Level, New Grad, Trainee, Junior, or 0–2 years (skip 3+ years senior roles)",
    ]
    if cleaned_titles:
        lines.append(f"- **Additional Target Job Titles:** {', '.join(cleaned_titles)}")
    clean_notes = re.sub(r"\s+", " ", (extra_notes or "")).strip()
    if clean_notes:
        lines.append(f"- **Extra Instructions:** {clean_notes}")

    lines.extend(
        [
            "",
            "### Required Workflow",
            f"0. Register and title this scan session in PitWall immediately:\n"
            f'   `.venv/bin/cv-tailor scan-session --title "{eff_title}"`',
            "1. Read `data/master_cv.yaml` and follow the `job-search-expander` skill (if installed).",
            "2. Read `applications/index.csv` first and skip any company + role I have already applied to.",
            f"3. {_browser_instruction(browser_tool, context='scan')}",
            "4. **Login / Anti-Bot / Questionnaire Guardrail**: If any site hits a login wall, CAPTCHA, or "
            "screening questionnaire needing my input, do NOT bypass it—report it to PitWall right away:\n"
            '   `.venv/bin/cv-tailor scan-blocker --kind <login|questionnaire|captcha|manual_input> --url "<URL>" '
            '--company "<Company>" --role "<Role>" --platform "<Platform>" --title "<Short Title>" '
            '--message "<Exact instructions or questions>" --wait`\n'
            "   (PitWall notifies me with an Open Site button and a Continue button to resume you.)",
            "5. Score each new posting honestly against `data/master_cv.yaml` without inventing skills or experience. "
            "Include BOTH Strong Matches (`bucket: \"match\"`, typically >=80%) AND Notable Near-Misses "
            "(`bucket: \"near_miss\"`, typically 70–79% or slight gaps/doubts) with clear `doubts` notes.",
            "6. **MANDATORY — Publish Results to PitWall BEFORE your final reply**: Write the scan results JSON "
            "(all Strong Matches and Notable Near-Misses) to `/tmp/pitwall_scan.json` and run:\n"
            "   `.venv/bin/cv-tailor scan-save --json-file /tmp/pitwall_scan.json`\n"
            "   Confirm exit code 0 so the PitWall Race Control tab displays every Strong Match and Notable Near-Miss automatically.\n"
            f"   JSON shape: `{_SCAN_JSON_EXAMPLE}`",
            mode_step,
        ]
    )
    return "\n".join(lines)


def build_apply_prompt(
    jobs: Sequence[dict[str, Any]],
    *,
    extra_notes: str = "",
    browser_tool: str = "auto",
) -> str:
    """Build an agent prompt to tailor CVs and apply to selected PitWall scan jobs."""
    if not jobs:
        raise ValueError("Select at least one scanned job to apply to.")

    job_lines: list[str] = []
    for idx, job in enumerate(jobs, start=1):
        jid = str(job.get("id") or "").strip()
        comp = str(job.get("company") or "").strip()
        role = str(job.get("role") or "").strip()
        plat = str(job.get("platform") or "Unknown").strip()
        fit = job.get("fit_pct")
        fit_str = f"{fit}%" if fit is not None else "Unscored"
        url = str(job.get("url") or "").strip()
        apply_type = str(job.get("apply_type") or "unknown").strip()
        loc = str(job.get("location") or "").strip()
        sal = str(job.get("salary") or "").strip()
        doubts = str(job.get("doubts") or "").strip()

        meta_parts = [plat, fit_str, f"apply_type={apply_type}"]
        if loc:
            meta_parts.append(loc)
        if sal:
            meta_parts.append(sal)
        line = f"{idx}. `[{jid}]` **{comp} — {role}** ({' · '.join(meta_parts)})"
        if url:
            line += f"\n   - URL: {url}"
        if doubts:
            line += f"\n   - **Gaps / Doubts to mind:** {doubts}"
        job_lines.append(line)

    lines = [
        "Please tailor verified applications and apply to these selected PitWall jobs:",
        "",
        "### Selected Jobs",
        *job_lines,
        "",
    ]
    clean_notes = re.sub(r"\s+", " ", (extra_notes or "")).strip()
    if clean_notes:
        lines.extend([f"### Extra Instructions\n{clean_notes}", ""])

    lines.extend(
        [
            "### Required Application Workflow",
            "1. Read `data/master_cv.yaml` (you may use `personal.gender` and `personal.date_of_birth` for portal "
            "forms if asked, but never put them on tailored PDFs or DOCX documents).",
            f"2. {_browser_instruction(browser_tool, context='apply')}",
            "3. **Pit-Stop Blocker Rule (Login / CAPTCHA / Questionnaire)**: Whenever a site needs sign-in, CAPTCHA "
            "verification, or screening questionnaire answers from me, pause on that job and notify PitWall:\n"
            '   `.venv/bin/cv-tailor scan-blocker --job-id <JOB_ID> --kind <login|questionnaire|captcha|manual_input> '
            '--url "<CURRENT_TAB_URL>" --company "<Company>" --role "<Role>" --platform "<Platform>" '
            '--title "<Short Title>" --message "<Questions or login instruction>" --wait`\n'
            "   Wait for me to sign in / answer in PitWall and click **Continue** (never bypass logins or CAPTCHAs).",
            "4. Once an application is submitted, update both PitWall and the tracker:\n"
            '   `.venv/bin/cv-tailor scan-mark --job-id <JOB_ID> --state applied --app-id "<YYYY-MM/company_role>"`\n'
            '   and `.venv/bin/cv-tailor set-status "<YYYY-MM/company_role>" --status sent --notes "Applied via <Platform>"`.',
        ]
    )
    return "\n".join(lines)


def build_blocker_resume_prompt(
    blocker: dict[str, Any],
    job: dict[str, Any] | None = None,
    *,
    browser_tool: str = "auto",
) -> str:
    """Build a resume prompt when the user clicks Continue on a PitWall blocker without an active waiter."""
    blk_id = str(blocker.get("id") or "").strip()
    company = str(blocker.get("company") or (job or {}).get("company") or "Unknown Company").strip()
    role = str(blocker.get("role") or (job or {}).get("role") or "Target Role").strip()
    platform = str(blocker.get("platform") or (job or {}).get("platform") or "").strip()
    url = str(blocker.get("url") or (job or {}).get("url") or "").strip()
    kind = str(blocker.get("kind") or "login").strip()
    title = str(blocker.get("title") or "").strip()
    message = str(blocker.get("message") or "").strip()
    user_note = str(blocker.get("user_note") or "").strip()
    job_id = str(blocker.get("job_id") or (job or {}).get("id") or "").strip()

    lines = [
        f"PitWall Pit-Stop Resolved — Please continue the application for **{company} — {role}**"
        + (f" ({platform})" if platform else "")
        + ".",
        "",
        f"- **Blocker ID:** `{blk_id}` (`{kind}`: {title})",
    ]
    if job_id:
        lines.append(f"- **Scan Job ID:** `{job_id}`")
    if url:
        lines.append(f"- **Portal URL:** {url}")
    if message:
        lines.append(f"- **Original Blocker Details:** {message}")
    if user_note:
        lines.append(f"- **User Note / Answers Provided in PitWall:** {user_note}")

    lines.extend(
        [
            "",
            "### Next Steps",
            f"1. {_browser_instruction(browser_tool, context='resume')}",
            "2. Read `data/master_cv.yaml` and attach/use the tailored CV & Cover Letter in `applications/` (or build one via `cv-tailor` if not yet built).",
            "3. Complete and submit the application (or trigger another `scan-blocker --wait` if a new question arises).",
            f"4. After submitting, mark the blocker resolved: `.venv/bin/cv-tailor scan-blocker-resolve {blk_id} --applied`.",
        ]
    )
    return "\n".join(lines)


def _substitute_template(
    template: Sequence[str],
    *,
    binary: str,
    prompt: str,
    session_id: str,
    session_title: str,
) -> list[str]:
    replacements = {
        "{bin}": binary,
        "{prompt}": prompt,
        "{session_id}": session_id,
        "{session_title}": session_title,
    }
    argv: list[str] = []
    for part in template:
        val = str(part)
        for token, repl in replacements.items():
            if token in val:
                val = val.replace(token, repl)
        argv.append(val)
    return argv


def _build_agent_argv(
    resolved: Mapping[str, Any],
    prompt: str,
    *,
    session_id: str = "",
    session_title: str = "",
    continue_session: bool = False,
) -> tuple[list[str], str]:
    binary = str(resolved.get("binary") or "")
    command = resolved.get("command") or []
    resume_command = resolved.get("resume_command") or []
    continue_command = resolved.get("continue_command") or []

    if continue_session:
        if session_id and resume_command:
            return (
                _substitute_template(
                    resume_command,
                    binary=binary,
                    prompt=prompt,
                    session_id=session_id,
                    session_title=session_title,
                ),
                "resumed_session",
            )
        if continue_command:
            return (
                _substitute_template(
                    continue_command,
                    binary=binary,
                    prompt=prompt,
                    session_id=session_id,
                    session_title=session_title,
                ),
                "continued_latest",
            )

    if not command:
        raise ValueError(f"Agent '{resolved.get('name', 'unknown')}' has no command configured.")
    return (
        _substitute_template(
            command,
            binary=binary,
            prompt=prompt,
            session_id=session_id,
            session_title=session_title,
        ),
        "new_session",
    )


def _build_terminal_argv(
    project_root: Path,
    agent_argv: list[str],
    *,
    terminal: str = "auto",
    window_title: str = "PitWall — Agent Session",
    app_id: str = "",
    which_fn: Callable[[str], str | None] | None = None,
) -> tuple[list[str], str]:
    which = which_fn or shutil.which
    choice = (terminal or "auto").strip().lower()
    if choice == "none":
        return agent_argv, "direct"

    def _for_term(term_name: str, bin_path: str) -> list[str]:
        if term_name == "foot":
            cmd = [bin_path, "-D", str(project_root), "-T", window_title]
            if app_id:
                cmd.extend(["-a", app_id])
            cmd.extend(agent_argv)
            return cmd
        if term_name == "omarchy-launch-terminal":
            return [bin_path, "--working-directory", str(project_root), "-e", *agent_argv]
        if term_name == "kitty":
            return [bin_path, "--directory", str(project_root), "--title", window_title, *agent_argv]
        if term_name == "alacritty":
            return [bin_path, "--working-directory", str(project_root), "-t", window_title, "-e", *agent_argv]
        if term_name == "ghostty":
            return [bin_path, f"--working-directory={project_root}", "-e", *agent_argv]
        if term_name == "wezterm":
            return [bin_path, "start", "--cwd", str(project_root), "--", *agent_argv]
        if term_name == "gnome-terminal":
            return [bin_path, f"--working-directory={project_root}", "--", *agent_argv]
        if term_name == "konsole":
            return [bin_path, "--workdir", str(project_root), "-e", *agent_argv]
        if term_name == "xfce4-terminal":
            return [bin_path, f"--working-directory={project_root}", "-x", *agent_argv]
        if term_name == "wt.exe":
            return [bin_path, "-d", str(project_root), "--", *agent_argv]
        return [bin_path, "-e", *agent_argv]

    if choice != "auto":
        found = _resolve_binary(choice, which, fallbacks=(Path(choice),))
        if not found:
            raise FileNotFoundError(f"Configured terminal emulator '{choice}' was not found on PATH.")
        return _for_term(Path(choice).name, found), Path(choice).name

    candidates: list[tuple[str, tuple[Path, ...]]] = [
        ("foot", (Path("/usr/bin/foot"),)),
        ("omarchy-launch-terminal", ()),
        ("alacritty", ()),
        ("kitty", ()),
        ("ghostty", ()),
        ("wezterm", ()),
        ("gnome-terminal", ()),
        ("konsole", ()),
        ("xfce4-terminal", ()),
    ]
    if sys.platform == "win32":
        candidates.insert(0, ("wt.exe", ()))

    for name, fallbacks in candidates:
        if found := _resolve_binary(name, which, fallbacks=fallbacks):
            return _for_term(name, found), name

    raise FileNotFoundError(
        "No supported terminal emulator found (foot, omarchy-launch-terminal, alacritty, kitty, "
        "ghostty, wezterm, gnome-terminal, konsole, xfce4-terminal). "
        "Set terminal in cv-tailor.toml or switch agent preset to 'clipboard'."
    )


def launch_agent_session(
    project_root: Path,
    prompt: str,
    *,
    agent_config: AgentConfig | None = None,
    session_id: str = "",
    session_title: str = "",
    continue_session: bool = False,
    window_title: str = "",
    app_id: str = "",
    popen_fn: Callable[..., Any] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Launch a detached terminal running the configured AI agent CLI (no shell=True)."""
    which = which_fn or shutil.which
    popen = popen_fn or subprocess.Popen
    cfg = agent_config or AgentConfig()
    resolved = resolve_agent(cfg, which_fn=which)

    effective_session_id = (session_id or "").strip()
    if not continue_session and not effective_session_id and resolved["preassign_session_id"]:
        effective_session_id = str(uuid.uuid4())
    effective_title = (session_title or "").strip()

    if resolved["mode"] == "clipboard":
        return {
            "launched": False,
            "mode": "clipboard",
            "agent_preset": "clipboard",
            "agent_name": resolved["name"],
            "prompt": prompt,
            "session_id": effective_session_id,
            "session_title": effective_title,
        }

    if not resolved["available"]:
        raise FileNotFoundError(
            f"Configured agent '{resolved['name']}' executable was not found on PATH. "
            "Run 'cv-tailor agent-setup' or switch to preset = 'clipboard'."
        )

    agent_argv, launch_mode = _build_agent_argv(
        resolved,
        prompt,
        session_id=effective_session_id,
        session_title=effective_title,
        continue_session=continue_session,
    )

    eff_window_title = window_title or (
        f"PitWall — {effective_title}" if effective_title else f"PitWall — {resolved['name']} Job Hunt"
    )
    eff_app_id = app_id or ("org.omarchy.agy" if resolved["preset"] == "antigravity" else "")
    term_cmd, term_name = _build_terminal_argv(
        project_root,
        agent_argv,
        terminal=cfg.terminal,
        window_title=eff_window_title,
        app_id=eff_app_id,
        which_fn=which,
    )

    proc = popen(
        term_cmd,
        cwd=str(project_root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {
        "launched": True,
        "mode": launch_mode,
        "agent_preset": resolved["preset"],
        "agent_name": resolved["name"],
        "terminal": term_name,
        "pid": getattr(proc, "pid", None),
        "prompt": prompt,
        "session_id": effective_session_id,
        "session_title": effective_title,
    }


def launch_antigravity_scan(
    project_root: Path,
    prompt: str,
    *,
    popen_fn: Callable[..., Any] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Backwards-compatible wrapper launching an Antigravity CLI session."""
    return launch_agent_session(
        project_root,
        prompt,
        agent_config=AgentConfig(preset="antigravity"),
        window_title="PitWall — Antigravity Job Hunt",
        app_id="org.omarchy.agy",
        popen_fn=popen_fn,
        which_fn=which_fn,
    )
