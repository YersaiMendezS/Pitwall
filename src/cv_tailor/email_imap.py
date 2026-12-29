"""Strictly read-only Gmail IMAP client for fetching job application updates.

SECURITY GUARANTEE:
- Uses IMAP4_SSL only (zero SMTP imports, zero sending/replying capability).
- Opens every mailbox strictly with `select(mailbox, readonly=True)`.
- Uses `BODY.PEEK[...]` exclusively so message flags (including unread/Seen) are never modified.
- Never invokes STORE, COPY, MOVE, DELETE, EXPUNGE, or APPEND.
"""

from __future__ import annotations

import email
import imaplib
import re
import ssl
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from typing import Iterable

from bs4 import BeautifulSoup

from cv_tailor.config import EmailCredentials

# Recognized job boards & ATS sender domains for fast candidate pre-filtering
KNOWN_JOB_DOMAINS: tuple[str, ...] = (
    "computrabajo.com",
    "indeed.com",
    "indeedemail.com",
    "occ.com.mx",
    "occmundial.com",
    "linkedin.com",
    "empleo.gob.mx",
    "myworkday.com",
    "myworkdayjobs.com",
    "greenhouse.io",
    "greenhouse-mail.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "bamboohr.com",
    "icims.com",
    "taleo.net",
    "breezy.hr",
    "workablemail.com",
    "hirehive.com",
    "bairesdev.com",
    "successfactors.com",
    "sapsf.com",
    "ttecjobs.com",
    "ttec.com",
    "glassdoor.com",
    "getonbrd.com",
    "wellfound.com",
    "jobvite.com",
    "jazzhr.com",
    "recruitee.com",
    "teamtailor.com",
    "promeritum.org.mx",
    "rippling.com",
    "deel.com",
    "calendly.com",
)

# Bilingual subject keywords that indicate a potential job application update
CANDIDATE_SUBJECT_KEYWORDS: tuple[str, ...] = (
    "application",
    "applied",
    "applicant",
    "candidate",
    "interview",
    "offer",
    "hiring",
    "recruiter",
    "recruiting",
    "talent",
    "position",
    "assessment",
    "coding challenge",
    "technical screen",
    "resume",
    "cv",
    "postulación",
    "postulacion",
    "vacante",
    "entrevista",
    "candidato",
    "candidata",
    "reclutamiento",
    "selección",
    "seleccion",
    "oferta laboral",
    "prueba técnica",
    "prueba tecnica",
    "evaluación",
    "evaluacion",
    "nuevo estado",
    "proceso de selección",
    "proceso de seleccion",
    "oportunidad laboral",
)

_UID_RE = re.compile(rb"UID\s+(\d+)", re.IGNORECASE)
_GM_MSGID_RE = re.compile(rb"X-GM-MSGID\s+(\d+)", re.IGNORECASE)
_INVISIBLE_CHARS_RE = re.compile(r"[\u034f\u200b-\u200f\u2060\ufeff\u00ad]+")
_FOOTER_CUTOFF_RE = re.compile(
    r"(?:hay muchas m[aá]s oportunidades para ti|"
    r"revisa otros puestos de trabajo|"
    r"otros empleos que te pueden interesar|"
    r"vacantes similares|explora vacantes|"
    r"empleos recomendados para ti|m[aá]s vacantes para ti|"
    r"similar jobs|jobs you may like|jobs you might like|"
    r"recommended jobs for you|more jobs like this|explore more jobs)",
    re.I,
)
_IGNORE_LINK_URL_RE = re.compile(
    r"(?:unsubscribe|optout|opt-out|darse.?de.?baja|/baja\b|privacy|privacidad|"
    r"terms|terminos|/help\b|/ayuda\b|/support\b|"
    r"(?://|\.)(?:facebook|twitter|x|instagram|youtube|tiktok)\.com\b|"
    r"apple\.com|play\.google\.com|mailto:|tel:|#)",
    re.I,
)
_IGNORE_LINK_TEXT_RE = re.compile(
    r"^(?:unsubscribe|opt out|darse de baja|cancelar suscripci[oó]n|privacy|privacidad|"
    r"terms|t[eé]rminos|help|ayuda|soporte|contact us|cont[aá]ctanos)$",
    re.I,
)
_CTA_LINK_TEXT_RE = re.compile(
    r"(?:ver mi postulaci[oó]n|ver postulaci[oó]n|ver candidatura|ver estado|"
    r"ver detalle|ver proceso|ir a mi postulaci[oó]n|ver vacante|ver oferta|"
    r"ver mensaje|responder|revisar estado|view application|check status|"
    r"view status|track application|manage application|view update|see update|"
    r"view message|application status|complete assessment|start assessment|schedule)",
    re.I,
)
_RECOGNIZED_PORTAL_URL_RE = re.compile(
    r"https?://[^/]*(?:computrabajo|indeed|occ\.com\.mx|occmundial|linkedin\.com|"
    r"empleo\.gob\.mx|myworkday|greenhouse|lever\.co|avature|icims|ashbyhq|"
    r"smartrecruiters|bamboohr|successfactors|sapsf|calendly\.com|hackerrank\.com|codility\.com)",
    re.I,
)
_IMAP_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


@dataclass(frozen=True)
class EmailMessageRecord:
    """Normalized, read-only representation of a fetched email message."""

    uid: int
    message_id: str
    gmail_id: str
    received_date: str
    sender_name: str
    sender_email: str
    subject: str
    body_text: str
    snippet: str
    action_url: str = ""
    action_label: str = ""


@dataclass(frozen=True)
class ImapFetchBatch:
    """Result of an incremental read-only IMAP fetch."""

    uidvalidity: str
    highest_uid: int
    scanned_headers: int
    messages: list[EmailMessageRecord]


@dataclass(frozen=True)
class ImapConnectionInfo:
    """Read-only connection verification summary."""

    email: str
    imap_host: str
    mailbox: str
    message_count: int
    uidvalidity: str
    readonly: bool = True


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _parse_received_date(raw_date: str | None) -> str:
    if not raw_date:
        return date.today().isoformat()
    try:
        dt = parsedate_to_datetime(raw_date)
        return dt.date().isoformat()
    except (TypeError, ValueError, IndexError):
        return date.today().isoformat()


def _format_imap_since(target_date: date) -> str:
    return f"{target_date.day:02d}-{_IMAP_MONTHS[target_date.month - 1]}-{target_date.year}"


def _extract_gmail_id(meta_bytes: bytes) -> str:
    match = _GM_MSGID_RE.search(meta_bytes)
    if not match:
        return ""
    try:
        return format(int(match.group(1)), "x")
    except ValueError:
        return ""


def _extract_uid(meta_bytes: bytes) -> int:
    match = _UID_RE.search(meta_bytes)
    if not match:
        return 0
    return int(match.group(1))


def _clean_invisible(text: str) -> str:
    return _INVISIBLE_CHARS_RE.sub("", text or "")


def _strip_html(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "head", "noscript"]):
        tag.decompose()
    text = _clean_invisible(soup.get_text(separator=" "))
    return re.sub(r"\s+", " ", text).strip()


def _truncate_before_footer_html(html_text: str) -> str:
    match = _FOOTER_CUTOFF_RE.search(_clean_invisible(html_text))
    if match:
        return html_text[: match.start()]
    return html_text


def _extract_action_link(html_parts: list[str], plain_text: str) -> tuple[str, str]:
    """Extract the primary portal status-check CTA URL and label from email HTML or text."""
    fallback_url = ""
    fallback_label = ""

    for html_part in html_parts:
        scoped_html = _truncate_before_footer_html(html_part)
        soup = BeautifulSoup(scoped_html, "html.parser")
        for tag in soup(["script", "style", "head", "noscript"]):
            tag.decompose()

        for anchor in soup.find_all("a", href=True):
            href = (anchor.get("href") or "").strip()
            if not re.match(r"^https?://", href, re.I):
                continue
            label = re.sub(r"\s+", " ", _clean_invisible(anchor.get_text(" ", strip=True))).strip()
            if _IGNORE_LINK_URL_RE.search(href) or (label and _IGNORE_LINK_TEXT_RE.search(label)):
                continue

            if label and _CTA_LINK_TEXT_RE.search(label):
                clean_lbl = label[:40].strip()
                return href, clean_lbl or "Check Status"

            if not fallback_url and _RECOGNIZED_PORTAL_URL_RE.match(href):
                fallback_url = href
                fallback_label = (label[:40].strip() if label else "") or "Check Status"

    if fallback_url:
        return fallback_url, fallback_label

    if plain_text:
        scoped_plain = _FOOTER_CUTOFF_RE.split(plain_text, maxsplit=1)[0]
        for url in re.findall(r"https?://[^\s<>\"')\]]+", scoped_plain):
            if _IGNORE_LINK_URL_RE.search(url):
                continue
            if _RECOGNIZED_PORTAL_URL_RE.match(url):
                return url, "Check Status"

    return "", ""


def _extract_body_and_action(msg: Message, max_chars: int = 4000) -> tuple[str, str, str]:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        raw = _clean_invisible("\n".join(plain_parts))
        cleaned = re.sub(r"\s+", " ", raw).strip()
    elif html_parts:
        cleaned = _strip_html("\n".join(html_parts))
    else:
        cleaned = ""

    action_url, action_label = _extract_action_link(html_parts, cleaned)
    return cleaned[:max_chars], action_url, action_label


def _extract_body_text(msg: Message, max_chars: int = 4000) -> str:
    body_text, _, _ = _extract_body_and_action(msg, max_chars=max_chars)
    return body_text


def _make_snippet(body_text: str, max_len: int = 260) -> str:
    cleaned = re.sub(r"\s+", " ", _clean_invisible(body_text)).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def _normalize_company_tokens(tracked_companies: Iterable[str]) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for comp in tracked_companies:
        c = comp.strip().lower()
        if len(c) >= 3 and c not in seen:
            seen.add(c)
            tokens.append(c)
    return tokens


def is_candidate_job_header(
    sender_name: str,
    sender_email: str,
    subject: str,
    tracked_companies: Iterable[str] = (),
) -> bool:
    """Fast header-only pre-filter to skip unrelated personal/promotional mail."""
    email_lower = (sender_email or "").lower()
    domain = email_lower.split("@", 1)[1] if "@" in email_lower else ""
    if any(domain == d or domain.endswith("." + d) for d in KNOWN_JOB_DOMAINS):
        return True

    combined = f"{sender_name} {sender_email} {subject}".lower()
    if any(kw in combined for kw in CANDIDATE_SUBJECT_KEYWORDS):
        return True

    for comp in _normalize_company_tokens(tracked_companies):
        if comp in combined:
            return True
    return False


def _connect_readonly(creds: EmailCredentials) -> tuple[imaplib.IMAP4_SSL, int, str]:
    """Open an SSL IMAP connection and select the target mailbox in strict read-only mode."""
    ctx = ssl.create_default_context()
    client = imaplib.IMAP4_SSL(creds.imap_host, creds.imap_port, ssl_context=ctx, timeout=20)
    try:
        client.login(creds.email, creds.password)
        status, data = client.select(creds.mailbox, readonly=True)
        if status != "OK":
            raise RuntimeError(f"Unable to open mailbox '{creds.mailbox}' in read-only mode: {data}")
        count = 0
        if data and data[0]:
            try:
                count = int(data[0].decode("ascii", errors="ignore").strip())
            except ValueError:
                count = 0
        uv_status, uv_data = client.response("UIDVALIDITY")
        uidvalidity = ""
        if uv_data and uv_data[0]:
            uidvalidity = uv_data[0].decode("ascii", errors="ignore").strip()
        return client, count, uidvalidity
    except Exception:
        try:
            client.logout()
        except Exception:
            pass
        raise


def test_imap_connection(creds: EmailCredentials) -> ImapConnectionInfo:
    """Verify read-only IMAP authentication and mailbox accessibility."""
    client, count, uidvalidity = _connect_readonly(creds)
    try:
        return ImapConnectionInfo(
            email=creds.email,
            imap_host=creds.imap_host,
            mailbox=creds.mailbox,
            message_count=count,
            uidvalidity=uidvalidity,
            readonly=True,
        )
    finally:
        try:
            client.close()
        except Exception:
            pass
        try:
            client.logout()
        except Exception:
            pass


def _parse_fetch_response(resp_data: list) -> list[tuple[bytes, bytes]]:
    """Extract (metadata_bytes, payload_bytes) pairs from an IMAP FETCH response."""
    pairs: list[tuple[bytes, bytes]] = []
    for item in resp_data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[0], bytes) and isinstance(item[1], bytes):
            pairs.append((item[0], item[1]))
    return pairs


def _uid_fetch_with_fallback(
    client: imaplib.IMAP4_SSL,
    uid_set: str,
    primary_spec: str,
    fallback_spec: str,
) -> list[tuple[bytes, bytes]]:
    status, data = client.uid("FETCH", uid_set, primary_spec)
    if status != "OK" or not data or data == [None]:
        status, data = client.uid("FETCH", uid_set, fallback_spec)
        if status != "OK" or not data:
            return []
    return _parse_fetch_response(data)


def fetch_recent_job_emails(
    creds: EmailCredentials,
    *,
    lookback_days: int = 14,
    last_uid: int = 0,
    last_uidvalidity: str = "",
    max_messages: int = 200,
    tracked_companies: Iterable[str] = (),
) -> ImapFetchBatch:
    """Fetch candidate job-related emails incrementally in strict read-only mode."""
    client, _count, uidvalidity = _connect_readonly(creds)
    try:
        # Decide UID search range: incremental if UIDVALIDITY matches & last_uid > 0, else SINCE
        if last_uid > 0 and last_uidvalidity and last_uidvalidity == uidvalidity:
            status, data = client.uid("SEARCH", None, f"UID {last_uid + 1}:*")
        else:
            since_date = date.today() - timedelta(days=lookback_days)
            status, data = client.uid("SEARCH", None, f"SINCE {_format_imap_since(since_date)}")

        if status != "OK" or not data or not data[0]:
            return ImapFetchBatch(
                uidvalidity=uidvalidity,
                highest_uid=last_uid,
                scanned_headers=0,
                messages=[],
            )

        raw_uids = [int(u) for u in data[0].split() if u.isdigit()]
        if last_uid > 0 and last_uidvalidity == uidvalidity:
            raw_uids = [u for u in raw_uids if u > last_uid]

        if not raw_uids:
            return ImapFetchBatch(
                uidvalidity=uidvalidity,
                highest_uid=last_uid,
                scanned_headers=0,
                messages=[],
            )

        # Keep most recent messages up to max_messages cap
        raw_uids.sort()
        if len(raw_uids) > max_messages:
            raw_uids = raw_uids[-max_messages:]

        highest_uid = max(last_uid, raw_uids[-1])
        candidate_uids: list[int] = []
        gmail_id_by_uid: dict[int, str] = {}
        scanned_headers = 0

        # Phase 1: Lightweight header peek (never sets \Seen)
        batch_size = 50
        for start in range(0, len(raw_uids), batch_size):
            chunk = raw_uids[start : start + batch_size]
            uid_set = ",".join(str(u) for u in chunk)
            header_rows = _uid_fetch_with_fallback(
                client,
                uid_set,
                "(UID X-GM-MSGID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])",
                "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])",
            )
            for meta, hdr_bytes in header_rows:
                uid = _extract_uid(meta)
                if not uid:
                    continue
                scanned_headers += 1
                gm_id = _extract_gmail_id(meta)
                if gm_id:
                    gmail_id_by_uid[uid] = gm_id

                hdr_msg = email.message_from_bytes(hdr_bytes)
                raw_from = _decode_mime_header(hdr_msg.get("From"))
                sender_name, sender_email = parseaddr(raw_from)
                subject = _decode_mime_header(hdr_msg.get("Subject"))

                if is_candidate_job_header(sender_name, sender_email, subject, tracked_companies):
                    candidate_uids.append(uid)

        # Phase 2: Peek full bodies for candidate job emails only
        messages: list[EmailMessageRecord] = []
        for start in range(0, len(candidate_uids), 20):
            chunk = candidate_uids[start : start + 20]
            uid_set = ",".join(str(u) for u in chunk)
            body_rows = _uid_fetch_with_fallback(
                client,
                uid_set,
                "(UID X-GM-MSGID BODY.PEEK[])",
                "(UID BODY.PEEK[])",
            )
            for meta, raw_bytes in body_rows:
                uid = _extract_uid(meta)
                gm_id = _extract_gmail_id(meta) or gmail_id_by_uid.get(uid, "")
                msg = email.message_from_bytes(raw_bytes)
                raw_from = _decode_mime_header(msg.get("From"))
                sender_name, sender_email = parseaddr(raw_from)
                subject = _decode_mime_header(msg.get("Subject"))
                msg_id = (msg.get("Message-ID") or f"uid:{uidvalidity}:{uid}").strip()
                received_date = _parse_received_date(msg.get("Date"))
                body_text, action_url, action_label = _extract_body_and_action(msg)
                snippet = _make_snippet(body_text or subject)

                messages.append(
                    EmailMessageRecord(
                        uid=uid,
                        message_id=msg_id,
                        gmail_id=gm_id,
                        received_date=received_date,
                        sender_name=sender_name or sender_email,
                        sender_email=sender_email.lower(),
                        subject=subject,
                        body_text=body_text,
                        snippet=snippet,
                        action_url=action_url,
                        action_label=action_label,
                    )
                )

        messages.sort(key=lambda m: (m.received_date, m.uid))
        return ImapFetchBatch(
            uidvalidity=uidvalidity,
            highest_uid=highest_uid,
            scanned_headers=scanned_headers,
            messages=messages,
        )
    finally:
        try:
            client.close()
        except Exception:
            pass
        try:
            client.logout()
        except Exception:
            pass
