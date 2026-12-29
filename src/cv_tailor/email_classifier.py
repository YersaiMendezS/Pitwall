"""Bilingual (EN/ES) job email classifier, application matcher, and untracked extractor."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Sequence

from cv_tailor.email_imap import EmailMessageRecord
from cv_tailor.formatting import Lang, to_ascii
from cv_tailor.schema import ApplicationStatusValue
from cv_tailor.tracker import TrackerRow

# Active pipeline progression rank (used to enforce forward-only automatic transitions)
STATUS_PROGRESS_RANK: dict[str, int] = {
    "draft": 0,
    "ready": 1,
    "sent": 2,
    "received": 3,
    "viewed": 4,
    "in_process": 5,
    "interview": 6,
    "offer": 7,
    "accepted": 8,
}

TERMINAL_STATUSES: set[str] = {"not_selected", "ghosted", "withdrawn", "accepted"}

# Sender domain -> canonical job board / ATS platform name
SENDER_PLATFORM_MAP: tuple[tuple[str, str], ...] = (
    ("computrabajo.com", "Computrabajo"),
    ("indeed.com", "Indeed"),
    ("indeedemail.com", "Indeed"),
    ("occ.com.mx", "OCCMundial"),
    ("occmundial.com", "OCCMundial"),
    ("linkedin.com", "LinkedIn"),
    ("empleo.gob.mx", "Portal del Empleo"),
    ("myworkday.com", "Workday"),
    ("myworkdayjobs.com", "Workday"),
    ("greenhouse.io", "Greenhouse"),
    ("greenhouse-mail.io", "Greenhouse"),
    ("lever.co", "Lever"),
    ("ashbyhq.com", "Ashby"),
    ("smartrecruiters.com", "SmartRecruiters"),
    ("bamboohr.com", "BambooHR"),
    ("icims.com", "iCIMS"),
    ("taleo.net", "Taleo"),
    ("sapsf.com", "SuccessFactors"),
    ("successfactors.com", "SuccessFactors"),
    ("bairesdev.com", "BairesDev"),
    ("glassdoor.com", "Glassdoor"),
    ("getonbrd.com", "Get on Board"),
    ("wellfound.com", "Wellfound"),
    ("promeritum.org.mx", "Promeritum"),
)

JOB_BOARD_PLATFORMS: set[str] = {
    "Computrabajo",
    "Indeed",
    "OCCMundial",
    "LinkedIn",
    "Portal del Empleo",
    "Glassdoor",
    "Get on Board",
    "Wellfound",
}

# Promotional / digest / job-alert / account-setup / generic profile-view patterns
NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(job alert|jobs you may like|top job picks|new jobs matching|recommended jobs)\b", re.I),
    re.compile(r"\b(alerta de empleo|alertas de empleo|empleos para ti|vacantes recomendadas)\b", re.I),
    re.compile(r"\b(nuevas ofertas de empleo|ofertas para ti|empleos recomendados|empleos que coinciden)\b", re.I),
    re.compile(r"\b(weekly digest|daily job|new jobs in|empleos nuevos en)\b", re.I),
    re.compile(r"\b(people also viewed|upgrade to premium|linkedin premium|newsletter)\b", re.I),
)

# Account onboarding / generic profile-engagement emails that must ALWAYS be suppressed
STRICT_NON_APP_NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(registro de cuenta|confirmacion de correo|conclusion de registro|hemos creado tu cuenta|"
        r"clave de acceso|verifica tu correo|verify your email|confirm your email|"
        r"reset your password|restablecer contrasena|bienvenido a|welcome to)\b",
        re.I,
    ),
    re.compile(
        r"\b(momento estelar de tu cv|varias empresas vieron tu cv|empresas han revisado tu|"
        r"mejora tu perfil|actualiza tu perfil|un reclutador reviso tu cv|"
        r"recruiters viewed your profile|who viewed your profile|profile appearances|"
        r"has avanzado en tu busqueda de empleo|explora vacantes o mejora tu perfil)\b",
        re.I,
    ),
)

FOOTER_BANNER_RE = re.compile(
    r"(?:hay muchas mas oportunidades para ti|"
    r"revisa otros puestos de trabajo|"
    r"otros empleos que te pueden interesar|"
    r"vacantes similares|explora vacantes|"
    r"empleos recomendados para ti|mas vacantes para ti|"
    r"similar jobs|jobs you may like|jobs you might like|"
    r"recommended jobs for you|more jobs like this|explore more jobs)",
    re.I,
)

# Direct personal-application markers that override a noisy subject
PERSONAL_APPLICATION_OVERRIDE = re.compile(
    r"\b(your application|we received your application|application was viewed|"
    r"tu postulacion|tu solicitud|vieron tu cv|vio tu cv|cv visto|entrevista|job offer|oferta laboral)\b",
    re.I,
)

# Ordered classification rules: (status, base_confidence, label, compiled_regex)
# Order matters! Rejection and Offer/Interview must take precedence over "Thank you for applying".
CLASSIFICATION_RULES: tuple[tuple[ApplicationStatusValue, float, str, re.Pattern[str]], ...] = (
    (
        "offer",
        0.94,
        "offer_signal",
        re.compile(
            r"\b(job offer|offer letter|formal offer|pleased to offer|extend an offer|"
            r"oferta laboral|carta oferta|propuesta economica|oferta de trabajo)\b",
            re.I,
        ),
    ),
    (
        "not_selected",
        0.92,
        "rejection_signal",
        re.compile(
            r"\b(not moving forward|will not be moving forward|decided not to move forward|"
            r"not proceed with your application|decided to pursue other candidates|"
            r"move forward with other candidates|other candidates whose|"
            r"position has been filled|regret to inform you|unfortunately.{0,60}(application|position|role|candidat)|"
            r"decidimos no continuar|no continuar con tu proceso|no continuaremos|"
            r"no fuiste seleccionado|no seleccionado|tu postulacion no fue seleccionada|"
            r"vacante.{0,20}cerrada|elegido a otro candidato|lamentamos informarte|"
            r"en esta ocasion no podremos continuar|no hemos seleccionado tu perfil)\b",
            re.I,
        ),
    ),
    (
        "interview",
        0.91,
        "interview_signal",
        re.compile(
            r"\b(invite you to (an? )?interview|interview invitation|schedule (an? )?interview|"
            r"technical interview|phone screen|technical screen|schedule a call|"
            r"availability for (an? )?(interview|call)|calendly\.com|"
            r"invitamos a una entrevista|agendar (una )?(entrevista|llamada|reunion)|"
            r"entrevista tecnica|entrevista con|confirmar tu entrevista|cita para entrevista|"
            r"coordinar una entrevista|te gustaria agendar)\b",
            re.I,
        ),
    ),
    (
        "in_process",
        0.86,
        "in_process_signal",
        re.compile(
            r"\b(next step in|moving you forward|coding challenge|technical assessment|"
            r"online assessment|take-home|hackerrank|codility|hirevue|"
            r"nuevo estado|en proceso|siguiente etapa|prueba tecnica|evaluacion tecnica|"
            r"pasaste el primer filtro|has avanzado|avanzaste en el proceso|"
            r"continuar con el proceso|proceso de seleccion activo)\b",
            re.I,
        ),
    ),
    (
        "viewed",
        0.93,
        "viewed_signal",
        re.compile(
            r"\b(application was viewed|viewed your application|downloaded your (resume|cv)|"
            r"employer viewed your|vieron tu cv|vio tu cv|ha visto tu cv|cv visto|"
            r"descargo tu cv|vio tu solicitud|consulto tu cv|reviso tu cv|visto tu postulacion)\b",
            re.I,
        ),
    ),
    (
        "received",
        0.92,
        "received_signal",
        re.compile(
            r"\b(application received|we received your application|thank you for applying|"
            r"thanks for applying|application (has been )?submitted|your application was sent|"
            r"your application to .{2,80} (was sent|has been received)|"
            r"recibimos tu postulacion|recibimos tu solicitud|confirmacion de postulacion|"
            r"gracias por postularte|te has postulado|postulacion enviada|solicitud enviada|"
            r"hemos recibido tu (cv|postulacion|solicitud)|postulacion exitosa|indeed application)\b",
            re.I,
        ),
    ),
)

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(s\.?a\.?\s*de\s*c\.?v\.?|s\.?a\.?p\.?i\.?|s\.?a\.?|s\.? de r\.?l\.?|"
    r"inc\.?|llc|ltd\.?|corp\.?|corporation|company|co\.?|mexico|mx|latam|"
    r"technologies|technology|solutions|services|group|consulting|software|systems)\b",
    re.I,
)

_STOP_TOKENS: set[str] = {
    "a",
    "an",
    "and",
    "at",
    "by",
    "con",
    "de",
    "del",
    "el",
    "en",
    "for",
    "from",
    "in",
    "la",
    "las",
    "los",
    "of",
    "on",
    "or",
    "para",
    "por",
    "the",
    "to",
    "with",
    "y",
    "jr",
    "sr",
    "junior",
    "senior",
    "i",
    "ii",
    "iii",
    "job",
    "role",
    "position",
    "vacante",
    "puesto",
}

_SPANISH_MARKERS = re.compile(
    r"\b(postulacion|vacante|entrevista|gracias por postularte|vieron tu cv|"
    r"vio tu cv|recibimos tu|decidimos no continuar|nuevo estado|oferta laboral|equipo de seleccion)\b",
    re.I,
)


@dataclass(frozen=True)
class ClassificationResult:
    """Detected status and confidence from an email message."""

    status: ApplicationStatusValue | None
    confidence: float
    reason: str
    platform: str
    language: Lang
    is_noise: bool = False


@dataclass(frozen=True)
class MatchCandidate:
    app_id: str
    company: str
    role: str
    current_status: str
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MatchOutcome:
    """Application match result with ambiguity detection."""

    best: MatchCandidate | None
    candidates: list[MatchCandidate]
    ambiguous: bool = False


@dataclass(frozen=True)
class UntrackedAppHint:
    company: str
    role: str
    platform: str
    language: Lang


def _norm(text: str) -> str:
    ascii_text = to_ascii(text or "").lower()
    ascii_text = ascii_text.replace("&", " and ")
    return re.sub(r"\s+", " ", ascii_text).strip()


def strip_recommendation_footers(text: str) -> str:
    """Truncate job-board recommendation/upsell footers before classifying or matching."""
    raw = text or ""
    if not raw:
        return ""
    ascii_lower = to_ascii(raw).lower()
    match = FOOTER_BANNER_RE.search(ascii_lower)
    if not match:
        return raw
    # Map character index safely back: to_ascii can shrink/keep length close, so search on normalized prefix
    # Better: find the first matching line/phrase directly in raw using accent-insensitive regex if needed,
    # or slice at the proportional boundary using an accent-preserving search.
    cut_pos = match.start()
    # Walk raw string tracking ascii length to align cut position precisely even with diacritics
    ascii_count = 0
    raw_idx = 0
    for ch in raw:
        if ascii_count >= cut_pos:
            break
        ascii_count += len(to_ascii(ch))
        raw_idx += 1
    return raw[:raw_idx].rstrip()


def _core_company_name(company: str) -> str:
    cleaned = _norm(company)
    stripped = _LEGAL_SUFFIX_RE.sub(" ", cleaned)
    stripped = re.sub(r"[^a-z0-9\s]+", " ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    return stripped or re.sub(r"[^a-z0-9\s]+", " ", cleaned).strip()


def _meaningful_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{2,}", _norm(text))
    return {w for w in words if w not in _STOP_TOKENS and len(w) >= 2}


def _contains_phrase(haystack: str, needle: str) -> bool:
    if not needle or len(needle) < 2:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])"
    return re.search(pattern, haystack) is not None


def detect_email_platform(sender_email: str, sender_name: str = "", subject: str = "") -> str:
    """Infer job board / ATS platform from email sender domain or header."""
    email_l = (sender_email or "").lower()
    domain = email_l.split("@", 1)[1] if "@" in email_l else ""
    for needle, label in SENDER_PLATFORM_MAP:
        if domain == needle or domain.endswith("." + needle):
            return label

    hdr = f"{sender_name} {subject}".lower()
    if "computrabajo" in hdr:
        return "Computrabajo"
    if "occ" in hdr and "occmundial" in hdr:
        return "OCCMundial"
    if "portal del empleo" in hdr or "empleo.gob.mx" in hdr:
        return "Portal del Empleo"
    if "linkedin" in hdr:
        return "LinkedIn"
    if "indeed" in hdr:
        return "Indeed"
    if "workday" in hdr:
        return "Workday"
    return "Company Site"


def detect_email_language(subject: str, body_text: str) -> Lang:
    """Detect whether an email is primarily Spanish or English."""
    combined = _norm(f"{subject} {body_text[:800]}")
    if _SPANISH_MARKERS.search(combined):
        return "es"
    es_words = len(re.findall(r"\b(hola|tu|para|con|nosotros|proceso|empresa|equipo|saludos|gracias)\b", combined))
    en_words = len(re.findall(r"\b(hello|your|thank|application|team|position|regards|interview|resume)\b", combined))
    return "es" if es_words > en_words else "en"


def classify_email(msg: EmailMessageRecord) -> ClassificationResult:
    """Classify a single email into a job application status or noise."""
    platform = detect_email_platform(msg.sender_email, msg.sender_name, msg.subject)
    clean_body = strip_recommendation_footers(msg.body_text)
    lang = detect_email_language(msg.subject, clean_body)

    subj_norm = _norm(msg.subject)
    body_norm = _norm(clean_body[:2500])
    combined = f"{subj_norm}\n{body_norm}"

    # Strictly suppress account-registration and generic profile-view nudges
    if any(p.search(subj_norm) or p.search(body_norm[:800]) for p in STRICT_NON_APP_NOISE_PATTERNS):
        return ClassificationResult(
            status=None,
            confidence=0.0,
            reason="account_or_generic_profile_nudge",
            platform=platform,
            language=lang,
            is_noise=True,
        )

    # Suppress newsletters / job alerts unless there is an explicit personal application override
    if any(p.search(subj_norm) for p in NOISE_PATTERNS) and not PERSONAL_APPLICATION_OVERRIDE.search(subj_norm):
        return ClassificationResult(
            status=None,
            confidence=0.0,
            reason="job_alert_or_digest",
            platform=platform,
            language=lang,
            is_noise=True,
        )

    for status, base_conf, label, pattern in CLASSIFICATION_RULES:
        in_subject = pattern.search(subj_norm)
        in_body = pattern.search(body_norm) if not in_subject else None
        if in_subject or in_body:
            conf = base_conf if in_subject else max(0.75, round(base_conf - 0.05, 2))
            if platform in JOB_BOARD_PLATFORMS or platform in ("Workday", "Greenhouse", "Lever", "Ashby"):
                conf = min(0.98, round(conf + 0.03, 2))
            matched_text = (in_subject or in_body).group(0)
            where = "subject" if in_subject else "body"
            return ClassificationResult(
                status=status,
                confidence=conf,
                reason=f"{label} ({where}: '{matched_text[:48]}')",
                platform=platform,
                language=lang,
                is_noise=False,
            )

    return ClassificationResult(
        status=None,
        confidence=0.0,
        reason="no_status_signal",
        platform=platform,
        language=lang,
        is_noise=False,
    )


def evaluate_status_transition(
    current_status: str,
    suggested_status: ApplicationStatusValue,
) -> Literal["forward", "review_only", "noop", "downgrade"]:
    """Decide whether a status transition is forward, review-only, a no-op, or a disallowed downgrade."""
    if current_status == suggested_status:
        # New interview/offer/in_process emails at the same stage may represent a new round
        if suggested_status in ("interview", "offer", "in_process"):
            return "review_only"
        return "noop"

    if current_status in TERMINAL_STATUSES:
        # Never overwrite accepted/not_selected/withdrawn with early confirmations
        if suggested_status in ("received", "viewed"):
            return "downgrade"
        # An unexpected interview/offer after ghosted/not_selected is rare -> review only
        if suggested_status in ("interview", "offer"):
            return "review_only"
        return "downgrade"

    if suggested_status == "not_selected":
        return "review_only"

    curr_rank = STATUS_PROGRESS_RANK.get(current_status, 0)
    next_rank = STATUS_PROGRESS_RANK.get(suggested_status, 0)
    if next_rank > curr_rank:
        return "forward"
    return "downgrade"


def _sender_domain_stem(sender_email: str) -> str:
    email_l = (sender_email or "").lower()
    if "@" not in email_l:
        return ""
    local, domain = email_l.split("@", 1)
    # Workday uses <company>@myworkday.com
    if domain.endswith("myworkday.com") or domain.endswith("myworkdayjobs.com"):
        return re.sub(r"[^a-z0-9]", "", local)
    if any(domain == d or domain.endswith("." + d) for d, _ in SENDER_PLATFORM_MAP):
        return ""
    parts = [p for p in domain.split(".") if p not in ("com", "mx", "net", "org", "io", "co", "jobs", "careers", "mail")]
    return parts[0] if parts else ""


def match_email_to_applications(
    msg: EmailMessageRecord,
    rows: Sequence[TrackerRow],
    *,
    detected_platform: str = "",
) -> MatchOutcome:
    """Match an email against tracked applications with multi-role disambiguation."""
    header_norm = _norm(f"{msg.sender_name} {msg.sender_email} {msg.subject}")
    clean_body = strip_recommendation_footers(msg.body_text)
    body_norm = _norm(clean_body[:2500])
    full_norm = f"{header_norm} {body_norm}"
    domain_stem = _sender_domain_stem(msg.sender_email)
    email_tokens = _meaningful_tokens(full_norm)
    today = date.today()

    scored: list[MatchCandidate] = []
    for row in rows:
        full_comp = _norm(row.company)
        core_comp = _core_company_name(row.company)
        comp_compact = re.sub(r"[^a-z0-9]", "", core_comp)
        comp_first_word = core_comp.split()[0] if core_comp else ""

        comp_score = 0.0
        reasons: list[str] = []

        if full_comp and _contains_phrase(header_norm, full_comp):
            comp_score = 0.58
            reasons.append("company_in_header")
        elif core_comp and len(core_comp) >= 3 and _contains_phrase(header_norm, core_comp):
            comp_score = 0.50
            reasons.append("company_core_in_header")
        elif domain_stem and len(domain_stem) >= 3 and (
            (comp_compact and (domain_stem == comp_compact or (len(comp_compact) >= 4 and comp_compact in domain_stem)))
            or (len(comp_first_word) >= 5 and domain_stem == comp_first_word)
        ):
            comp_score = 0.50
            reasons.append("sender_domain_match")
        elif full_comp and _contains_phrase(body_norm, full_comp):
            comp_score = 0.44
            reasons.append("company_in_body")
        elif core_comp and len(core_comp) >= 3 and _contains_phrase(body_norm, core_comp):
            comp_score = 0.38
            reasons.append("company_core_in_body")

        role_tokens = _meaningful_tokens(row.role)
        role_overlap_ratio = 0.0
        role_exact = False
        overlap_count = 0
        if role_tokens:
            overlap = role_tokens & email_tokens
            overlap_count = len(overlap)
            role_overlap_ratio = overlap_count / len(role_tokens)
            role_exact = _contains_phrase(full_norm, _norm(row.role))

        same_platform = bool(
            detected_platform and row.platform and detected_platform.lower() == row.platform.lower()
        )

        # Fallback for job-board status emails that omit company name (e.g., Computrabajo 'Nuevo estado en <Role>')
        if comp_score == 0.0:
            if (
                detected_platform in JOB_BOARD_PLATFORMS
                and same_platform
                and (role_exact or (len(role_tokens) >= 2 and role_overlap_ratio >= 0.75))
            ):
                score = 0.58 if role_exact else 0.50
                reasons.append("role_and_platform_match")
                if role_exact:
                    reasons.append("exact_role")
                else:
                    reasons.append(f"role_overlap({overlap_count}/{len(role_tokens)})")
                scored.append(
                    MatchCandidate(
                        app_id=row.app_id,
                        company=row.company,
                        role=row.role,
                        current_status=row.status,
                        score=score,
                        reasons=reasons,
                    )
                )
            continue

        score = comp_score

        # Role title disambiguation (essential when multiple applications exist at the same company)
        if role_tokens:
            if role_overlap_ratio > 0:
                score += round(0.32 * role_overlap_ratio, 3)
                reasons.append(f"role_overlap({overlap_count}/{len(role_tokens)})")
            if role_exact:
                score += 0.12
                reasons.append("exact_role")

        # Platform alignment bonus
        if same_platform:
            score += 0.08
            reasons.append("platform_match")

        # Mild recency tie-breaker
        anchor = row.applied_date or row.date
        try:
            age = abs((today - date.fromisoformat(anchor)).days)
            if age <= 45:
                score += 0.04
        except ValueError:
            pass

        score = min(1.0, round(score, 3))
        if score >= 0.42:
            scored.append(
                MatchCandidate(
                    app_id=row.app_id,
                    company=row.company,
                    role=row.role,
                    current_status=row.status,
                    score=score,
                    reasons=reasons,
                )
            )

    scored.sort(key=lambda c: c.score, reverse=True)
    if not scored:
        return MatchOutcome(best=None, candidates=[], ambiguous=False)

    best = scored[0]
    ambiguous = False
    if len(scored) >= 2 and (best.score - scored[1].score) < 0.12:
        ambiguous = True

    return MatchOutcome(best=best, candidates=scored[:4], ambiguous=ambiguous)


def _clean_extracted_field(raw: str, max_len: int = 80) -> str:
    cleaned = re.sub(r"\s+", " ", (raw or "")).strip(" -–—:|.,;\"'()[]")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rsplit(" ", 1)[0].strip()
    return cleaned


def extract_untracked_app_hint(
    msg: EmailMessageRecord,
    classification: ClassificationResult,
) -> UntrackedAppHint:
    """Best-effort extraction of company & role from an unmatched job application email."""
    subject = msg.subject.strip()
    clean_body = strip_recommendation_footers(msg.body_text)
    body = clean_body[:1000]
    combined = f"{subject} | {body}"
    company = ""
    role = ""

    # 1. English "Your application to <Role> at <Company> [was sent/received/viewed]"
    m = re.search(
        r"(?:application|applied|applying)\s+(?:to|for)\s+(.{3,70}?)\s+(?:at|with)\s+"
        r"([A-Z0-9][^\n.,;|!?]{1,50}?)(?:\s+(?:was|has been|is)\s+(?:sent|received|submitted|viewed)\b|$)",
        subject,
        re.I,
    )
    if m:
        role = _clean_extracted_field(m.group(1))
        company = _clean_extracted_field(m.group(2))

    # 2. Computrabajo "tienes novedades en tu postulación a <Role>" (company omitted in subject)
    m = re.search(
        r"tienes novedades en tu postulaci[oó]n\s+(?:a|para)\s+(.{3,80})$",
        subject,
        re.I,
    )
    if m:
        role = _clean_extracted_field(m.group(1))

    # 3. Spanish "postulación a/para <Role> en <Capitalized Company>" (search subject then body separately)
    if not company or not role:
        for text_chunk in (subject, body):
            m = re.search(
                r"(?:[Pp]ostulaci[oó]n|[Ss]olicitud)\s+(?:a|para)\s+([^\n|]{3,70}?)\s+en\s+([A-ZÁÉÍÓÚÑ0-9][^\n.,;|!?]{1,50})",
                text_chunk,
            )
            if m:
                cand_role = _clean_extracted_field(m.group(1))
                cand_comp = _clean_extracted_field(m.group(2))
                if (
                    cand_comp
                    and cand_comp[0].isupper()
                    and not re.match(r"^(Computrabajo|Indeed|OCC|OCCMundial|Asistente)\b", cand_comp, re.I)
                ):
                    role = role or cand_role
                    company = company or cand_comp
                    break

    # 4. Computrabajo / OCC "CV visto" style: "<Company> ha visto tu CV para <Role>"
    if not company:
        m = re.search(
            r"^([A-ZÁÉÍÓÚÑ0-9][^\n.,;|!?]{1,45}?)\s+(?:ha visto|vio|revis[oó]|descarg[oó])\s+tu\s+(?:cv|solicitud)(?:\s+(?:para|de)\s+(.{3,70}))?",
            subject,
            re.I,
        )
        if m:
            cand_comp = _clean_extracted_field(m.group(1))
            if not re.match(r"^(un reclutador|equipo occ|postulaciones)\b", cand_comp, re.I):
                company = cand_comp
                if m.group(2):
                    role = role or _clean_extracted_field(m.group(2))

    # 5. Indeed: "Indeed Application: <Role>"
    if not role:
        m = re.search(r"indeed\s+application\s*[:\-–]\s*(.+)$", subject, re.I)
        if m:
            role = _clean_extracted_field(m.group(1))

    # 6. Workday sender local-part: victaulic@myworkday.com -> Victaulic
    if not company and classification.platform == "Workday":
        stem = _sender_domain_stem(msg.sender_email)
        if stem:
            company = stem.capitalize()

    # 7. Direct company sender fallback
    if not company and classification.platform not in JOB_BOARD_PLATFORMS:
        name = _clean_extracted_field(msg.sender_name, max_len=50)
        if name and "@" not in name and not re.search(r"(no-?reply|recruiting|talent|careers|hr)", name, re.I):
            company = name
        else:
            stem = _sender_domain_stem(msg.sender_email)
            if stem:
                company = stem.capitalize()

    if not company:
        company = f"Check Portal ({classification.platform})"
    if not role:
        # Strip common boilerplate prefixes from subject
        cleaned_subj = re.sub(
            r"^(re:|fwd:|fw:|confirmaci[oó]n de postulaci[oó]n[:\-\s]*|application received[:\-\s]*|thank you for applying[:\-\s]*)",
            "",
            subject,
            flags=re.I,
        )
        role = _clean_extracted_field(cleaned_subj, max_len=64) or "Role (from email)"

    return UntrackedAppHint(
        company=company,
        role=role,
        platform=classification.platform,
        language=classification.language,
    )
