"""Unit tests for bilingual email classification, matching, and read-only guarantees."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from cv_tailor import email_imap
from cv_tailor.email_classifier import (
    classify_email,
    evaluate_status_transition,
    extract_untracked_app_hint,
    match_email_to_applications,
    strip_recommendation_footers,
)
from cv_tailor.email_imap import EmailMessageRecord, _extract_action_link, _make_snippet, is_candidate_job_header
from cv_tailor.tracker import TrackerRow


def _msg(
    *,
    uid: int = 1,
    sender_name: str = "Recruiting",
    sender_email: str = "jobs@example.com",
    subject: str = "",
    body: str = "",
    received_date: str = "2026-12-14",
    gmail_id: str = "1a25ff0011223344",
) -> EmailMessageRecord:
    return EmailMessageRecord(
        uid=uid,
        message_id=f"<msg-{uid}@example.com>",
        gmail_id=gmail_id,
        received_date=received_date,
        sender_name=sender_name,
        sender_email=sender_email,
        subject=subject,
        body_text=body,
        snippet=(body or subject)[:200],
    )


def _row(
    app_id: str,
    company: str,
    role: str,
    *,
    status: str = "sent",
    platform: str = "OCCMundial",
    app_date: str = "2026-12-08",
) -> TrackerRow:
    return TrackerRow(
        app_id=app_id,
        app_dir=Path("/tmp") / app_id,
        date=app_date,
        month=app_date[:7],
        applied_date=app_date,
        updated_at=app_date,
        company=company,
        role=role,
        language="es",
        doc_label="CV",
        status=status,
        status_label=status,
        fit_pct=85,
        fit_label="Strong Fit",
        fit_score="85% — Strong Fit",
        platform=platform,
        work_mode="Hybrid",
        location="CDMX",
        salary="",
        cv_pdf="",
        cv_docx="",
        cl_pdf="",
        cl_docx="",
        report_md="",
        job_url="",
        notes="",
    )


def test_email_imap_is_strictly_read_only() -> None:
    """Verify email_imap has zero SMTP imports and zero IMAP write operations."""
    source = inspect.getsource(email_imap)
    assert "smtplib" not in source
    assert "readonly=True" in source
    assert "BODY.PEEK" in source
    for forbidden in (
        "client.store(",
        "client.append(",
        "client.expunge(",
        "client.delete(",
        "client.copy(",
        "client.move(",
        '"STORE"',
        '"COPY"',
        '"MOVE"',
        '"APPEND"',
    ):
        assert forbidden not in source, f"Forbidden write operation found: {forbidden}"


@pytest.mark.parametrize(
    ("sender", "subject", "body", "expected_status", "expected_lang"),
    [
        (
            "victaulic@myworkday.com",
            "Thank you for applying to Service Desk Analyst I",
            "We received your application for Service Desk Analyst I.",
            "received",
            "en",
        ),
        (
            "seguimiento@computrabajo.com",
            "TR Network ha visto tu CV",
            "La empresa TR Network vio tu CV para la vacante Desarrollador.",
            "viewed",
            "es",
        ),
        (
            "jobs-noreply@linkedin.com",
            "Your application was viewed by Sngular",
            "Sngular viewed your application for Desarrollador Java Junior.",
            "viewed",
            "en",
        ),
        (
            "seguimiento@computrabajo.com",
            "Nuevo estado en tu postulación para Smart Fit",
            "Tu postulación ha avanzado a la siguiente etapa del proceso.",
            "in_process",
            "es",
        ),
        (
            "recruiting@ttec.com",
            "Thank you for applying — Interview Invitation",
            "We would like to invite you to an interview via Zoom. Use this calendly.com link.",
            "interview",
            "en",
        ),
        (
            "talento@softtek.com",
            "Invitación: Entrevista técnica Academia Java",
            "Hola Alex, te invitamos a una entrevista técnica esta semana.",
            "interview",
            "es",
        ),
        (
            "hr@acme.com",
            "Formal Job Offer — Software Engineer",
            "We are pleased to offer you the Software Engineer position.",
            "offer",
            "en",
        ),
        (
            "no-reply@greenhouse.io",
            "Update on your application at Acme",
            "Thank you for applying. Unfortunately, we have decided not to move forward with your application.",
            "not_selected",
            "en",
        ),
        (
            "seleccion@empresa.mx",
            "Seguimiento de tu postulación",
            "Gracias por postularte. En esta ocasión decidimos no continuar con tu proceso.",
            "not_selected",
            "es",
        ),
    ],
)
def test_bilingual_classification(
    sender: str,
    subject: str,
    body: str,
    expected_status: str,
    expected_lang: str,
) -> None:
    res = classify_email(_msg(sender_email=sender, subject=subject, body=body))
    assert not res.is_noise
    assert res.status == expected_status
    assert res.language == expected_lang
    assert res.confidence >= 0.80


@pytest.mark.parametrize(
    ("sender", "subject"),
    [
        ("jobalerts-noreply@linkedin.com", "30+ new jobs matching Software Engineer"),
        ("alert@indeed.com", "Job Alert: 15 new jobs in Mexico City"),
        ("alertas@computrabajo.com", "Nuevas ofertas de empleo para ti en CDMX"),
        ("notificaciones@occ.com.mx", "Vacantes recomendadas para tu perfil"),
    ],
)
def test_noise_job_alerts_filtered(sender: str, subject: str) -> None:
    res = classify_email(_msg(sender_email=sender, subject=subject, body="Check out these listings."))
    assert res.is_noise
    assert res.status is None


def test_forward_only_transition_guard() -> None:
    assert evaluate_status_transition("sent", "received") == "forward"
    assert evaluate_status_transition("received", "viewed") == "forward"
    assert evaluate_status_transition("viewed", "interview") == "forward"
    assert evaluate_status_transition("interview", "received") == "downgrade"
    assert evaluate_status_transition("in_process", "viewed") == "downgrade"
    assert evaluate_status_transition("not_selected", "received") == "downgrade"
    assert evaluate_status_transition("received", "received") == "noop"
    assert evaluate_status_transition("interview", "interview") == "review_only"
    assert evaluate_status_transition("sent", "not_selected") == "review_only"


def test_multi_role_disambiguation_and_ambiguity_detection() -> None:
    rows = [
        _row("2026-12/softtek_java", "Softtek", "Academia Desarrollador Java Backend Jr", platform="OCCMundial"),
        _row("2026-12/softtek_front", "Softtek", "Academia Desarrollador Front End JavaScript Jr", platform="OCCMundial"),
    ]

    # Role present -> cleanly matches Java role without ambiguity
    specific = _msg(
        sender_email="notificaciones@occ.com.mx",
        subject="Confirmación de postulación a Academia Desarrollador Java Backend Jr en Softtek",
        body="Recibimos tu postulación para Academia Desarrollador Java Backend Jr en Softtek.",
    )
    out_specific = match_email_to_applications(specific, rows, detected_platform="OCCMundial")
    assert out_specific.best is not None
    assert out_specific.best.app_id == "2026-12/softtek_java"
    assert not out_specific.ambiguous

    # Company only, no role -> flagged as ambiguous so user chooses in review UI
    generic = _msg(
        sender_email="talento@softtek.com",
        subject="Actualización de proceso en Softtek",
        body="Hola Alex, Softtek revisó tu perfil y queremos continuar en proceso.",
    )
    out_generic = match_email_to_applications(generic, rows, detected_platform="Company Site")
    assert out_generic.best is not None
    assert out_generic.ambiguous
    assert len(out_generic.candidates) == 2


def test_untracked_application_hint_extraction() -> None:
    m1 = _msg(
        sender_email="seguimiento@computrabajo.com",
        subject="Lumina Software ha visto tu CV para Desarrollador Backend",
        body="Lumina Software vio tu CV en Computrabajo.",
    )
    c1 = classify_email(m1)
    h1 = extract_untracked_app_hint(m1, c1)
    assert h1.company == "Lumina Software"
    assert "Desarrollador Backend" in h1.role
    assert h1.platform == "Computrabajo"
    assert h1.language == "es"

    m2 = _msg(
        sender_email="jobs-noreply@linkedin.com",
        subject="Your application to Backend Engineer at Stripe was sent",
        body="Thank you for applying to Backend Engineer at Stripe.",
    )
    c2 = classify_email(m2)
    h2 = extract_untracked_app_hint(m2, c2)
    assert h2.company == "Stripe"
    assert h2.role == "Backend Engineer"
    assert h2.platform == "LinkedIn"
    assert h2.language == "en"


def test_header_prefilter_catches_tracked_companies_and_job_domains() -> None:
    assert is_candidate_job_header("Workday", "victaulic@myworkday.com", "Update")
    assert is_candidate_job_header("Maria", "maria@softtek.com", "Hola Alex", tracked_companies=["Softtek"])
    assert not is_candidate_job_header("Netflix", "info@netflix.com", "New episodes tonight", tracked_companies=["Softtek"])


@pytest.mark.parametrize(
    ("sender", "subject", "body"),
    [
        (
            "portal@empleo.gob.mx",
            "PORTAL DEL EMPLEO Registro de cuenta y confirmación de correo",
            "Alex Rivera, hemos creado tu cuenta. El estatus de tu trámite está en proceso.",
        ),
        (
            "portal@empleo.gob.mx",
            "PORTAL DEL EMPLEO Conclusión de registro de perfil de buscador de empleo",
            "ALEX, has avanzado en tu búsqueda de empleo realizando tu trámite de registro.",
        ),
        (
            "info@occ.com.mx",
            "Un reclutador revisó tu CV",
            "Un reclutador revisó tu CV. Explora vacantes o mejora tu perfil para aumentar tus oportunidades.",
        ),
        (
            "info@tx.occmundial.com.mx",
            "Alex, ¡llegó el momento estelar de tu CV!",
            "Varias empresas vieron tu CV esta semana. Aprovecha el momento: actualiza tu perfil.",
        ),
    ],
)
def test_account_and_generic_profile_nudges_are_filtered_as_noise(
    sender: str,
    subject: str,
    body: str,
) -> None:
    res = classify_email(_msg(sender_email=sender, subject=subject, body=body))
    assert res.is_noise
    assert res.status is None


def test_computrabajo_footer_stripping_prevents_false_company_match() -> None:
    rows = [
        _row("2026-12/nach_ios-developer", "Nach", "iOS Developer", platform="Computrabajo"),
        _row("2026-12/smart-fit_asistente", "Smart Fit", "Asistente en proyectos IT", platform="Computrabajo"),
    ]

    # Analista de Datos email with Nach mentioned ONLY inside the recommendation footer
    unrelated = _msg(
        sender_email="postulaciones@computrabajo.com",
        subject="Alex, tienes novedades en tu postulación a Analista de Datos / Zona Eje Central",
        body=(
            "Novedades en tu postulación. Nuevo estado en Analista de Datos / Zona Eje Central. "
            "Hay muchas más oportunidades para ti Revisa otros puestos de trabajo "
            "Desarrollador iOS Nach SA de CV Cuauhtémoc"
        ),
    )
    assert "Nach" not in strip_recommendation_footers(unrelated.body_text)
    out = match_email_to_applications(unrelated, rows, detected_platform="Computrabajo")
    assert out.best is None

    # Smart Fit Computrabajo update omits company name, should match via role + platform
    smart_fit_msg = _msg(
        sender_email="postulaciones@computrabajo.com",
        subject="Alex, tienes novedades en tu postulación a Asistente en proyectos IT",
        body="Hay un cambio en tu candidatura. Nuevo estado en Asistente en proyectos IT.",
    )
    out2 = match_email_to_applications(smart_fit_msg, rows, detected_platform="Computrabajo")
    assert out2.best is not None
    assert out2.best.app_id == "2026-12/smart-fit_asistente"
    assert "role_and_platform_match" in out2.best.reasons


def test_spanish_untracked_does_not_split_lowercase_proyectos_it() -> None:
    msg = _msg(
        sender_email="postulaciones@computrabajo.com",
        subject="Alex, tienes novedades en tu postulación a Asistente en proyectos IT",
        body="Nuevo estado en Asistente en proyectos IT",
    )
    cls = classify_email(msg)
    hint = extract_untracked_app_hint(msg, cls)
    assert hint.role == "Asistente en proyectos IT"
    assert hint.company == "Check Portal (Computrabajo)"


def test_cambridge_ampersand_and_domain_stem_match() -> None:
    rows = [
        _row(
            "2026-12/cambridge_support",
            "Cambridge University Press and Assessment",
            "Technical Support Analyst",
            platform="Company Site",
        ),
    ]
    msg = _msg(
        sender_name="Careers @ Cambridge University Press & Assessment",
        sender_email="no-reply-careers@cambridge.org",
        subject="Cambridge University Press & Assessment - Confirmation of application",
        body="Thank you for applying for the Technical Support Analyst vacancy.",
    )
    out = match_email_to_applications(msg, rows, detected_platform="Company Site")
    assert out.best is not None
    assert out.best.app_id == "2026-12/cambridge_support"


def test_extract_action_link_prefers_status_cta_and_ignores_footer_and_invisible_chars() -> None:
    html = """
    <html><body>
      <p>Hay un cambio en tu candidatura.</p>
      <a href="https://mx.computrabajo.com/unsubscribe/123">Darse de baja</a>
      <a href="https://mx.computrabajo.com/candidate/postulacion/999">Ver mi postulación</a>
      <p>Hay muchas más oportunidades para ti</p>
      <a href="https://mx.computrabajo.com/oferta/recommended-job">Postularme ahora</a>
    </body></html>
    """
    url, label = _extract_action_link([html], "")
    assert url == "https://mx.computrabajo.com/candidate/postulacion/999"
    assert label == "Ver mi postulación"

    snippet = _make_snippet("Un reclutador revisó tu CV.\u034f\u200c\u200b Explora vacantes.")
    assert "\u034f" not in snippet
    assert "\u200c" not in snippet
