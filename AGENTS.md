# AGENTS.md — Instructions for AI Coding Agents

`pitwall` is a local-first, bilingual (EN/ES) resume and cover-letter tailoring toolkit with programmatic truthfulness verification, PDF/DOCX export, and the PitWall dashboard.

## Core Rules (Non-Negotiable)

1. **Source of Truth**: Always read `data/master_cv.yaml` before tailoring CVs, cover letters, outreach, or interview prep.
2. **Zero Fabrication**: Never invent employers, titles, dates, degrees, certifications, metrics, or skills not present in `data/master_cv.yaml`. Put missing JD requirements under **Honest Skill Gaps** in `report.md`.
3. **Privacy**: `data/master_cv.yaml`, `pitwall.toml`, and `applications/` contain personal data and are gitignored. Never copy `personal.gender` or `personal.date_of_birth` into rendered resumes or cover letters.
4. **No Login / CAPTCHA Bypass**: When scanning or applying to job sites, never solve, wait out, or bypass CAPTCHAs, login walls, or anti-bot gates. Pause and notify the user via `pitwall scan-blocker --wait`.
5. **Read-Only Email**: Email sync is strictly read-only (`readonly=True`, `BODY.PEEK`). Never send, reply, delete, or alter unread flags.

## Standard Workflows

Read the full skill guides when relevant:
- `.agents/skills/pitwall/SKILL.md` — Tailoring, verification, PDF/DOCX build, and tracker workflow.
- `.agents/skills/job-hunting-prompts/SKILL.md` — Bullet rewrites, ATS audits, LinkedIn copy, outreach, and STAR interview prep.

### Tailoring a Job Application
```bash
uv run pitwall new --company "<Company>" --role "<Role>" --lang <en|es> [--doc-label CV|Resume] [--job-url "<URL>"]
# Write tailored_cv.yaml, cover_letter.yaml, report.md, and job_description.md into the created folder
uv run pitwall verify "<app-dir>"
uv run pitwall build "<app-dir>" --fit-score "<XX% — Label>"
```

### PitWall Race Control (Scan → Apply → Resume)
1. **Register & rename scan session immediately** so follow-up Apply / Continue actions resume the same conversation:
   ```bash
   uv run pitwall scan-session --title "Job Scan — YYYY-MM-DD (LinkedIn, Indeed)"
   ```
2. **Publish scan results** before ending a scan turn:
   ```bash
   uv run pitwall scan-save --json-file /tmp/pitwall_scan.json
   ```
3. **Pause on login/CAPTCHA/questionnaire blockers**:
   ```bash
   uv run pitwall scan-blocker --kind <login|questionnaire|captcha|manual_input> --url "<URL>" --title "<Short Title>" --message "<Details>" --wait
   ```
4. **Mark submitted applications**:
   ```bash
   uv run pitwall scan-mark --job-id <JOB_ID> --state applied --app-id "<YYYY-MM/company_role>"
   uv run pitwall set-status "<YYYY-MM/company_role>" --status sent --notes "Applied via <Platform>"
   ```

## Development & Tests

```bash
uv run pitwall validate-master --master data/master_cv.example.yaml
uv run pytest -q
```
