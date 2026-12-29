# `cv-tailor`

An agent-powered, bilingual (EN/ES) resume and cover letter tailoring toolkit backed by a single structured Master CV (`data/master_cv.yaml`), programmatic truthfulness verification, ATS-friendly **PDF** + **DOCX** export, optional cloud-folder syncing, a styled **`tracker.xlsx`**, and the **PitWall** local web dashboard (`cv-tailor ui`).

## Quick Setup

1. Install dependencies (using [uv](https://docs.astral.sh/uv/)):
   ```bash
   uv sync
   ```
2. Initialize your local workspace from the example templates:
   ```bash
   uv run cv-tailor init
   ```
   This copies `data/master_cv.example.yaml` → `data/master_cv.yaml` and `cv-tailor.example.toml` → `cv-tailor.toml` (both gitignored so your personal data stays local).
3. Edit `data/master_cv.yaml` with your own verified experience and validate it:
   ```bash
   uv run cv-tailor validate-master
   ```
4. Choose your preferred AI coding agent (or Copy Prompt mode):
   ```bash
   uv run cv-tailor agent-setup
   uv run cv-tailor agent-status
   ```

> **Note:** PDF generation uses a locally installed Chromium-family browser (`chromium`, `google-chrome`, or `brave`) in headless mode.

## Pluggable AI Agent Support

`cv-tailor` works with whichever AI coding agent you already use — no extra API keys required:

| Preset | CLI | Same-Conversation Resume |
| :--- | :--- | :--- |
| `auto` *(default)* | Picks the first installed CLI on `PATH`, else `clipboard` | Inherits selected preset |
| `antigravity` | `agy` | `agy -r <session_id> -i <prompt>` (auto-renames conversation!) |
| `claude` | `claude` | `claude -r <session_id> <prompt>` (pre-assigned UUID + `--name`) |
| `codex` | `codex` | `codex resume <session_id> <prompt>` |
| `gemini` | `gemini` | `gemini --resume <session_id> -i <prompt>` |
| `opencode` | `opencode` | `opencode --session <session_id> --prompt <prompt>` |
| `custom` | Your own `argv` list (`shell=False`) | Optional `resume_command` / `continue_command` |
| `clipboard` | Copy Prompt only (for web chat users) | N/A |

You can switch agents anytime via `uv run cv-tailor agent-setup`, editing `[agent]` in `cv-tailor.toml`, or clicking **⚙ Agent** in the PitWall dashboard.

When PitWall runs a scan, it registers the active conversation ID and date-stamped title (e.g., `Job Scan — 2026-12-29 (LinkedIn, Indeed)`) via `cv-tailor scan-session`. Clicking **Apply Selected** or **Continue** on a Pit-Stop blocker automatically resumes **that same scan conversation** instead of opening a fresh one.

See [AGENTS.md](AGENTS.md) and [CLAUDE.md](CLAUDE.md) for the agent-agnostic repo instructions.

## Quick Start (With an AI Agent)

Open this repository in your preferred AI coding agent (tailoring skills live in `.agents/skills/cv-tailor` and `.agents/skills/job-hunting-prompts`) and share a **job posting link**, **pasted job description**, or **both**:

> "Tailor my CV for this posting: https://jobs.example.com/..."
>
> "Tailor my resume for this role: [Job Title] at [Company] — [paste job description]"

## CLI Commands

```bash
# Workspace & agent setup
uv run cv-tailor init
uv run cv-tailor agent-setup
uv run cv-tailor agent-status
uv run cv-tailor validate-master

# Fetch & inspect a public job posting URL (with SSRF protection)
uv run cv-tailor fetch-jd "https://jobs.example.com/backend-engineer"

# Scaffold, verify & build an application
uv run cv-tailor new --company "Acme Corp" --role "Backend Engineer" --lang en --doc-label Resume
uv run cv-tailor verify 2026-12/acme-corp_backend-engineer
uv run cv-tailor build acme-corp --fit-score "85% — Strong Fit"

# Status tracking & analytics
uv run cv-tailor set-status acme-corp --status sent --notes "Applied via LinkedIn"
uv run cv-tailor list --status sent --min-fit 80 --sort fit
uv run cv-tailor stats
uv run cv-tailor sync-index
uv run cv-tailor export-drive

# Launch PitWall dashboard (http://127.0.0.1:8765)
uv run cv-tailor ui
uv run cv-tailor install-launcher   # Linux desktop shortcut + 'pitwall' command

# Race Control helpers (scan session continuity, publish results, blockers)
uv run cv-tailor scan-session --title "Job Scan — 2026-12-29 (LinkedIn, Indeed)"
uv run cv-tailor scan-save --json-file /tmp/pitwall_scan.json
uv run cv-tailor scan-mark --job-id <ID> --state applied --app-id 2026-12/acme_role
uv run cv-tailor scan-blocker --kind login --title "Sign in to Portal" --url "https://..." --wait
uv run cv-tailor scan-show

# Optional strictly read-only IMAP email sync (credentials in ~/.config/cv-tailor/email.env, chmod 600)
uv run cv-tailor email-setup
uv run cv-tailor email-test
uv run cv-tailor email-sync --days 14 --dry-run
uv run cv-tailor email-review
```

## Security & Responsible Use

- **Local-only security**: The PitWall dashboard binds to `127.0.0.1`, enforces `Host`/`Origin`/`Sec-Fetch-Site` + per-boot CSRF token checks on all `POST`/`PATCH` calls, caps request bodies at 2 MB, runs custom agent commands strictly as `argv` lists (`shell=False`), blocks private/loopback/metadata IPs in `fetch-jd`, and keeps email sync strictly read-only. See [SECURITY.md](SECURITY.md).
- **Respect job board Terms of Service**: Always use your own judgment when scanning or applying on third-party platforms. `cv-tailor` never bypasses logins, CAPTCHAs, or anti-bot checks — it pauses via Pit-Stop alerts so you can handle them directly.

## Project Layout

```text
cv-tailor/
├── AGENTS.md / CLAUDE.md         # Agent-agnostic operating rules & CLI guide
├── cv-tailor.example.toml        # Configuration template (copy to cv-tailor.toml)
├── data/
│   └── master_cv.example.yaml    # Bilingual Master CV template (copy to data/master_cv.yaml)
├── applications/                 # Local-only applications, tracker.xlsx, index.csv (gitignored)
├── src/cv_tailor/                # Config, schema, verifier, renderers, tracker, UI server, CLI
├── .agents/skills/               # AI agent tailoring & job-hunting skills
├── tests/                        # Automated pytest suite (uses example fixture)
├── SECURITY.md                   # Security model & vulnerability reporting
├── CONTRIBUTING.md               # Dev setup & adding new agent presets
└── LICENSE                       # MIT License
```

## License

MIT — see [LICENSE](LICENSE).
