# CV Tailoring Rubric & Guardrails

## 1. Strict Truthfulness Rules (Non-Negotiable)

- **Zero Fabrication**: Never invent employers, job titles, dates, degrees, certifications, tools, libraries, or quantitative metrics (e.g., never add "reduced latency by 40%" unless that exact metric exists in `master_cv.yaml`).
- **Exact Immutable Facts**:
  - `contact.full_name` must match `personal.full_name` in `data/master_cv.yaml` verbatim.
  - `company`, `institution`, `issuer`, `start_date`, `end_date`, and certification `date` must match `master_cv.yaml` verbatim.
- **Bullet Traceability**: Every tailored bullet must carry the `source_bullet_id` of the Master CV bullet it derives from.
  - **Allowed**: Reordering bullets by relevance, tightening prose for conciseness, emphasizing the verified technology or responsibility from that bullet that aligns with the JD, and translating accurately between EN and ES.
  - **Forbidden**: Adding technologies, responsibilities, or outcomes that are not supported by the source bullet / role in `master_cv.yaml`.
- **Skills Allowlist**: Every item in `tailored_cv.yaml -> skills` must match a canonical skill name or declared alias in `master_cv.yaml`. If a JD asks for Docker, AWS, or Kubernetes and they are not in `master_cv.yaml`, **do not add them** — document them transparently in `report.md` under **Honest Skill Gaps**.
- **Conditional Projects**: Respect `include_by_default: false` and `usage_note` on `projects` in `master_cv.yaml`. Only include optional projects when they materially strengthen alignment with the JD or when the user asks.

## 2. Bilingual Conventions (EN vs. ES)

- **English (`en`)**:
  - Use strong past-tense action verbs for completed roles (`Designed`, `Engineered`, `Built`, `Debugged`, `Delivered`, `Optimized`, `Collaborated`).
  - Keep concise, active, subject-omitted resume style (no "I" or "My").
- **Spanish (`es`)**:
  - Use crisp first-person preterite (`Diseñé`, `Desarrollé`, `Optimicé`, `Depuré`, `Colaboré`) or infinitive/nominal resume phrasing consistently across all bullets.
  - Preserve standard English technical terms used in LATAM/Mexican tech hiring (`Clean Architecture`, `CQRS`, `CI/CD`, `Server-Side Rendering (SSR)`, `REST APIs`, `Azure DevOps`, `Pull Requests`) while keeping all prose, headings, locations, and status notes in natural, properly accented Spanish (`Ingeniería`, `Educación`, `Habilidades Técnicas`, `Ciudad de México`).
  - Preserve the exact spelling and accents (or lack thereof) of `personal.full_name` from `master_cv.yaml`.

## 3. Header Title, Narrative Summary & Section Ordering

- **Header Title (`headline`)** — see [header_title_rules.md](./header_title_rules.md):
  - Must be a **single, clean, standard role title** (e.g., `Software Engineer`, `Ingeniero de Software`, `.NET Developer`, `Desarrollador Backend`).
  - Strip all seniority/level modifiers (`Senior`, `Junior`, `Jr.`, `Trainee`, `Intern`, `Becario`, `Associate`, `I/II/III`).
  - NEVER use pipes (`|`), slashes (`/`), or append lists of technologies to the header title.
- **Professional Summary (`summary`) — Human Narrative, NOT a Skill List**:
  - Write **2–3 natural, human sentences** (~240–390 chars) describing:
    1. **Who the candidate is & core focus** (e.g., recent Software Engineering graduate focused on building reliable backend systems, internal platforms, and clean web applications).
    2. **How he works & the value he brings** (e.g., collaborating in Agile teams, debugging operational issues, writing maintainable tested code, translating business requirements into clear technical solutions).
    3. **Alignment with the target company's mission/domain + differentiator** (e.g., bilingual English C1, proactive self-learner, security/networking foundation when relevant).
  - **Anti-pattern to AVOID**: Do NOT list 6–10 technologies separated by commas in the summary — that duplicates the Technical Skills section right underneath and feels robotic. Mention at most 1–2 broad technical domains naturally if they anchor the narrative.
- **Section Ordering (`section_order`)**:
  - `skills_first` *(default for technical & software engineering roles, < 3 yrs full-time)*: Place **Skills before Experience**, keeping Skills compact (**4–5 lines maximum**) so Experience starts in the upper half of page 1.
  - `experience_first` *(for non-technical/operational roles or 3+ yrs full-time experience)*: Place **Experience before Skills**.

## 4. One-Page Density Budget

Target a balanced, readable **single US Letter page** (enforced automatically by `cv-tailor build`):
- **Header Title**: Single clean role title (10–35 chars).
- **Summary**: 2–3 narrative sentences (~240–390 chars).
- **Skills**: 4–5 compact lines max, ordered by JD priority (omit irrelevant categories unless they genuinely differentiate).
- **Experience**: Include all relevant formal roles from `master_cv.yaml`, with **3–4 bullets** on the most relevant roles and **2–3 bullets** on less relevant roles (target 9–11 bullets total across experience).
- **Education & Certifications**: Keep relevant degrees from `master_cv.yaml`; prioritize the most relevant certifications.

## 5. Cover Letter Guidelines

- **Length**: 1 page (3–4 short paragraphs: Opening + 1–2 Evidence Paragraphs + Closing; ~220–320 words total).
- **Substance over fluff**: Reference the specific company and role title, cite 2–3 concrete verified experiences from `master_cv.yaml` that map directly to the JD's top requirements, and mention bilingual (EN/ES) & immediate availability when relevant.
- **No fabrication**: Do not claim experience with missing JD requirements; if addressing a gap, frame it honestly as fast ramp-up grounded in adjacent verified fundamentals (e.g., strong SQL Server/PostgreSQL foundation).

## 6. `tailored_cv.yaml` Skeleton Reference

```yaml
meta:
  company: "Acme Corp"
  role_title: "Junior .NET Backend Developer"
  language: "en"
  date: "2026-11-26"
  job_url: ""

section_order: "skills_first"  # or "experience_first"

contact:
  full_name: "Alex Rivera"
  email: "alex.rivera@example.com"
  phone: "+1 555 010 2030"
  location: "Austin, TX, USA"
  links:
    portfolio: "https://alexrivera.example.dev/"
    github: "https://github.com/alexrivera-dev"
    linkedin: "https://www.linkedin.com/in/alexrivera-dev"

headline: ".NET Developer"
summary: "Recent Software Engineering graduate focused on building maintainable backend services and reliable internal platforms..."

skills:
  - category: "Backend & .NET"
    items: ["C#", ".NET", "ASP.NET Core", "Entity Framework Core", "RESTful APIs"]

experience:
  - source_id: "exp_northstar"
    company: "Northstar Logistics Systems"
    project: "Operations Management Platform"
    title: "Software Developer (Intern)"
    location: "Hybrid (Austin, TX, USA)"
    start_date: "2025-09"
    end_date: "2026-05"
    bullets:
      - source_bullet_id: "north_01"
        text: "..."

projects: []

education:
  - source_id: "edu_state_bs"
    institution: "Metro State Technological University"
    degree: "B.S. in Software Engineering and Management"
    location: "Austin, TX, USA"
    start_date: "2024-09"
    end_date: "2026-04"
    status: "Graduated"

certifications:
  - source_id: "cert_sfc"
    name: "Scrum Fundamentals Certified (SFC)"
    issuer: "SCRUMstudy"
    date: "2025-05"

languages:
  - name: "Spanish"
    level: "Native"
  - name: "English"
    level: "C1 Advanced"
```
