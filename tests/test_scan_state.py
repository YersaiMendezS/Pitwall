"""Unit tests for PitWall Race Control scan state, near-misses, custom titles, and pit-stop blockers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cv_tailor.scan_state import (
    add_custom_title,
    add_scan_blocker,
    clear_scan_results,
    continue_scan_blocker,
    get_scan_dashboard_payload,
    load_scan_state,
    remove_custom_title,
    resolve_scan_blocker,
    select_jobs_for_apply,
    start_scan_run,
    update_scan_job_state,
    upsert_scan_results,
)


def _sample_scan_jobs() -> list[dict]:
    return [
        {
            "company": "Acme Fintech",
            "role": "Backend .NET Developer",
            "platform": "LinkedIn",
            "url": "https://www.linkedin.com/jobs/view/111111/",
            "fit_pct": 89,
            "bucket": "match",
            "location": "CDMX (Hybrid)",
            "work_mode": "Hybrid",
            "salary": "$20,000 MXN",
            "language": "es",
            "apply_type": "in_site",
            "rationale": "Strong match on C#, .NET 8, SQL Server, and REST APIs.",
            "doubts": "",
        },
        {
            "company": "Venditatio Promociones",
            "role": "Analista de Bases de Datos SQL",
            "platform": "OCCMundial",
            "url": "https://www.occ.com.mx/empleo/oferta/222222/",
            "fit_pct": 78,
            "bucket": "near_miss",
            "location": "Coyoacán, CDMX",
            "work_mode": "On-site",
            "salary": "$18k–$19k netos/mo",
            "language": "es",
            "apply_type": "in_site",
            "rationale": "Strong SQL Server and PostgreSQL background.",
            "doubts": "Asks for 2–3 yrs DBA + Dynamics 365.",
        },
        {
            "company": "GRG Banking",
            "role": "Technical Support Engineer",
            "platform": "LinkedIn",
            "url": "https://www.linkedin.com/jobs/view/333333/",
            "fit_pct": 76,
            "bucket": "near_miss",
            "location": "CDMX",
            "work_mode": "On-site",
            "salary": "",
            "language": "en",
            "apply_type": "external",
            "rationale": "C1 English + troubleshooting match.",
            "doubts": "1 yr min + ATM hardware/Docker/Tomcat.",
        },
    ]


def test_scan_state_roundtrip_matches_and_near_misses(tmp_path: Path) -> None:
    start_scan_run(
        tmp_path,
        platforms=["linkedin", "occ"],
        role_focus="all",
        recency="24h",
        mode="shortlist",
        custom_titles=["Technical Support Engineer", "technical support engineer"],
    )
    state = upsert_scan_results(tmp_path, _sample_scan_jobs())
    assert len(state.jobs) == 3
    assert state.custom_titles == ["Technical Support Engineer"]

    payload = get_scan_dashboard_payload(tmp_path)
    assert payload["active_scan"]["status"] == "ready"
    assert payload["counts"]["matches_pending"] == 1
    assert payload["counts"]["near_misses_pending"] == 2

    reloaded = load_scan_state(tmp_path)
    near_roles = {j.role: j for j in reloaded.jobs if j.bucket == "near_miss"}
    assert "Asks for 2–3 yrs DBA + Dynamics 365." in near_roles["Analista de Bases de Datos SQL"].doubts
    assert near_roles["Analista de Bases de Datos SQL"].salary == "$18k–$19k netos/mo"
    assert "ATM hardware/Docker/Tomcat" in near_roles["Technical Support Engineer"].doubts


def test_scan_url_xss_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        upsert_scan_results(
            tmp_path,
            [{"company": "BadCo", "role": "Dev", "url": "javascript:alert(1)"}],
        )

    with pytest.raises(ValueError):
        add_scan_blocker(tmp_path, kind="login", title="Sign in", url="javascript:alert(1)")


def test_select_jobs_for_apply_single_selected_and_all_matches(tmp_path: Path) -> None:
    state = upsert_scan_results(tmp_path, _sample_scan_jobs())
    match_job = next(j for j in state.jobs if j.bucket == "match")
    near_job = next(j for j in state.jobs if j.company == "GRG Banking")

    # all_matches selects only Strong Matches, leaving Near-Misses pending
    chosen_matches, after_all = select_jobs_for_apply(tmp_path, scope="all_matches")
    assert [j.id for j in chosen_matches] == [match_job.id]
    assert after_all.active_scan.status == "applying"

    # Explicit job_ids lets user apply to a chosen near-miss individually
    chosen_near, _ = select_jobs_for_apply(tmp_path, job_ids=[near_job.id])
    assert [j.id for j in chosen_near] == [near_job.id]

    updated, _ = update_scan_job_state(
        tmp_path,
        match_job.id,
        state="applied",
        app_id="2026-12/acme-fintech_backend-net-developer",
    )
    assert updated.state == "applied"
    assert updated.app_id == "2026-12/acme-fintech_backend-net-developer"


def test_blockers_continue_waiter_vs_detached_and_resolve(tmp_path: Path) -> None:
    state = upsert_scan_results(tmp_path, _sample_scan_jobs())
    job = state.jobs[0]

    # Live waiter PID (current test process)
    blk_live, st1 = add_scan_blocker(
        tmp_path,
        kind="questionnaire",
        title="Answer Workday screening questions",
        message="What is your expected monthly salary?",
        url="https://acme.wd1.myworkdayjobs.com/apply",
        company=job.company,
        role=job.role,
        platform="Workday",
        job_id=job.id,
        waiter_pid=os.getpid(),
    )
    assert st1.active_scan.status == "blocked"
    assert next(j for j in st1.jobs if j.id == job.id).state == "needs_action"

    resumed_blk, waiter_alive, st2 = continue_scan_blocker(
        tmp_path, blk_live.id, user_note="$18,000 MXN"
    )
    assert waiter_alive is True
    assert resumed_blk.status == "resumed"
    assert resumed_blk.user_note == "$18,000 MXN"
    assert st2.active_scan.status == "applying"

    resolved_blk, st3 = resolve_scan_blocker(tmp_path, blk_live.id, mark_applied=True, app_id="2026-12/acme")
    assert resolved_blk.status == "resolved"
    assert next(j for j in st3.jobs if j.id == job.id).state == "applied"

    # Detached (no waiter_pid)
    blk_detached, _ = add_scan_blocker(
        tmp_path,
        kind="login",
        title="Sign in to OCC",
        url="https://www.occ.com.mx/login",
    )
    _, waiter_alive_2, _ = continue_scan_blocker(tmp_path, blk_detached.id)
    assert waiter_alive_2 is False


def test_custom_titles_and_clear_preserves_titles(tmp_path: Path) -> None:
    add_custom_title(tmp_path, "Analista de Bases de Datos SQL")
    add_custom_title(tmp_path, "analista de bases de datos sql")  # dedup
    state = add_custom_title(tmp_path, "Technical Support Engineer")
    assert state.custom_titles == ["Analista de Bases de Datos SQL", "Technical Support Engineer"]

    state = remove_custom_title(tmp_path, "technical support engineer")
    assert state.custom_titles == ["Analista de Bases de Datos SQL"]

    upsert_scan_results(tmp_path, _sample_scan_jobs())
    cleared = clear_scan_results(tmp_path, scope="all")
    assert cleared.jobs == []
    assert cleared.blockers == []
    assert cleared.active_scan.status == "idle"
    assert cleared.custom_titles == ["Analista de Bases de Datos SQL"]
