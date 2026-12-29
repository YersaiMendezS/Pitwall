"""Fetch and cleanly extract job descriptions from public job posting URLs."""

from __future__ import annotations

import html as html_lib
import ipaddress
import json
import re
import socket
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel

from cv_tailor.formatting import DocLabel, Lang, infer_platform

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

ES_MARKERS = {
    "experiencia",
    "requisitos",
    "conocimientos",
    "desarrollo",
    "desarrollador",
    "ingeniero",
    "habilidades",
    "responsabilidades",
    "ofrecemos",
    "buscamos",
    "vacante",
    "puesto",
    "trabajo",
    "equipo",
    "para",
    "con",
    "los",
    "las",
    "del",
    "una",
    "modalidad",
    "horario",
    "prestaciones",
    "funciones",
    "inglés",
    "español",
}

EN_MARKERS = {
    "experience",
    "requirements",
    "responsibilities",
    "qualifications",
    "skills",
    "developer",
    "engineer",
    "position",
    "role",
    "team",
    "working",
    "using",
    "build",
    "develop",
    "strong",
    "ability",
    "with",
    "the",
    "and",
    "for",
    "our",
    "you",
    "will",
    "benefits",
    "preferred",
}

BLOCK_PHRASES = (
    "verify you are human",
    "verify that you are human",
    "checking if the site connection is secure",
    "attention required! | cloudflare",
    "just a moment...",
    "please complete the security check",
    "unusual traffic from your computer",
    "access denied",
    "sign in to view",
    "sign in to continue",
    "join now to see",
    "inicia sesión para continuar",
    "inicia sesión para ver",
)

AUTH_URL_HINTS = ("/authwall", "/login", "/signin", "/sign-in", "/checkpoint/challenge")


class FetchedJob(BaseModel):
    url: str
    status: Literal["ok", "needs_browser", "blocked"]
    reason: str = ""
    company: str = ""
    role_title: str = ""
    location: str = ""
    work_mode: str = ""
    salary: str = ""
    platform: str = ""
    language: Lang = "en"
    doc_label: DocLabel | None = None
    description_md: str = ""
    extraction_method: Literal["json_ld", "html_semantic", "none"] = "none"


def detect_language(text: str) -> Lang:
    """Detect whether a job posting is primarily English or Spanish."""
    tokens = re.findall(r"[a-záéíóúñü]+", text.lower())
    if not tokens:
        return "en"
    es_hits = sum(1 for tok in tokens if tok in ES_MARKERS)
    en_hits = sum(1 for tok in tokens if tok in EN_MARKERS)
    return "es" if es_hits > en_hits else "en"


def detect_doc_label(text: str) -> DocLabel | None:
    """Detect whether a job posting asks for a 'Resume' or 'CV'."""
    lowered = text.lower()
    resume_hits = len(re.findall(r"\br[eé]sum[eé]s?\b", lowered))
    cv_hits = len(re.findall(r"\b(?:c\.?v\.?|curr[ií]culum(?:\s+vitae)?)\b", lowered))
    if resume_hits > cv_hits:
        return "Resume"
    if cv_hits > resume_hits:
        return "CV"
    return None


def detect_work_mode(text: str) -> str:
    """Heuristically infer work mode (Hybrid / Remote / On-site) from JD text."""
    lowered = text.lower()
    if re.search(r"\b(?:hybrid|h[ií]brido|h[ií]brida)\b", lowered):
        return "Hybrid"
    if re.search(r"\b(?:remote|remoto|remota|telecommute|work from home|home office)\b", lowered):
        return "Remote"
    if re.search(r"\b(?:on-?site|presencial|in-?office)\b", lowered):
        return "On-site"
    return ""


def _extract_salary_from_json_ld(job: dict[str, Any]) -> str:
    sal = job.get("baseSalary")
    if isinstance(sal, dict):
        currency = str(sal.get("currency") or "").strip()
        val = sal.get("value")
        if isinstance(val, dict):
            min_v = val.get("minValue")
            max_v = val.get("maxValue")
            single_v = val.get("value")
            unit = str(val.get("unitText") or "").strip().lower()
            if min_v is not None and max_v is not None:
                rng = f"{min_v}-{max_v}"
            elif single_v is not None:
                rng = str(single_v)
            else:
                rng = ""
            if rng:
                parts = [p for p in (currency, rng, f"/{unit}" if unit else "") if p]
                return " ".join(parts).replace(" /", "/")
        elif val is not None:
            return f"{currency} {val}".strip()
    elif isinstance(sal, str):
        return _clean_inline_text(sal)
    return ""


def _clean_inline_text(text: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def _html_fragment_to_markdown(fragment: str) -> str:
    """Convert an HTML fragment (e.g., from JSON-LD or a semantic container) into clean Markdown."""
    unescaped = html_lib.unescape(fragment)
    soup = BeautifulSoup(unescaped, "lxml")

    for tag in soup(["script", "style", "noscript", "iframe", "svg", "nav", "footer", "aside", "form", "button"]):
        tag.decompose()

    blocks: list[str] = []
    body = soup.body or soup

    def _walk(node: Tag) -> None:
        for child in node.children:
            if not isinstance(child, Tag):
                raw = _clean_inline_text(str(child))
                if raw and node.name in ("body", "div", "section", "main", "article"):
                    blocks.append(raw)
                continue

            name = child.name.lower()
            if name in ("h1", "h2", "h3", "h4", "h5"):
                txt = _clean_inline_text(child.get_text(" ", strip=True))
                if txt:
                    level = "##" if name in ("h1", "h2") else "###"
                    blocks.append(f"\n{level} {txt}")
            elif name in ("ul", "ol"):
                items = child.find_all("li", recursive=False)
                if not items:
                    items = child.find_all("li")
                for li in items:
                    txt = _clean_inline_text(li.get_text(" ", strip=True))
                    if txt:
                        blocks.append(f"- {txt}")
            elif name == "p":
                txt = _clean_inline_text(child.get_text(" ", strip=True))
                if txt:
                    blocks.append(txt)
            elif name in ("div", "section", "article", "main", "span"):
                # Recurse if it contains structural block children; otherwise emit text once
                has_block_children = child.find(["p", "ul", "ol", "h1", "h2", "h3", "h4", "div", "section", "article"]) is not None
                if has_block_children:
                    _walk(child)
                else:
                    txt = _clean_inline_text(child.get_text(" ", strip=True))
                    if txt:
                        blocks.append(txt)
            elif name == "li":
                txt = _clean_inline_text(child.get_text(" ", strip=True))
                if txt:
                    blocks.append(f"- {txt}")

    _walk(body)

    # Deduplicate consecutive identical lines and normalize blank lines
    cleaned_lines: list[str] = []
    for line in blocks:
        if not line.strip():
            continue
        if cleaned_lines and cleaned_lines[-1] == line:
            continue
        cleaned_lines.append(line)

    md = "\n\n".join(cleaned_lines)
    md = re.sub(r"\n{3,}", "\n\n", md)
    # Tighten consecutive bullet lines
    md = re.sub(r"(?m)(^- .+)\n\n(?=- )", r"\1\n", md)
    return md.strip()


def _find_job_posting_dict(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        raw_type = obj.get("@type")
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        if any(isinstance(t, str) and t.lower() == "jobposting" for t in types):
            return obj
        if "@graph" in obj:
            found = _find_job_posting_dict(obj["@graph"])
            if found:
                return found
        for val in obj.values():
            if isinstance(val, (dict, list)):
                found = _find_job_posting_dict(val)
                if found:
                    return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_job_posting_dict(item)
            if found:
                return found
    return None


def _extract_json_ld_job(soup: BeautifulSoup) -> dict[str, Any] | None:
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            data = json.loads(raw.strip())
        except json.JSONDecodeError:
            continue
        job = _find_job_posting_dict(data)
        if job:
            return job
    return None


def _extract_location_from_json_ld(job: dict[str, Any]) -> str:
    loc = job.get("jobLocation")
    if isinstance(loc, list) and loc:
        loc = loc[0]
    if isinstance(loc, dict):
        addr = loc.get("address", loc)
        if isinstance(addr, dict):
            parts = [
                addr.get("addressLocality"),
                addr.get("addressRegion"),
                addr.get("addressCountry"),
            ]
            clean_parts = [str(p).strip() for p in parts if p and isinstance(p, str)]
            if clean_parts:
                return ", ".join(clean_parts)
        elif isinstance(addr, str):
            return addr.strip()
    if job.get("jobLocationType") == "TELECOMMUTE":
        return "Remote"
    return ""


def _split_title_and_company(raw_title: str, site_name: str = "") -> tuple[str, str]:
    title = _clean_inline_text(raw_title)
    site = _clean_inline_text(site_name)
    if not title:
        return "", site

    # Common patterns: "Role at Company", "Role en Company", "Role - Company", "Role | Company"
    for pattern in (
        r"^(?P<role>.+?)\s+(?:at|en)\s+(?P<company>[^|\-–—]+?)(?:\s*[|\-–—].*)?$",
        r"^(?P<role>.+?)\s+[|\-–—]\s+(?P<company>[^|\-–—]+?)(?:\s*[|\-–—].*)?$",
    ):
        match = re.match(pattern, title, flags=re.IGNORECASE)
        if match:
            role_part = match.group("role").strip()
            comp_part = match.group("company").strip()
            # Avoid treating generic job-board brand names as the employer
            generic_boards = {"linkedin", "indeed", "glassdoor", "occ", "occmundial", "computrabajo", "greenhouse", "lever", "ashby", "workday"}
            if comp_part.lower() in generic_boards:
                return role_part, site if site.lower() not in generic_boards else ""
            return role_part, comp_part

    return title, site


def _detect_block_reason(url: str, title_text: str, visible_text: str) -> str | None:
    lower_url = url.lower()
    if any(hint in lower_url for hint in AUTH_URL_HINTS):
        return "URL redirected to a login or verification wall."

    combined = f"{title_text}\n{visible_text}".lower()
    for phrase in BLOCK_PHRASES:
        if phrase in combined:
            return f"Page appears gated by login or anti-bot verification ('{phrase}')."

    return None


def extract_job_from_html(html: str, url: str) -> FetchedJob:
    """Parse a job posting page into structured metadata and clean Markdown."""
    soup = BeautifulSoup(html, "lxml")
    page_title = _clean_inline_text(soup.title.get_text(" ", strip=True)) if soup.title else ""

    # Tier A: Schema.org JobPosting JSON-LD (cleanest, highest accuracy)
    ld_job = _extract_json_ld_job(soup)
    if ld_job:
        raw_desc = ld_job.get("description") or ""
        desc_md = _html_fragment_to_markdown(str(raw_desc)) if raw_desc else ""
        if len(desc_md) >= 120:
            role_title = _clean_inline_text(str(ld_job.get("title") or ""))
            org = ld_job.get("hiringOrganization")
            company = ""
            if isinstance(org, dict):
                company = _clean_inline_text(str(org.get("name") or ""))
            elif isinstance(org, str):
                company = _clean_inline_text(org)
            location = _extract_location_from_json_ld(ld_job)
            salary = _extract_salary_from_json_ld(ld_job)
            combined_text = f"{role_title}\n{desc_md}"
            lang = detect_language(combined_text)
            work_mode = "Remote" if ld_job.get("jobLocationType") == "TELECOMMUTE" else detect_work_mode(combined_text)
            return FetchedJob(
                url=url,
                status="ok",
                company=company,
                role_title=role_title,
                location=location,
                work_mode=work_mode,
                salary=salary,
                platform=infer_platform(url),
                language=lang,
                doc_label=detect_doc_label(combined_text),
                description_md=desc_md,
                extraction_method="json_ld",
            )

    # Check for explicit login/CAPTCHA walls before semantic extraction
    raw_visible = _clean_inline_text(soup.get_text(" ", strip=True))
    block_reason = _detect_block_reason(url, page_title, raw_visible[:3000])
    if block_reason and len(raw_visible) < 1800:
        return FetchedJob(
            url=url,
            status="blocked",
            reason=block_reason,
            extraction_method="none",
        )

    # Tier B: Semantic HTML extraction
    og_title_tag = soup.find("meta", attrs={"property": "og:title"})
    og_site_tag = soup.find("meta", attrs={"property": "og:site_name"})
    og_title = str(og_title_tag.get("content", "")).strip() if isinstance(og_title_tag, Tag) else ""
    og_site = str(og_site_tag.get("content", "")).strip() if isinstance(og_site_tag, Tag) else ""

    h1 = soup.find("h1")
    h1_text = _clean_inline_text(h1.get_text(" ", strip=True)) if h1 else ""

    role_title, company = _split_title_and_company(og_title or page_title, og_site)
    if h1_text and (not role_title or len(h1_text) < len(role_title)):
        # Prefer explicit H1 as role title if concise and non-generic
        if 3 <= len(h1_text) <= 100:
            role_title = h1_text

    # Select the most specific job description container
    container: Tag | None = None
    for selector in (
        '[class*="job-description"]',
        '[id*="job-description"]',
        '[class*="jobDescription"]',
        '[data-testid*="description"]',
        '[class*="posting-page"]',
        "main",
        "article",
    ):
        found = soup.select_one(selector)
        if found is not None and len(_clean_inline_text(found.get_text(" ", strip=True))) >= 220:
            container = found
            break

    if container is None:
        container = soup.body if soup.body else soup

    desc_md = _html_fragment_to_markdown(str(container))

    # Re-check block phrases if extracted body is tiny
    if len(desc_md) < 220:
        if block_reason:
            return FetchedJob(
                url=url,
                status="blocked",
                reason=block_reason,
                extraction_method="none",
            )
        return FetchedJob(
            url=url,
            status="needs_browser",
            reason=(
                "Page returned very little static text (likely a JavaScript-rendered SPA). "
                "Open it in Brave or paste the job description text."
            ),
            company=company,
            role_title=role_title,
            extraction_method="none",
        )

    combined_text = f"{role_title}\n{desc_md}"
    lang = detect_language(combined_text)
    return FetchedJob(
        url=url,
        status="ok",
        company=company,
        role_title=role_title,
        work_mode=detect_work_mode(combined_text),
        platform=infer_platform(url),
        language=lang,
        doc_label=detect_doc_label(combined_text),
        description_md=desc_md,
        extraction_method="html_semantic",
    )


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _check_safe_public_url(url: str, *, resolve_dns: bool = True) -> str | None:
    """Return an error reason if url targets non-public/local/metadata hosts, else None."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return f"Invalid job URL '{url}'; expected an http:// or https:// URL."

    host = (parsed.hostname or "").strip().lower()
    if not host:
        return f"Invalid job URL '{url}'; missing hostname."
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return f"Blocked local URL '{url}' for security reasons (SSRF guard)."

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            return f"Blocked non-public IP address '{host}' for security reasons (SSRF guard)."
        return None

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror:
            return None
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            try:
                resolved_ip = ipaddress.ip_address(sockaddr[0])
            except ValueError:
                continue
            if _is_disallowed_ip(resolved_ip):
                return f"Blocked URL '{url}' resolving to non-public IP '{resolved_ip}' (SSRF guard)."

    return None


def fetch_job_url(
    url: str,
    *,
    timeout: float = 20.0,
    client: httpx.Client | None = None,
) -> FetchedJob:
    """Fetch a public job posting URL over HTTP and extract structured job details."""
    unsafe_reason = _check_safe_public_url(url, resolve_dns=(client is None))
    if unsafe_reason is not None:
        return FetchedJob(
            url=url,
            status="blocked",
            reason=unsafe_reason,
        )

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-MX,es;q=0.9,en-US;q=0.8,en;q=0.7",
    }

    owns_client = client is None
    blocked_redirect: list[str] = []

    def _guard_request(request: httpx.Request) -> None:
        err = _check_safe_public_url(str(request.url), resolve_dns=owns_client)
        if err is not None:
            blocked_redirect.append(err)
            raise httpx.RequestError(err, request=request)

    http_client = client or httpx.Client(
        follow_redirects=True,
        timeout=timeout,
        headers=headers,
        event_hooks={"request": [_guard_request]},
    )
    try:
        response = http_client.get(url.strip(), headers=headers)
    except httpx.HTTPError as exc:
        if blocked_redirect:
            return FetchedJob(
                url=url,
                status="blocked",
                reason=blocked_redirect[0],
            )
        return FetchedJob(
            url=url,
            status="needs_browser",
            reason=f"Direct HTTP request failed ({exc.__class__.__name__}: {exc}). Try reading via your browser or pasting the JD text.",
        )
    finally:
        if owns_client:
            http_client.close()

    final_url = str(response.url)
    if response.status_code in (401, 403, 429):
        return FetchedJob(
            url=final_url,
            status="blocked",
            reason=(
                f"Site returned HTTP {response.status_code} (login wall, rate limit, or bot protection). "
                "Open the link in Brave if you're logged in, or paste the job description text."
            ),
        )

    if response.status_code >= 400:
        return FetchedJob(
            url=final_url,
            status="blocked",
            reason=f"Site returned HTTP {response.status_code} for {final_url}.",
        )

    return extract_job_from_html(response.text, final_url)
