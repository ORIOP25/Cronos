"""Planned credit triggers, confirmation gate, and joint absence updates (phase 1, S18b).

Covers F1-R37, F1-R40, F1-R41, F1-R42, F1-R44, F1-R45, F1-D30 triggers,
hourly supervisor worker isolation, teacher absence reporting on auto-counted
lessons under any switch state, and joint-lesson partial OCCURRENCE via
``absent_class_ids``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from joint_lesson_support import add_joint_lesson, seed_joint_pair
from sqlalchemy import event, func, select, text
from test_opening_hours import _load
from test_planned_credit import (
    FIRST_DAY,
    NOW,
    _add_log,
    _given,
    _lessons,
    _log,
    _past_lesson,
    _school,
    _settle,
)
from test_planned_credit_absences import _substitution_school

from app import models, schemas
from app.celery_worker import celery_app
from app.core.exceptions import PUBLIC_ERROR_CATALOG, AppError
from app.scheduler.infrastructure import jobs as scheduler_jobs
from app.scheduler.infrastructure.models import (
    CurricularExecution,
    SchedulerJobV1,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerProposalV1,
)
from app.scheduler.infrastructure.operations import (
    OperationsError,
    adjust_class_progress,
    record_lesson_log,
    week_schedule,
)
from app.scheduler.infrastructure.planned_credit import (
    SettleResult,
    count_unsettled_past_lessons,
    settle_past_lessons,
    settle_past_substitutions,
)
from app.scheduler.infrastructure.proposals import approve_proposal
from app.services import (
    class_service,
    dashboard_service,
    grid_change_service,
    internship_flow_service,
)
from app.services.school_year_reset_service import SchoolYearResetService
from tests._support.db_fixtures import (
    RuntimeTestingSessionLocal,
    create_teacher_user,
)
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql

SETTINGS_URL = "/api/v1/school/settings/"


def _headers(clerk_user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_{clerk_user_id}"}


def test_public_error_catalog_defines_lesson_credit_confirmation_required() -> None:
    entry = PUBLIC_ERROR_CATALOG.get("lesson_credit_confirmation_required")
    assert entry is not None
    assert isinstance(entry.get("message"), str) and len(entry["message"].strip()) > 0


async def test_r37_turning_logs_off_requires_confirmation_then_settles_on_confirm(
    db_session, async_client, monkeypatch
):
    seed, version = await _school(db_session, prefix="r37", logs_enabled=True, module_minutes=3000)
    await _lessons(db_session, seed, version, 30, minutes=60)
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: NOW)

    first = await async_client.post(
        SETTINGS_URL,
        json={"lesson_logs_enabled": False},
        headers=_headers("r37_admin"),
    )

    assert first.status_code == 409, first.text
    detail = first.json()["detail"]
    assert detail["code"] == "lesson_credit_confirmation_required"
    assert (
        detail["message"] == PUBLIC_ERROR_CATALOG["lesson_credit_confirmation_required"]["message"]
    )
    assert detail["context"] == {"lessons": 30, "minutes": 1800}

    settings_row = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    await db_session.refresh(settings_row)
    assert settings_row.lesson_logs_enabled is True
    assert settings_row.lesson_approval_enabled is True
    assert await _given(db_session, seed) == 0

    confirmed = await async_client.post(
        SETTINGS_URL,
        json={"lesson_logs_enabled": False, "confirm_lesson_credit": True},
        headers=_headers("r37_admin"),
    )

    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["lesson_logs_enabled"] is False
    assert confirmed.json()["lesson_approval_enabled"] is False
    assert await _given(db_session, seed) == 1800
    auto_logs = await db_session.scalar(
        select(func.count()).where(
            SchedulerLessonLogV1.organization_id == seed.organization.id,
            SchedulerLessonLogV1.status == "COMPLETED",
            SchedulerLessonLogV1.counted_automatically.is_(True),
        )
    )
    assert auto_logs == 30


async def test_count_unsettled_past_lessons_matches_settlement_rules_read_only(db_session):
    seed, version = await _school(db_session, prefix="cnt", logs_enabled=True, module_minutes=180)
    lessons = await _lessons(db_session, seed, version, 6, minutes=60)
    # 0: unlogged (fits: 60)
    # 1: REJECTED (fits: 60)
    await _add_log(db_session, seed, lessons[1], status="REJECTED")
    # 2: REVOKED (fits: 60)
    await _add_log(db_session, seed, lessons[2], status="REVOKED")
    # 3: unlogged, beyond 180m capacity -> 0 minutes, must NOT count
    # 4: OCCURRENCE -> waiting, must NOT count
    await _add_log(db_session, seed, lessons[4], status="OCCURRENCE")
    # 5: COMPLETED -> already counts, must NOT count
    await _add_log(db_session, seed, lessons[5], status="COMPLETED")
    # Future lesson -> must NOT count
    future_start = NOW + timedelta(days=2)
    future = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="future",
        school_date=future_start.date(),
        start=future_start,
        end=future_start + timedelta(minutes=60),
        credit_minutes=60,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=future.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    await db_session.commit()

    preview = await count_unsettled_past_lessons(db_session, seed.organization.id, seed.year, NOW)

    assert preview == schemas.LessonCreditConfirmation(lessons=3, minutes=180)
    assert await db_session.scalar(select(func.count()).select_from(CurricularExecution)) == 0


async def test_r41_turning_logs_on_settles_past_lessons_first(
    db_session, async_client, monkeypatch
):
    seed, version = await _school(db_session, prefix="r41", logs_enabled=False)
    ended_ten_min_ago = NOW - timedelta(minutes=70)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="ten-min-ago",
        school_date=ended_ten_min_ago.date(),
        start=ended_ten_min_ago,
        end=NOW - timedelta(minutes=10),
        credit_minutes=60,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    await db_session.commit()
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: NOW)

    response = await async_client.post(
        SETTINGS_URL,
        json={"lesson_logs_enabled": True, "lesson_approval_enabled": True},
        headers=_headers("r41_admin"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["lesson_logs_enabled"] is True
    assert await _given(db_session, seed) == 60
    log = await _log(db_session, lesson.id)
    assert (log.status, log.counted_automatically) == ("COMPLETED", True)
    insights = await dashboard_service.get_dashboard_insights(
        db_session, seed.organization.id, now=NOW
    )
    assert insights.teacher_missing_logs == []


async def test_r44_proposal_approval_settles_past_lessons_and_carries_auto_logs(
    db_session, monkeypatch
):
    # Proposal generated at 08:00 UTC (09:00 Lisbon); two lessons pass by 14:00 UTC; approve at 14:00 UTC.
    from app import scheduler_v1_worker as worker
    from tests._support.db_fixtures import TestingSessionLocal, test_engine

    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="r44_admin",
        clerk_org_id="r44_org",
        module_minutes=150,
    )
    # Seed has Monday 09:00 and Tuesday 09:00. Replace with Tuesday 10:00 & 12:00 Lisbon
    # (09:00-09:50 and 11:00-11:50 UTC) plus Monday 09:00 Lisbon so 2 lessons pass on 2026-09-01.
    await db_session.execute(
        text("DELETE FROM timeslot WHERE organization_id = :org_id AND day_of_week = 1"),
        {"org_id": seed.organization.id},
    )
    db_session.add_all(
        (
            models.OrganizationSettings(
                organization_id=seed.organization.id,
                lesson_logs_enabled=False,
                lesson_approval_enabled=False,
                repair_stability_window_days=14,
            ),
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=1,
                start_time=time(10, 0),
                end_time=time(10, 50),
            ),
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=1,
                start_time=time(12, 0),
                end_time=time(12, 50),
            ),
        )
    )
    t_gen = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)  # 09:00 Lisbon, before 10:00 and 12:00
    t_approve = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)  # 15:00 Lisbon, after both ended
    await db_session.commit()

    monkeypatch.setattr(worker, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(worker, "engine_async", test_engine)
    monkeypatch.setattr(worker, "_now", lambda: t_gen)
    monkeypatch.setattr(worker, "RECOVERY_ASSESSMENT_SECONDS", 0.0)

    # Generate and approve initial schedule v1 at 08:00 UTC
    await scheduler_jobs.enqueue_generation(
        db_session,
        seed.organization.id,
        idempotency_key="r44-v1",
        requested_by_membership_id=seed.membership.id,
        now_utc=t_gen,
    )
    await worker.process_next_jobs()
    v1_proposal = await db_session.scalar(
        select(SchedulerProposalV1).where(
            SchedulerProposalV1.organization_id == seed.organization.id,
            SchedulerProposalV1.status == "PENDING",
        )
    )
    v1_approval = await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=v1_proposal.id,
        decided_by_membership_id=seed.membership.id,
        now_utc=t_gen,
    )

    # Trigger adaptive recovery at 08:00 UTC -> generates proposal v2 while all lessons are still future
    seed.state.planning_revision += 1
    await db_session.commit()
    await scheduler_jobs.enqueue_generation(
        db_session,
        seed.organization.id,
        idempotency_key="r44-v2",
        requested_by_membership_id=seed.membership.id,
        now_utc=t_gen,
    )
    await worker.process_next_jobs()
    v2_proposal = await db_session.scalar(
        select(SchedulerProposalV1).where(
            SchedulerProposalV1.organization_id == seed.organization.id,
            SchedulerProposalV1.status == "PENDING",
        )
    )
    assert v2_proposal is not None

    # At 14:00 UTC, 2 Tuesday lessons have passed; approve_proposal settles them and carries logs to v2
    approval = await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=v2_proposal.id,
        decided_by_membership_id=seed.membership.id,
        now_utc=t_approve,
    )

    assert approval.active_version_id == v2_proposal.version_id
    assert approval.active_version_id != v1_approval.active_version_id
    await db_session.refresh(v2_proposal)
    assert v2_proposal.status == "APPROVED"
    assert await _given(db_session, seed) == 100

    v2_logs = (
        await db_session.scalars(
            select(SchedulerLessonLogV1)
            .join(SchedulerLessonV1, SchedulerLessonV1.id == SchedulerLessonLogV1.lesson_id)
            .where(
                SchedulerLessonLogV1.organization_id == seed.organization.id,
                SchedulerLessonV1.version_id == v2_proposal.version_id,
            )
            .order_by(SchedulerLessonV1.starts_at)
        )
    ).all()
    assert len(v2_logs) == 2
    assert all((log.status, log.counted_automatically) == ("COMPLETED", True) for log in v2_logs)

    # A subsequent settlement does not double-count
    again = await settle_past_lessons(db_session, seed.organization.id, seed.year, t_approve)
    await db_session.commit()
    assert again == SettleResult()
    assert await _given(db_session, seed) == 100


async def test_r45_settlement_skips_during_active_generation_and_recovers_after(
    db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="r45_admin",
        clerk_org_id="r45_org",
        module_minutes=120,
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    # Seed an active version with one past lesson so settlement would normally credit it
    v1 = await add_version(db_session, seed, status="ACTIVE", digest="a" * 64)
    past_start = datetime(2026, 9, 1, 9, 0, tzinfo=UTC)
    past = await add_lesson(
        db_session,
        seed,
        v1,
        stable_key="r45-past",
        school_date=past_start.date(),
        start=past_start,
        end=past_start + timedelta(minutes=60),
        credit_minutes=60,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=past.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    # Enqueue a generation (QUEUED) at an earlier clock so past is still unsettled, or mark job QUEUED directly
    job = SchedulerJobV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        strategy="ADAPTIVE_RECOVERY",
        status="QUEUED",
        origin="r45-job",
        revision=1,
        attempt_token=1,
        requested_by_membership_id=seed.membership.id,
        base_version_id=v1.id,
        input_revision_used=seed.state.input_revision,
        planning_revision_used=seed.state.planning_revision,
        snapshot_digest="a" * 64,
        queued_at=NOW,
    )
    db_session.add(job)
    await db_session.commit()

    # While QUEUED: zero credits, revision untouched
    rev_before = (seed.state.input_revision, seed.state.planning_revision)
    during_queued = await settle_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    await db_session.commit()
    assert during_queued == SettleResult()
    assert await _given(db_session, seed) == 0

    # While RUNNING: still zero credits
    job.status = "RUNNING"
    await db_session.commit()
    during_running = await settle_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    await db_session.commit()
    assert during_running == SettleResult()
    assert await _given(db_session, seed) == 0
    await db_session.refresh(seed.state)
    assert (seed.state.input_revision, seed.state.planning_revision) == rev_before

    # Once job finishes (SUCCEEDED), next settlement recovers the past lesson
    job.status = "SUCCEEDED"
    job.finished_at = NOW
    await db_session.commit()
    recovered = await settle_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    await db_session.commit()
    assert recovered == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed) == 60


async def test_r40_school_year_reset_with_opening_hours_and_auto_lessons_stays_zero_after_settle(
    db_session,
):
    seed, version = await _school(
        db_session, prefix="r40c", logs_enabled=False, module_minutes=1500
    )
    await _load(db_session, seed, {"A": "10"})
    await _lessons(db_session, seed, version, 5, minutes=60)
    await _settle(db_session, seed)
    assert await _given(db_session, seed) == 900

    await SchoolYearResetService(db_session).reset_year(
        seed.organization.id, reset_by_membership_id=seed.membership.id
    )
    await db_session.commit()

    after_reset = await _settle(db_session, seed)
    assert after_reset == SettleResult()
    assert await _given(db_session, seed) == 0
    auto_logs = await db_session.scalar(
        select(func.count()).where(
            SchedulerLessonLogV1.organization_id == seed.organization.id,
            SchedulerLessonLogV1.status == "COMPLETED",
            SchedulerLessonLogV1.counted_automatically.is_(True),
        )
    )
    assert auto_logs == 5  # Existing logs on SUPERSEDED version stay historical, nothing recreated


async def test_r42_grid_change_with_logs_off_does_not_block_and_settles_past_lessons(
    db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="r42t_admin", clerk_org_id="r42t_org", module_minutes=300
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=date(2026, 9, 1),
            school_hard_end_date=date(2027, 7, 31),
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    active = await add_version(db_session, seed, status="ACTIVE")
    past_start, past_end = lesson_interval(date(2026, 9, 14), 9, 60)
    lesson = await add_lesson(
        db_session,
        seed,
        active,
        stable_key="1",
        school_date=past_start.date(),
        start=past_start,
        end=past_end,
        credit_minutes=60,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    await db_session.commit()

    proposal_grid = schemas.TimeslotBulkCreate(
        start_time="09:00",
        end_time="12:00",
        slot_duration_minutes=50,
        break_duration_minutes=10,
        break_overrides=[],
        days_of_week=[0],
    )
    preview = await grid_change_service.preview_grid_change(
        db_session,
        seed.organization.id,
        schemas.GridChangePreviewRequest(timeslots=proposal_grid),
    )
    assert preview.can_propose is True
    assert preview.lessons_without_closure == []
    # Preview is read-only
    assert await _given(db_session, seed) == 0

    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: NOW)
    proposed = await grid_change_service.propose_grid_change(
        db_session,
        seed.organization.id,
        schemas.GridChangeProposeRequest(
            timeslots=proposal_grid,
            fingerprint=preview.fingerprint,
            decisions=[],
        ),
        membership_id=seed.membership.id,
    )

    assert proposed.status == "QUEUED"
    assert await _given(db_session, seed) == 60
    assert (await _log(db_session, lesson.id)).counted_automatically is True


async def test_enqueue_generation_settles_past_lessons_before_snapshot(db_session):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="enq_admin", clerk_org_id="enq_org", module_minutes=180
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    active = await add_version(db_session, seed, status="ACTIVE")
    await _past_lesson(db_session, seed, active, index=0, minutes=60, stable_key="1")
    seed.state.planning_revision += 1
    await db_session.commit()

    outcome = await scheduler_jobs.enqueue_generation(
        db_session,
        seed.organization.id,
        idempotency_key="enq-settle",
        requested_by_membership_id=seed.membership.id,
        now_utc=NOW,
    )

    assert outcome.job.status == "QUEUED"
    assert await _given(db_session, seed) == 60


async def test_adjust_class_progress_settles_past_lessons_before_computing_delta(db_session):
    seed, version = await _school(db_session, prefix="adj", logs_enabled=False, module_minutes=300)
    await _past_lesson(db_session, seed, version, index=0, minutes=60)

    handled = await adjust_class_progress(
        db_session,
        seed.organization.id,
        seed.class_.id,
        [schemas.ClassProgressUpdate(module_id=seed.module.id, hours_completed=2.0)],
        membership_id=seed.membership.id,
        now_utc=NOW,
    )
    await db_session.commit()

    assert handled is True
    assert await _given(db_session, seed) == 120
    # 1 auto-counted execution (60) + 1 manual adjustment (+60, not +120)
    origins = list(
        await db_session.scalars(
            select(CurricularExecution.origin).where(
                CurricularExecution.organization_id == seed.organization.id
            )
        )
    )
    assert any(origin.startswith("lesson-log:") for origin in origins)
    assert any(origin.startswith("manual-adjust:") for origin in origins)


async def test_update_class_subject_settles_past_lessons_before_hours_check(
    db_session, monkeypatch
):
    seed, version = await _school(db_session, prefix="ucs", logs_enabled=False, module_minutes=180)
    await _lessons(db_session, seed, version, 2, minutes=60)  # 120m given once settled
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: NOW)

    with pytest.raises(AppError) as excinfo:
        await class_service.update_class_subject(
            db_session,
            seed.class_.id,
            seed.subject.id,
            schemas.ClassSubjectUpdate(
                modules=[
                    schemas.ClassModuleValuesUpdate(
                        module_id=seed.module.id,
                        required_minutes=60,
                    )
                ]
            ),
            seed.organization.id,
            changed_by_membership_id=seed.membership.id,
        )

    assert excinfo.value.code == "module_hours_below_given"


async def test_internship_flow_create_and_update_settle_past_lessons_before_impact(
    db_session, monkeypatch
):
    seed, version = await _school(db_session, prefix="flow", logs_enabled=False, module_minutes=300)
    settings_row = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    settings_row.school_start_date = date(2026, 9, 1)
    settings_row.school_hard_end_date = date(2027, 7, 31)
    past = await _past_lesson(db_session, seed, version, index=0, minutes=60)
    await db_session.commit()
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: NOW)

    # Create flow covering the past lesson's date: since it already ended, it settles first
    # and requires NO confirmation and is NOT withdrawn as an absence.
    created = await internship_flow_service.create_flow(
        db_session,
        seed.organization.id,
        schemas.SchoolCalendarEventCreate(
            name="Estágio 1",
            start_date=past.school_date,
            end_date=past.school_date + timedelta(days=1),
            event_type=models.CalendarEventType.internship_flow,
            class_ids=[seed.class_.id],
        ),
        changed_by_membership_id=seed.membership.id,
    )
    await db_session.commit()

    assert await _given(db_session, seed) == 60
    log = await _log(db_session, past.id)
    assert (log.status, log.counted_automatically, log.withdrawn_at) == ("COMPLETED", True, None)

    # Add another past lesson on the next day and update flow to cover it: settles first too.
    past_two = await _past_lesson(db_session, seed, version, index=2, minutes=60)
    await internship_flow_service.update_flow(
        db_session,
        seed.organization.id,
        created.id,
        schemas.SchoolCalendarEventUpdate(
            name="Estágio 1",
            start_date=past.school_date,
            end_date=past_two.school_date,
            class_ids=[seed.class_.id],
        ),
        changed_by_membership_id=seed.membership.id,
    )
    await db_session.commit()

    assert await _given(db_session, seed) == 120
    log_two = await _log(db_session, past_two.id)
    assert (log_two.status, log_two.counted_automatically, log_two.withdrawn_at) == (
        "COMPLETED",
        True,
        None,
    )


async def test_hourly_supervisor_beat_and_per_org_error_isolation(db_session, monkeypatch):
    from app import scheduler_recovery_worker as worker

    entry = celery_app.conf.beat_schedule.get("scheduler-v1-settle-planned-credit-hourly")
    assert entry is not None
    assert entry["task"] == "scheduler.v1.settle_planned_credit"
    assert entry["schedule"] == 3600.0
    assert entry["options"]["queue"] == "scheduler-supervisor"

    seed_fail, version_fail = await _school(db_session, prefix="sup_fail", logs_enabled=False)
    seed_ok, version_ok = await _school(db_session, prefix="sup_ok", logs_enabled=False)
    await _past_lesson(db_session, seed_fail, version_fail, index=0, minutes=60)
    await _past_lesson(db_session, seed_ok, version_ok, index=0, minutes=60)
    await db_session.commit()

    monkeypatch.setattr(worker, "SessionLocal", RuntimeTestingSessionLocal)
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: NOW)
    real_settle = worker.settle_past_lessons

    async def fail_for_first(db, org_id, year, now_utc):
        if org_id == seed_fail.organization.id:
            raise RuntimeError("boom in org 1")
        return await real_settle(db, org_id, year, now_utc)

    monkeypatch.setattr(worker, "settle_past_lessons", fail_for_first)

    summary = await worker._settle_planned_credit()

    assert summary["errors"] >= 1
    assert summary["lessons"] >= 1
    assert await _given(db_session, seed_fail) == 0
    assert await _given(db_session, seed_ok) == 60


@pytest.mark.parametrize("logs_after,approval_after", [(False, False), (True, True), (True, False)])
async def test_teacher_can_report_absence_on_auto_counted_lesson_under_any_switches(
    db_session, async_client, logs_after, approval_after
):
    seed, version = await _school(
        db_session, prefix=f"tocc_{logs_after}_{approval_after}", logs_enabled=False
    )
    teacher_user = await create_teacher_user(
        db_session,
        clerk_user_id=f"tocc_t_{logs_after}_{approval_after}",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    lesson = await _past_lesson(db_session, seed, version, index=0, minutes=60)
    await _settle(db_session, seed)
    assert await _given(db_session, seed) == 60

    settings_row = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    settings_row.lesson_logs_enabled = logs_after
    settings_row.lesson_approval_enabled = approval_after
    await db_session.commit()

    slots = await week_schedule(
        db_session,
        seed.organization.id,
        week_start=FIRST_DAY.date() - timedelta(days=FIRST_DAY.weekday()),
        class_id=None,
        teacher_id=seed.assignment.teacher_id,
        now_utc=NOW,
    )
    slot = next(row for row in slots if row["scheduler_lesson_id"] == lesson.id)
    assert slot["can_create_occurrence"] is True

    response = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson.id}/log",
        json={"status": "OCCURRENCE", "summary": "Falta do professor", "notes": "Doença"},
        headers=_headers(teacher_user.clerk_user_id),
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "OCCURRENCE"
    assert await _given(db_session, seed) == 0
    log = await _log(db_session, lesson.id)
    assert (log.status, log.counted_automatically) == ("OCCURRENCE", False)


async def test_joint_occurrence_with_absent_class_ids_touches_only_absent_class(
    db_session, async_client
):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="jocc_admin", clerk_org_id="jocc_org", module_minutes=600
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    teacher_user = await create_teacher_user(
        db_session,
        clerk_user_id="jocc_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="jocc-1", start=FIRST_DAY, minutes=60
    )
    await db_session.commit()

    await _settle(db_session, seed)
    assert await _given(db_session, seed, seed.assignment.id) == 60
    assert await _given(db_session, seed, assignment_b.id) == 60

    response = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson_a.id}/log",
        json={
            "status": "OCCURRENCE",
            "summary": "Turma A faltou.",
            "notes": "Visita de estudo",
            "absent_class_ids": [seed.class_.id],
        },
        headers=_headers(teacher_user.clerk_user_id),
    )

    assert response.status_code == 200, response.text
    log_a = await _log(db_session, lesson_a.id)
    log_b = await _log(db_session, lesson_b.id)
    assert (log_a.status, log_a.counted_automatically, log_a.summary, log_a.notes) == (
        "OCCURRENCE",
        False,
        "Turma A faltou.",
        "Visita de estudo",
    )
    assert (log_b.status, log_b.counted_automatically) == ("COMPLETED", True)
    assert await _given(db_session, seed, seed.assignment.id) == 0
    assert await _given(db_session, seed, assignment_b.id) == 60

    # Existing validations on absent_class_ids still hold for OCCURRENCE
    with pytest.raises(OperationsError) as all_err:
        await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=lesson_a.id,
            status="OCCURRENCE",
            summary="Todas",
            notes=None,
            now_utc=NOW,
            absent_class_ids=[seed.class_.id, class_b.id],
        )
    assert all_err.value.code == "absent_classes_all"

    with pytest.raises(OperationsError) as unk_err:
        await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=lesson_a.id,
            status="OCCURRENCE",
            summary="Desconhecida",
            notes=None,
            now_utc=NOW,
            absent_class_ids=[999_999],
        )
    assert unk_err.value.code == "absent_class_unknown"


async def test_settle_past_substitutions_batches_origin_query_once_per_run(db_session):
    seed, _version, _lessons_list, _teacher, _module, _sub = await _substitution_school(
        db_session, prefix="batch", lessons=4
    )
    queries: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        if "curricular_execution" in statement:
            queries.append(statement)

    sync_engine = (
        db_session.bind.sync_engine if hasattr(db_session.bind, "sync_engine") else db_session.bind
    )
    event.listen(sync_engine, "before_cursor_execute", _capture)
    try:
        result = await settle_past_substitutions(db_session, seed.organization.id, seed.year, NOW)
        await db_session.commit()
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture)

    assert result.lessons == 4
    # One batched read of the substitution origins (not 2 per block = 8) and one of the hours
    # written by hand, whose total already holds the earlier lessons; plus inserts.
    select_origin_queries = [
        q
        for q in queries
        if q.lstrip().upper().startswith("SELECT") and ("substitution:" in q or "LIKE" in q.upper())
    ]
    assert len(select_origin_queries) == 2


@pytest.mark.parametrize("initial_logs", [False, True])
@pytest.mark.parametrize("job_status", ["QUEUED", "RUNNING"])
async def test_lesson_switches_refuse_while_generation_is_active(
    db_session, async_client, monkeypatch, initial_logs, job_status
):
    prefix = f"genblk_{int(initial_logs)}_{job_status.lower()}"
    seed, version = await _school(
        db_session, prefix=prefix, logs_enabled=initial_logs, module_minutes=300
    )
    await _past_lesson(db_session, seed, version, index=0, minutes=60)
    db_session.add(
        SchedulerJobV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            strategy="ADAPTIVE_RECOVERY",
            status=job_status,
            origin=f"{prefix}-job",
            revision=1,
            attempt_token=1,
            requested_by_membership_id=seed.membership.id,
            base_version_id=version.id,
            input_revision_used=seed.state.input_revision,
            planning_revision_used=seed.state.planning_revision,
            snapshot_digest="a" * 64,
            queued_at=NOW,
        )
    )
    await db_session.commit()
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: NOW)

    response = await async_client.post(
        SETTINGS_URL,
        json={
            "lesson_logs_enabled": not initial_logs,
            "lesson_approval_enabled": not initial_logs,
            "confirm_lesson_credit": True,
        },
        headers=_headers(f"{prefix}_admin"),
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "conflict"
    settings_row = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    await db_session.refresh(settings_row)
    assert settings_row.lesson_logs_enabled is initial_logs
    assert settings_row.lesson_approval_enabled is initial_logs
    assert await _given(db_session, seed) == 0


async def test_count_unsettled_past_lessons_accounts_for_regular_credit_before_substitutions(
    db_session,
):
    seed, version, _absent, _teacher, module, substitute = await _substitution_school(
        db_session, prefix="subroom", lessons=1, module_minutes=60
    )
    regular_start = FIRST_DAY + timedelta(days=2)
    regular = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="subroom-reg",
        school_date=regular_start.date(),
        start=regular_start,
        end=regular_start + timedelta(minutes=60),
        credit_minutes=60,
        assignment_id=substitute.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=regular.id,
            module_id=module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    await db_session.commit()

    preview = await count_unsettled_past_lessons(db_session, seed.organization.id, seed.year, NOW)

    assert preview == schemas.LessonCreditConfirmation(lessons=1, minutes=60)

    settled = await settle_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    await db_session.commit()
    assert (settled.lessons, settled.minutes) == (1, 60)


async def test_joint_occurrence_with_absent_class_ids_for_non_primary_sibling_class(
    db_session, async_client
):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="joccb_admin", clerk_org_id="joccb_org", module_minutes=600
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    teacher_user = await create_teacher_user(
        db_session,
        clerk_user_id="joccb_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="joccb-1", start=FIRST_DAY, minutes=60
    )
    await db_session.commit()

    await _settle(db_session, seed)
    assert await _given(db_session, seed, seed.assignment.id) == 60
    assert await _given(db_session, seed, assignment_b.id) == 60

    response = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson_a.id}/log",
        json={
            "status": "OCCURRENCE",
            "summary": "Turma B faltou.",
            "notes": "Atividade externa",
            "absent_class_ids": [class_b.id],
        },
        headers=_headers(teacher_user.clerk_user_id),
    )

    assert response.status_code == 200, response.text
    log_a = await _log(db_session, lesson_a.id)
    log_b = await _log(db_session, lesson_b.id)
    assert (log_a.status, log_a.counted_automatically) == ("COMPLETED", True)
    assert (log_b.status, log_b.counted_automatically, log_b.summary, log_b.notes) == (
        "OCCURRENCE",
        False,
        "Turma B faltou.",
        "Atividade externa",
    )
    assert await _given(db_session, seed, seed.assignment.id) == 60
    assert await _given(db_session, seed, assignment_b.id) == 0


async def test_soft_reset_clears_pending_reviews_on_superseded_versions(db_session):
    seed, version = await _school(
        db_session, prefix="rst_rev", logs_enabled=True, module_minutes=300
    )
    lesson = await _past_lesson(db_session, seed, version, index=0, minutes=60)
    await _add_log(db_session, seed, lesson, status="OCCURRENCE")
    await db_session.commit()

    assert (
        await scheduler_jobs.count_pending_reviews(db_session, seed.organization.id, seed.year.id)
        == 1
    )

    await SchoolYearResetService(db_session).reset_year(
        seed.organization.id, reset_by_membership_id=seed.membership.id
    )
    await db_session.commit()

    assert (
        await scheduler_jobs.count_pending_reviews(db_session, seed.organization.id, seed.year.id)
        == 0
    )
