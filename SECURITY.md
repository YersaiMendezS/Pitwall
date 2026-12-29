# Security Policy

## Local-First Security Model

`cv-tailor` is designed to run locally on a single user's machine:

- **Dashboard CSRF & Origin Protection**: `cv-tailor ui` binds to `127.0.0.1` by default, validates `Host`, `Origin`, and `Sec-Fetch-Site`, requires `Content-Type: application/json` plus a per-boot `X-CV-Tailor-Token` header on all `POST`/`PATCH` endpoints, caps request bodies at 2 MB, and serves files under `/files/` with path-traversal protection and `X-Content-Type-Options: nosniff`.
- **Safe Subprocess Execution**: Pluggable CLI agent commands execute as `argv` lists with `shell=False` — job descriptions and prompts are never interpolated into a shell.
- **Strictly Read-Only IMAP**: Email sync uses `IMAP4_SSL` with `readonly=True` and `BODY.PEEK[...]`. Credentials are stored outside the repository in `~/.config/cv-tailor/email.env` with `chmod 600`.
- **SSRF Guard**: `cv-tailor fetch-jd` blocks localhost, private LAN, link-local, and metadata IP ranges before requesting and across redirects.
- **Personal Data Isolation**: `data/master_cv.yaml`, `cv-tailor.toml`, `applications/`, and `*.env` are gitignored so personal data stays local.

## Reporting a Vulnerability

Please do **not** open a public issue for security vulnerabilities. Instead, report issues privately via GitHub Security Advisories on this repository so they can be triaged and patched before public disclosure.
