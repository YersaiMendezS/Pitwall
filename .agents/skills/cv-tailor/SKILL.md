---
name: cv-tailor
description: >-
  Tailors a candidate's bilingual (EN/ES) resume and cover letter to a
  specific job posting (from pasted text, a job posting URL, or both) using
  data/master_cv.yaml, enforces strict programmatic truthfulness guardrails,
  writes a job-fit & keyword gap report, and builds ATS-friendly PDF + DOCX
  outputs inside an organized application folder. Use whenever the user shares
  a job posting link or description or asks to tailor, customize, or generate a
  CV, resume, or cover letter for a role.
---

# CV Tailor Workflow

Workspace root: project repository root (current working directory)
Master CV source of truth: `data/master_cv.yaml`

Before drafting tailored content, read:
- [references/header_title_rules.md](./references/header_title_rules.md) for strict CV header title selection rules.
- [references/tailoring_rubric.md](./references/tailoring_rubric.md) for strict truthfulness rules, narrative summary guidelines, section ordering, bilingual conventions, and 1-page density targets.

## Procedure

1. **Read the Master CV**
   - Always read `data/master_cv.yaml` first.
   - Never rely on memory or invent facts, companies, dates, titles, degrees, certifications, metrics, or skills that are not in `master_cv.yaml`.
   - Respect `include_by_default: false` and `usage_note` on entries under `projects:`.
   - `personal.gender` and `personal.date_of_birth` are stored exclusively for job-portal form autofills and must **never** be copied into `tailored_cv.yaml` or rendered resumes/cover letters.

2. **Ingest the Job Posting (URL, Pasted Text, or Both)**
   - **If the user provided both a URL and pasted text**: use the pasted text as the JD source and preserve the URL in `--job-url`.
   - **If the user provided a URL only (no pasted JD text)**:
     1. First, if the `brave-devtools` MCP server is available, call `list_pages` to check whether the user already has that job posting open in Brave (ideal for logged-in portals like LinkedIn, Indeed, or OCCMundial). If found, `select_page` + `take_snapshot` to read the clean rendered posting.
     2. Otherwise, either open it in Brave (`new_page` + `take_snapshot`) OR run the CLI fetcher for public career/ATS pages:
        ```bash
        uv run cv-tailor fetch-jd "<URL>" --json
        ```
        (Note: direct HTTP fetching needs outbound network access; if `fetch-jd` returns `needs_browser`, fall back to `brave-devtools`.)
     3. **Strict Login / Anti-Bot Guardrail**: If the URL hits a login wall, paywall, or CAPTCHA / "verify you are human" check, **STOP immediately** — never attempt to solve, wait out, or bypass it. Let the user know it is gated so they can sign in/verify in their visible Brave tab (and say "ready") or paste the JD text.
   - Extract **Company**, **Job Title**, **Job URL** (if provided), **Language** (`en` or `es`), **Document Label** (`CV` or `Resume` — match what the job posting explicitly asks for regardless of language, defaulting to `CV`), plus optional **Location**, **Work Mode** (`Remote`/`Hybrid`/`On-site`), and **Salary**.
   - If the user explicitly requests a language or document label (`CV` vs `Resume`), honor it. Otherwise match the primary prose language of the job description and the posting's requested document term.
   - If either Company or Job Title is missing, ask briefly before finalizing filenames (or use a sensible placeholder only if the user asks to proceed immediately).

3. **Scaffold the Application Folder**
   - Run:
     ```bash
     uv run cv-tailor new --company "<Company>" --role "<Role Title>" --lang <en|es> [--doc-label <CV|Resume>] [--job-url "<URL>"] [--location "<Loc>"] [--work-mode "<Mode>"] [--salary "<Salary>"]
     ```
     (Or, for a public URL when using the CLI directly: `.venv/bin/cv-tailor new --job-url "<URL>" --fetch`.)
   - This creates a month-grouped folder under `applications/YYYY-MM/<company>_<role>/`.
   - Save the complete clean job description into `<app-dir>/job_description.md`.

4. **Analyze the JD & Author Tailored Artifacts**
   - Write three files inside `<app-dir>/`:
     - `tailored_cv.yaml`: Valid `TailoredCV` matching the schema in `src/cv_tailor/schema.py`.
       - Apply **Header Title Rules** (`references/header_title_rules.md`): clean, singular role title (no pipes `|`, no slashes `/`, no skill lists, no seniority/Trainee/Junior/Senior tags; fall back to `Software Engineer` / `Ingeniero de Software` for Trainee/Graduate/messy titles).
       - Apply **Narrative Summary Rules**: write a genuine 2–3 sentence professional summary describing who the candidate is, how they work, the problems they solve, and why they fit the company's domain — **never** a comma-separated skill list duplicating the Technical Skills section.
       - Apply **Section Ordering Rules**: set `section_order: "skills_first"` (default for technical roles <3 yrs, keeping Skills to 4–5 compact lines max) or `section_order: "experience_first"` (for non-technical/operational roles or 3+ yrs full-time experience).
       - Every experience/project/education/certification MUST reference its exact `source_id`, every bullet MUST reference its exact `source_bullet_id`, and every skill MUST exist in `master_cv.yaml` (`skills` names or `aliases`).
     - `cover_letter.yaml`: Valid `CoverLetter` matching the same company, role, date, and language, connecting the candidate's verified experience to the role's key needs.
     - `report.md`: Job-Fit & Keyword Gap Report containing:
       - Role metadata, **Recommended Header Title + rule applied**, **Section Order**, and overall Fit Score (e.g., `82% — Strong Fit`)
       - Requirement-by-Requirement Keyword Match Table (`JD Requirement | Status | Master CV Evidence | Where Addressed`)
       - **Honest Skill Gaps & Positioning** (explicitly listing missing/partial requirements — never fabricated — with advice on how to address them in screening/interviews)
       - **Tailoring Rationale** (what was prioritized, reordered, or trimmed)

5. **Build, Verify & Audit**
   - Run:
     ```bash
     uv run cv-tailor build "<app-dir>" --fit-score "<Fit Score>" [--doc-label <CV|Resume>]
     ```
   - This automatically:
     1. Runs programmatic truthfulness verification (`verify_tailored_cv` + `verify_cover_letter`).
     2. Renders clean ATS-friendly PDF + DOCX for both Resume/CV and Cover Letter into `<app-dir>/dist/` (removing stale files if renamed).
     3. Runs `pypdf` ATS text-extraction, Unicode/accent check, and **1-page fit check**.
     4. Exports final deliverables to the configured `export_dir` in `cv-tailor.toml` (when `export_enabled = true` and any cloud mount check passes).
     5. Updates `applications/tracker.xlsx` + `applications/index.csv` (and syncs the Drive tracker).
   - **If verification fails**:
     - *Unverified skill*: remove it from `tailored_cv.yaml` and list it under Skill Gaps in `report.md` (unless the user confirms they have it and asks you to add it to `master_cv.yaml` first).
     - *2-page overflow*: tighten summary and bullet phrasing or trim the least relevant bullet(s), then re-run `build` until it passes cleanly on **1 page** (only use `--allow-multipage` if the user explicitly requests 2 pages).

6. **Deliver Results**
   - Reply concisely with clickable `file://` links to:
     - Local Resume/CV PDF & DOCX (`<app-dir>/dist/...`) and Google Drive export path
     - Cover Letter PDF & DOCX (`<app-dir>/dist/...`)
     - Job-Fit & Keyword Gap Report (`<app-dir>/report.md`)
   - Highlight the Fit Score, the top 2–3 tailoring highlights, and any notable skill gaps to prepare for.
   - Remind the user they can track/update statuses anytime in `applications/tracker.xlsx` or `cv-tailor ui`.

## Updating the Master CV

When the user mentions a new job, project, metric, certification, or skill:
1. Update `data/master_cv.yaml` (keeping both `en` and `es` fields populated and unique IDs).
2. Run `uv run cv-tailor validate-master` to verify schema integrity.

## Email Sync & Status Triage (Strictly Read-Only)

**Strict Boundary**: Email access is **strictly read-only** (IMAP `readonly=True` + `BODY.PEEK`). Never send, reply to, forward, draft, delete, or modify emails on the user's behalf.

When the user asks to check their email for job application updates or sync the dashboard:
1. Run read-only email sync (note: requires outbound IMAP network access to `imap.gmail.com:993`):
   ```bash
   uv run cv-tailor email-sync --json
   ```
   (Use `--dry-run` first if the user wants a preview before touching `status.yaml` or `.email_queue.json`.)
2. Safe forward confirmations (`received` / `viewed`) with high confidence are auto-applied to `status.yaml`, `tracker.xlsx`, `index.csv`, and Google Drive.
3. Inspect any pending review items (`in_process`, `interview`, `offer`, `not_selected`, ambiguous multi-role matches, or untracked external applications) via:
   ```bash
   uv run cv-tailor email-review --json
   ```
4. Present a concise summary of auto-applied updates and pending items to the user, and only run `email-review --approve <ID>` / `--dismiss <ID>` after the user confirms (or let them click **Approve / Add to Dashboard** in `cv-tailor ui`).
