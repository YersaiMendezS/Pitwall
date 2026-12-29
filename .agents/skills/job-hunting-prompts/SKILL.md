---
name: job-hunting-prompts
description: >-
  Bilingual (EN/ES) job-hunting toolkit extending cv-tailor with 7 recruiter-grade
  workflows grounded in data/master_cv.yaml and strict zero-fabrication guardrails:
  (1) results-oriented CV bullet rewriting, (2) ATS and 2026 sector keyword
  optimization, (3) LinkedIn headline and 2-line value-proposition summary,
  (4) impact-oriented cover letters, (5) quick per-offer CV adaptation,
  (6) post-application LinkedIn recruiter outreach messages, and (7) first-call
  interview prep (5 STAR answers + 3 smart questions). Use whenever the user asks
  for LinkedIn headlines/summaries, recruiter outreach messages, interview prep /
  STAR answers, ATS keyword audits, or results-focused CV/cover letter coaching
  in English or Spanish.
---

# Job-Hunting Prompts (Bilingual EN / ES)

Workspace root: project repository root (current working directory)
Master CV source of truth: `data/master_cv.yaml`
Original EN/ES prompt reference: [references/prompt_catalog.md](./references/prompt_catalog.md)

Companion skill rules to respect whenever editing or critiquing CV/cover letter content:
- [../cv-tailor/SKILL.md](../cv-tailor/SKILL.md) — Full tailoring, verification, PDF/DOCX build, Drive export, and tracker workflow.
- [../cv-tailor/references/header_title_rules.md](../cv-tailor/references/header_title_rules.md) — Strict CV header title rules.
- [../cv-tailor/references/tailoring_rubric.md](../cv-tailor/references/tailoring_rubric.md) — Zero-fabrication truthfulness rules, narrative summary rules, section ordering, and bilingual conventions.

---

## Core Guardrails (Apply to ALL 7 Workflows)

1. **Read Verified Context First**
   - Always read `data/master_cv.yaml` before drafting anything.
   - If the request targets an existing application under `applications/YYYY-MM/<company>_<role>/`, also read its `job_description.md`, `tailored_cv.yaml`, and `report.md` (when present) so outreach, interview prep, and rewrites stay 100% consistent with what was submitted.
2. **Strict Zero-Fabrication Rule**
   - Never invent percentages, time saved, revenue/user numbers, companies, job titles, dates, degrees, certifications, or unverified technical skills.
   - When a workflow asks for quantifiable impact (Prompt 1) or sector keywords (Prompt 2), **never fabricate numbers or inject missing tools** into CV bullets. Instead:
     - Emphasize verified scope, engineering rigor, and real outcomes from `master_cv.yaml`.
     - Explicitly ask the user for any real metrics worth adding (e.g., team size, deployment cadence, latency/load improvements), and if confirmed, update `data/master_cv.yaml` and run `uv run cv-tailor validate-master`.
     - List missing high-value JD/industry keywords honestly under **Skill Gaps / Learning Priorities**.
3. **Bilingual Conventions (EN / ES)**
   - Match the language of the user's request or the target job posting (`en` or `es`). If the user asks for both, deliver both cleanly.
   - Preserve the exact spelling and accents (or lack thereof) of `personal.full_name` from `master_cv.yaml`.
   - In Spanish, use natural, properly accented prose while keeping standard English technical terms used in LATAM/Mexican tech hiring (`Clean Architecture`, `CQRS`, `CI/CD`, `REST APIs`, `Azure DevOps`, `Pull Requests`, `SSR`).

---

## The 7 Workflows

### A. CV & Cover Letter Workflows (Integrated with `cv-tailor`)

#### 1. Rewrite with Results / Reescribir con resultados
- **Goal**: Act as a senior recruiter auditing the candidate's CV bullets for `[position]`, turning passive responsibilities into sharp, outcome-focused achievements.
- **Steps**:
  1. Read `master_cv.yaml` (and `<app-dir>/tailored_cv.yaml` if working on an existing application).
  2. Rewrite each target bullet with strong action verbs and clear technical impact/outcomes **strictly grounded in the source bullet** (preserving `source_bullet_id` traceability).
  3. Add a brief **"Metrics to Confirm"** section highlighting 2–4 specific bullets where adding a real number (e.g., number of modules, sprint cadence, build/deploy time saved, Lighthouse score delta) would boost impact — never invent the numbers yourself.

#### 2. Optimize for ATS & 2026 Sector / Optimizar para ATS y el sector
- **Goal**: Audit ATS compatibility and 2026 industry keyword alignment for `[job title]` in `[industry]`.
- **Steps**:
  1. Apply `header_title_rules.md` to recommend the single cleanest CV header title (no pipes, slashes, or seniority tags).
  2. Map high-value 2026 keywords for `[job title]` + `[industry]` against `master_cv.yaml` (`skills`, `aliases`, `experience`, `projects`, `certifications`):
     - **Verified Keywords to Surface**: Already supported in `master_cv.yaml` — show exact phrasing and where to place them (skills category, summary, or specific `source_bullet_id`).
     - **Honest Keyword Gaps**: Common in the sector but absent from `master_cv.yaml` — do NOT add them to the CV; note how to bridge or position adjacent skills honestly.
  3. Flag any ATS formatting risks (if auditing an existing application, confirm `cv-tailor build` ATS extraction and 1-page check pass).

#### 4. Impact-Oriented Cover Letter / Carta de presentación orientada a impacto
- **Goal**: Write a concise, compelling cover letter for `[company]` connecting the candidate's verified experience to a concrete need of the role.
- **Steps**:
  1. Follow the cover letter rules in `tailoring_rubric.md` (1 page, 3–4 short paragraphs, ~220–320 words, zero fluff, zero fabrication).
  2. Anchor on 2–3 verified projects/roles from `master_cv.yaml` that directly address the company's real technical or operational need.
  3. If building deliverables for an application folder, write `<app-dir>/cover_letter.yaml` and run `.venv/bin/cv-tailor build "<app-dir>"` via the `cv-tailor` skill. Otherwise deliver the ready-to-use letter directly in chat.

#### 5. Quick Adaptation per Offer / Adaptación rápida por oferta
- **Goal**: Adapt the candidate's CV to a pasted job description, prioritizing action verbs, verified outcomes, and role alignment.
- **Routing**:
  - **Default (full deliverables)**: Delegate to the full `cv-tailor` skill workflow (`new` → `tailored_cv.yaml` + `cover_letter.yaml` + `report.md` → `.venv/bin/cv-tailor build`) so PDF/DOCX, truthfulness verification, ATS checks, Drive export, and tracker updates all run automatically.
  - **Chat-only quick draft** (only if the user explicitly asks for a quick text draft without building files): Produce the adapted summary, prioritized skills, and tailored bullets strictly from `master_cv.yaml`, obeying `header_title_rules.md` and `tailoring_rubric.md`.

---

### B. LinkedIn, Outreach & Interview Prep Workflows

#### 3. Irresistible LinkedIn Headline & Summary / Titular irresistible de LinkedIn
- **Goal**: Craft a recruiter-magnet LinkedIn headline and crisp 2-line value-proposition summary grounded in `master_cv.yaml`.
- **Steps**:
  1. Confirm target focus (or, if unspecified, provide 2–3 tailored options aligned with the candidate's `target_roles` and core tracks in `master_cv.yaml`).
  2. For each option, provide:
     - **Headline** (≤ 220 characters; unlike the singular CV header rule, LinkedIn headlines can pair the core title with 2–3 verified stack/differentiator keywords like `C# / .NET`, `SQL`, `English C1`).
     - **2-Line Value Proposition Summary** (punchy opening hook that reads cleanly before LinkedIn's "See more" cutoff, highlighting who the candidate is, what problems they solve, and their key differentiators from `master_cv.yaml`).
     - Optional: a compact **About** paragraph (3–4 short lines) if the user asks for the full LinkedIn About section.

#### 6. Recruiter Outreach Message / Mensaje de acercamiento a reclutadores
- **Goal**: Write a short, professional LinkedIn message to contact a recruiter or hiring manager after applying.
- **Steps**:
  1. Read `<app-dir>/job_description.md`, `<app-dir>/report.md`, and `<app-dir>/tailored_cv.yaml` if an application folder exists; otherwise use the JD details provided + `master_cv.yaml`.
  2. Deliver **two copy-ready variants** in the target language:
     - **Connection Request Note** (strictly **≤ 300 characters**, personalized with role + company + 1 verified match).
     - **Post-Application Direct Message / InMail** (**70–110 words**): brief context that the candidate applied, 1–2 concrete verified matches from `master_cv.yaml`, and a polite, low-pressure CTA.
  3. **Save when tied to an application**: If a matching folder exists under `applications/YYYY-MM/<company>_<role>/`, write the messages to `<app-dir>/outreach.md` and share both the copy-ready text and a `file://` link.

#### 7. Prep for the First Call / Preparación para la primera llamada
- **Goal**: Prepare **5 STAR answers** for common first-call / screening questions and **3 smart questions** to ask the interviewer.
- **Steps**:
  1. Read `master_cv.yaml` and, if tied to a specific application, `<app-dir>/job_description.md`, `<app-dir>/tailored_cv.yaml`, and `<app-dir>/report.md`.
  2. Build **5 tailored STAR answers** (Situation, Task, Action, Result) covering high-probability first-call questions for the role (e.g., technical problem/debugging, teamwork & Agile collaboration, architecture/delivery ownership, learning a new stack quickly, and handling a challenge or trade-off):
     - Ground every story in real verified experiences, projects, and certifications from `master_cv.yaml`.
     - Keep each answer concise enough to speak naturally in **60–90 seconds**.
     - If `report.md` lists notable skill gaps, include a short **"Honest Gap Framing"** note showing how to address them confidently without bluffing.
  3. Write **3 smart, role-specific questions** the candidate can ask the recruiter or hiring manager (covering team engineering practices, 30/60/90-day expectations, and product/domain priorities).
  4. Append a quick **Logistics Cheat Sheet** pulled directly from `master_cv.yaml` (availability, work authorization, relocation/work-mode flexibility, bilingual C1 English, and salary expectation reminder).
  5. **Save when tied to an application**: If a matching folder exists under `applications/YYYY-MM/<company>_<role>/`, save the full guide to `<app-dir>/interview_prep.md` and provide a `file://` link alongside a concise summary.

---

## Verification Checklist

Before delivering any output from this skill:
- Every mentioned employer, date, project, certification, and skill exists in `data/master_cv.yaml`.
- No metric, percentage, or timeframe was fabricated.
- Language matches the user/JD (`en` or `es`) and `personal.full_name` matches `master_cv.yaml` verbatim.
- Connection request notes (Prompt 6) are strictly ≤ 300 characters.
- Application-specific outreach (`outreach.md`) or interview prep (`interview_prep.md`) is saved in the matching `<app-dir>/` when that folder exists.
