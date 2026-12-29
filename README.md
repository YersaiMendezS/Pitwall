# `pitwall`

An agent-powered, bilingual (EN/ES) resume and cover letter tailoring toolkit backed by a single structured Master CV (`data/master_cv.yaml`), programmatic truthfulness verification, ATS-friendly **PDF** + **DOCX** export, optional cloud-folder syncing, a styled **`tracker.xlsx`**, and the **PitWall** local web dashboard (`pitwall ui`).

## Quick Setup

1. Install dependencies (using [uv](https://docs.astral.sh/uv/)):
   ```bash
   uv sync
   ```
2. Initialize your local workspace from the example templates:
   ```bash
   uv run pitwall init
   ```
   This copies `data/master_cv.example.yaml` → `data/master_cv.yaml` and `pitwall.example.toml` → `pitwall.toml` (both gitignored so your personal data stays local).
3. Edit `data/master_cv.yaml` with your own verified experience and validate it:
   ```bash
   uv run pitwall validate-master
   ```
4. Choose your preferred AI coding agent (or Copy Prompt mode):
   ```bash
   uv run pitwall agent-setup
   uv run pitwall agent-status
   ```

> **Note:** PDF generation uses a locally installed Chromium-family browser (`chromium`, `google-chrome`, or `brave`) in headless mode.

## Pluggable AI Agent Support

`pitwall` works with whichever AI coding agent you already use — no extra API keys required:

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

You can switch agents anytime via `uv run pitwall agent-setup`, editing `[agent]` in `pitwall.toml`, or clicking **⚙ Agent** in the PitWall dashboard.

When PitWall runs a scan, it registers the active conversation ID and date-stamped title (e.g., `Job Scan — 2026-12-29 (LinkedIn, Indeed)`) via `pitwall scan-session`. Clicking **Apply Selected** or **Continue** on a Pit-Stop blocker automatically resumes **that same scan conversation** instead of opening a fresh one.

See [AGENTS.md](AGENTS.md) and [CLAUDE.md](CLAUDE.md) for the agent-agnostic repo instructions.

## Quick Start (With an AI Agent)

Open this repository in your preferred AI coding agent (tailoring skills live in `.agents/skills/pitwall` and `.agents/skills/job-hunting-prompts`) and share a **job posting link**, **pasted job description**, or **both**:

> "Tailor my CV for this posting: https://jobs.example.com/..."
>
> "Tailor my resume for this role: [Job Title] at [Company] — [paste job description]"

## CLI Commands

```bash
# Workspace & agent setup
uv run pitwall init
uv run pitwall agent-setup
uv run pitwall agent-status
uv run pitwall validate-master

# Fetch & inspect a public job posting URL (with SSRF protection)
uv run pitwall fetch-jd "https://jobs.example.com/backend-engineer"

# Scaffold, verify & build an application
uv run pitwall new --company "Acme Corp" --role "Backend Engineer" --lang en --doc-label Resume
uv run pitwall verify 2026-12/acme-corp_backend-engineer
uv run pitwall build acme-corp --fit-score "85% — Strong Fit"

# Status tracking & analytics
uv run pitwall set-status acme-corp --status sent --notes "Applied via LinkedIn"
uv run pitwall list --status sent --min-fit 80 --sort fit
uv run pitwall stats
uv run pitwall sync-index
uv run pitwall export-drive

# Launch PitWall dashboard (http://127.0.0.1:8765)
uv run pitwall ui
uv run pitwall install-launcher   # Linux desktop shortcut + 'pitwall' command

# Race Control helpers (scan session continuity, publish results, blockers)
uv run pitwall scan-session --title "Job Scan — 2026-12-29 (LinkedIn, Indeed)"
uv run pitwall scan-save --json-file /tmp/pitwall_scan.json
uv run pitwall scan-mark --job-id <ID> --state applied --app-id 2026-12/acme_role
uv run pitwall scan-blocker --kind login --title "Sign in to Portal" --url "https://..." --wait
uv run pitwall scan-show

# Optional strictly read-only IMAP email sync (credentials in ~/.config/pitwall/email.env, chmod 600)
uv run pitwall email-setup
uv run pitwall email-test
uv run pitwall email-sync --days 14 --dry-run
uv run pitwall email-review
```

## Security & Responsible Use

- **Local-only security**: The PitWall dashboard binds to `127.0.0.1`, enforces `Host`/`Origin`/`Sec-Fetch-Site` + per-boot CSRF token checks on all `POST`/`PATCH` calls, caps request bodies at 2 MB, runs custom agent commands strictly as `argv` lists (`shell=False`), blocks private/loopback/metadata IPs in `fetch-jd`, and keeps email sync strictly read-only. See [SECURITY.md](SECURITY.md).
- **Respect job board Terms of Service**: Always use your own judgment when scanning or applying on third-party platforms. `pitwall` never bypasses logins, CAPTCHAs, or anti-bot checks — it pauses via Pit-Stop alerts so you can handle them directly.

## Project Layout

```text
pitwall/
├── AGENTS.md / CLAUDE.md         # Agent-agnostic operating rules & CLI guide
├── pitwall.example.toml        # Configuration template (copy to pitwall.toml)
├── data/
│   └── master_cv.example.yaml    # Bilingual Master CV template (copy to data/master_cv.yaml)
├── applications/                 # Local-only applications, tracker.xlsx, index.csv (gitignored)
├── src/pitwall/                # Config, schema, verifier, renderers, tracker, UI server, CLI
├── .agents/skills/               # AI agent tailoring & job-hunting skills
├── tests/                        # Automated pytest suite (uses example fixture)
├── SECURITY.md                   # Security model & vulnerability reporting
├── CONTRIBUTING.md               # Dev setup & adding new agent presets
└── LICENSE                       # MIT License
```

## License

MIT — see [LICENSE](LICENSE).
