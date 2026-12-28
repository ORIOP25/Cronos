"""Late absences, cancelled absences and past substitutions of a school without lesson logs (S18a).

Scenario IDs (F1-R09, R20, R27) and decisions (F1-D27, D28, D31) come from the phase 1
WBS. The settlement is a function nobody schedules yet, so the tests call it with the
instant they want.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from joint_lesson_support import add_joint_lesson, add_joint_subject, seed_joint_pair
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from test_lesson_approval import _joint_substitution
from test_module_teacher_change import _teacher
from test_planned_credit import FIRST_DAY, NOW, _given, _lessons, _log, _past_lesson, _school

from app import models, schemas
from app.scheduler.domain.debt import DebtOrigin
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure import planned_credit
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularExecution,
    CurricularExecutionCredit,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerRecoveryReservationV1,
)
from app.scheduler.infrastructure.operations import (
    OperationsError,
    record_lesson_log,
    record_operational_lesson_log,
    week_schedule,
)
from app.scheduler.infrastructure.planned_credit import (
    CREDIT_FAILED_WARNING,
    NO_MODULES_SUBSTITUTION_WARNING,
    NO_ROOM_SUBSTITUTION_WARNING,
    SUBSTITUTION_FAILED_WARNING,
    CreditWarning,
    SettleResult,
    settle_past_lessons,
)
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_open_debt,
    record_debt,
    record_execution,
)
from app.scheduler.infrastructure.proposals import _repoint_lesson_logs
from app.services import class_service
from tests._support.db_fixtures import create_teacher_profile, create_teacher_user
from tests._support.scheduler_v1 import add_lesson, add_version

pytestmark = pytest.mark.postgresql

LATER = NOW + timedelta(days=3)
GIVEN = models.LessonOccurrenceStatus.GIVEN
GAP = models.LessonOccurrenceStatus.GAP
SUBSTITUTED = models.LessonOccurrenceStatus.SUBSTITUTED


def _headers(clerk_user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_{clerk_user_id}"}


async def _settle_at(db_session, seed, now: datetime) -> SettleResult:
    result = await settle_past_lessons(db_session, seed.organization.id, seed.year, now)
    await db_session.commit()
    return result


async def _report(
    db_session, seed, lesson, *, now: datetime, teacher: bool = True, include_siblings: bool = True
) -> None:
    """The lesson's absence, reported the way a teacher does it (or the direction)."""
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta comunicada.",
        notes=None,
        now_utc=now,
        planning_relevant=True,
        requires_approval=teacher,
        enforce_switches=True,
        include_siblings=include_siblings,
    )
    await db_session.commit()


async def _decide(db_session, seed, lesson, status, *, now: datetime, **extra) -> dict:
    log = await _log(db_session, lesson.id)
    item = await occurrences_v1.get_occurrence(db_session, seed.organization.id, log.id, now)
    decided = await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        log.id,
        schemas.LessonOccurrenceUpdate(status=status, version=item["version"], **extra),
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    await db_session.commit()
    return decided


async def _cancel(db_session, seed, lesson, *, now: datetime) -> None:
    log = await _log(db_session, lesson.id)
    await occurrences_v1.cancel_occurrence(
        db_session,
        seed.organization.id,
        log.id,
        version=log.revision,
        reason="Falta anulada",
        cancelled_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    await db_session.commit()


async def _debt(db_session, seed, assignment_id: int | None = None) -> int:
    open_debt, _ = await load_open_debt(
        db_session, seed.organization.id, [assignment_id or seed.assignment.id]
    )
    return sum(open_debt.values())


async def _ledger(db_session, origin: str) -> list[int]:
    """Net minutes of every ledger entry of one origin, oldest first."""
    await db_session.commit()
    rows = await db_session.execute(
        select(func.sum(CurricularExecutionCredit.delta_minutes))
        .join(CurricularExecution, CurricularExecution.id == CurricularExecutionCredit.execution_id)
        .where(CurricularExecution.origin == origin)
        .group_by(CurricularExecution.id)
        .order_by(CurricularExecution.id)
    )
    return [int(minutes) for (minutes,) in rows.all()]


def _origin(lesson) -> str:
    return f"lesson-log:{lesson.id}"


async def _counted_school(db_session, prefix: str, count: int = 1):
    seed, version = await _school(db_session, prefix=prefix)
    lessons = await _lessons(db_session, seed, version, count)
    await _settle_at(db_session, seed, NOW)
    return seed, version, lessons


async def test_f1_r09_a_late_absence_takes_the_hours_out_and_the_decision_creates_the_debt(
    db_session,
):
    seed, _version, (lesson,) = await _counted_school(db_session, "r09")
    assert await _given(db_session, seed) == 60

    await _report(db_session, seed, lesson, now=LATER)

    assert await _given(db_session, seed) == 0
    absence = await _log(db_session, lesson.id)
    assert (absence.status, absence.decision, absence.counted_automatically) == (
        "OCCURRENCE",
        None,
        False,
    )
    assert await _debt(db_session, seed) == 0
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _given(db_session, seed) == 0

    await _decide(db_session, seed, lesson, GAP, now=LATER)

    assert await _debt(db_session, seed) == 60
    assert await _given(db_session, seed) == 0
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _ledger(db_session, _origin(lesson)) == [60, -60]


async def test_f1_r20_a_cancelled_furo_counts_the_lesson_again_and_the_debt_goes(db_session):
    seed, _version, (lesson,) = await _counted_school(db_session, "r20")
    await _report(db_session, seed, lesson, now=LATER)
    await _decide(db_session, seed, lesson, GAP, now=LATER)
    assert await _debt(db_session, seed) == 60

    await _cancel(db_session, seed, lesson, now=LATER)

    assert await _debt(db_session, seed) == 0
    assert await _given(db_session, seed) == 0
    assert await _settle_at(db_session, seed, LATER) == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed) == 60
    assert await _debt(db_session, seed) == 0
    counted = await _log(db_session, lesson.id)
    assert (counted.status, counted.decision, counted.counted_automatically) == (
        "COMPLETED",
        None,
        True,
    )
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _ledger(db_session, _origin(lesson)) == [60, -60, 60]


async def test_f1_r20_a_cancelled_absence_of_a_lesson_never_counted_counts_it(db_session):
    seed, version = await _school(db_session, prefix="r20n")
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await _report(db_session, seed, lesson, now=lesson.ends_at)
    await _decide(db_session, seed, lesson, GAP, now=lesson.ends_at)
    assert await _settle_at(db_session, seed, NOW) == SettleResult()
    assert (await _debt(db_session, seed), await _given(db_session, seed)) == (60, 0)

    await _cancel(db_session, seed, lesson, now=NOW)
    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(lessons=1, minutes=60)
    assert (await _debt(db_session, seed), await _given(db_session, seed)) == (0, 60)
    assert await _ledger(db_session, _origin(lesson)) == [60]


async def test_a_cancelled_absence_of_a_lesson_still_ahead_waits_for_its_end(db_session):
    seed, version = await _school(db_session, prefix="r20f")
    (lesson,) = await _lessons(db_session, seed, version, 1)
    before_end = lesson.ends_at - timedelta(minutes=10)
    await _report(db_session, seed, lesson, now=before_end)
    await _cancel(db_session, seed, lesson, now=before_end)

    assert await _settle_at(db_session, seed, before_end) == SettleResult()
    assert (await _log(db_session, lesson.id)).status == "REVOKED"
    assert await _given(db_session, seed) == 0

    assert await _settle_at(db_session, seed, lesson.ends_at) == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed) == 60


async def test_f1_d28_an_absence_decided_as_given_counts_and_belongs_to_the_decision(db_session):
    seed, _version, (lesson,) = await _counted_school(db_session, "d28")
    await _report(db_session, seed, lesson, now=LATER)

    await _decide(db_session, seed, lesson, GIVEN, now=LATER)

    assert await _given(db_session, seed) == 60
    log = await _log(db_session, lesson.id)
    assert (log.status, log.decision, log.counted_automatically) == ("COMPLETED", "GIVEN", False)
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _ledger(db_session, _origin(lesson)) == [60, -60, 60]


async def test_f1_d28_a_furo_decided_as_given_pays_the_debt(db_session):
    seed, _version, (lesson,) = await _counted_school(db_session, "d28f")
    await _report(db_session, seed, lesson, now=LATER)
    await _decide(db_session, seed, lesson, GAP, now=LATER)

    await _decide(db_session, seed, lesson, GIVEN, now=LATER)

    assert (await _debt(db_session, seed), await _given(db_session, seed)) == (0, 60)
    assert await _settle_at(db_session, seed, LATER) == SettleResult()


async def test_a_given_decision_changed_to_furo_takes_the_hours_out_exactly_once(db_session):
    seed, _version, (lesson,) = await _counted_school(db_session, "d28c")
    await _report(db_session, seed, lesson, now=LATER)
    await _decide(db_session, seed, lesson, GIVEN, now=LATER)

    await _decide(db_session, seed, lesson, GAP, now=LATER)

    assert (await _debt(db_session, seed), await _given(db_session, seed)) == (60, 0)
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _ledger(db_session, _origin(lesson)) == [60, -60, 60, -60]


async def test_a_given_decision_cancelled_counts_the_lesson_once(db_session):
    seed, _version, (lesson,) = await _counted_school(db_session, "d28x")
    await _report(db_session, seed, lesson, now=LATER)
    await _decide(db_session, seed, lesson, GIVEN, now=LATER)

    await _cancel(db_session, seed, lesson, now=LATER)
    await _settle_at(db_session, seed, LATER)
    await _settle_at(db_session, seed, LATER)

    assert await _given(db_session, seed) == 60
    assert await _ledger(db_session, _origin(lesson)) == [60, -60, 60, -60, 60]


async def test_an_undecided_absence_is_never_recounted(db_session):
    seed, _version, (lesson,) = await _counted_school(db_session, "open")
    await _report(db_session, seed, lesson, now=LATER)

    for moment in (LATER, LATER + timedelta(days=1)):
        assert await _settle_at(db_session, seed, moment) == SettleResult()

    assert (await _given(db_session, seed), await _debt(db_session, seed)) == (0, 0)


async def test_a_joint_lesson_with_one_class_absent_reported_late_keeps_the_other_counted(
    db_session,
):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="jlate_admin", clerk_org_id="jlate_org", module_minutes=600
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    lesson_a, lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="j1", start=FIRST_DAY, minutes=60
    )
    await db_session.commit()
    assert await _settle_at(db_session, seed, NOW) == SettleResult(lessons=2, minutes=120)

    await _report(db_session, seed, lesson_b, now=LATER, include_siblings=False)

    assert await _given(db_session, seed, seed.assignment.id) == 60
    assert await _given(db_session, seed, assignment_b.id) == 0
    assert (await _log(db_session, lesson_a.id)).counted_automatically is True
    assert (await _log(db_session, lesson_b.id)).counted_automatically is False
    assert await _settle_at(db_session, seed, LATER) == SettleResult()

    await _decide(db_session, seed, lesson_b, GAP, now=LATER, class_ids=[class_b.id])

    assert await _debt(db_session, seed, assignment_b.id) == 60
    assert await _debt(db_session, seed, seed.assignment.id) == 0
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _given(db_session, seed, seed.assignment.id) == 60


async def test_a_teacher_reports_a_late_absence_over_http_and_only_for_their_own_lesson(
    db_session, async_client
):
    seed, version = await _school(db_session, prefix="http")
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await create_teacher_user(
        db_session,
        clerk_user_id="http_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    other = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Outro professor"
    )
    await create_teacher_user(
        db_session, clerk_user_id="http_other", org_id=seed.organization.id, teacher_id=other.id
    )
    await db_session.commit()
    await _settle_at(db_session, seed, NOW)
    url = f"/api/v1/schedule/lessons/{lesson.id}/log"
    body = {"status": "OCCURRENCE", "summary": "Falta comunicada.", "notes": None}

    refused = await async_client.put(url, json=body, headers=_headers("http_other"))

    assert refused.status_code == 403, refused.text
    assert await _given(db_session, seed) == 60

    reported = await async_client.put(url, json=body, headers=_headers("http_teacher"))

    assert reported.status_code == 200, reported.text
    assert reported.json()["status"] == "OCCURRENCE"
    assert await _given(db_session, seed) == 0
    assert (await _log(db_session, lesson.id)).counted_automatically is False


async def test_a_teacher_cannot_report_an_absence_over_a_lesson_the_direction_decided(
    db_session,
):
    seed, _version, (lesson,) = await _counted_school(db_session, "dir")
    await _report(db_session, seed, lesson, now=LATER)
    await _decide(db_session, seed, lesson, GIVEN, now=LATER)

    with pytest.raises(OperationsError) as refused:
        await _report(db_session, seed, lesson, now=LATER + timedelta(hours=1))

    assert refused.value.code == "lesson_counted"
    assert await _given(db_session, seed) == 60


async def test_with_lesson_logs_on_an_absence_over_an_approved_lesson_is_still_refused(db_session):
    seed, version = await _school(db_session, prefix="on", logs_enabled=True)
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Dada.",
        notes=None,
        now_utc=NOW,
    )
    await db_session.commit()

    with pytest.raises(OperationsError) as refused:
        await _report(db_session, seed, lesson, now=LATER)

    assert refused.value.code == "lesson_approved"
    assert await _given(db_session, seed) == 60


async def test_with_lesson_logs_on_a_cancelled_absence_is_not_counted_by_the_timetable(db_session):
    seed, version = await _school(db_session, prefix="onc", logs_enabled=True)
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await _report(db_session, seed, lesson, now=NOW, teacher=False)
    await _cancel(db_session, seed, lesson, now=NOW)

    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert (await _log(db_session, lesson.id)).status == "REVOKED"
    assert await _given(db_session, seed) == 0


# Past substitutions ---------------------------------------------------------------


async def _substitution_school(db_session, *, prefix: str, lessons: int = 1, module_minutes=600):
    """Class A absent and substituted by a teacher of another subject; logs off, 60 minutes."""
    seed, class_b, _assignment_b, _group = await seed_joint_pair(
        db_session,
        clerk_user_id=f"{prefix}_admin",
        clerk_org_id=f"{prefix}_org",
        module_minutes=600,
    )
    seed.year.timezone = "UTC"
    version = await add_version(db_session, seed, status="ACTIVE")
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    subject, teacher, module, assignments = await add_joint_subject(
        db_session, seed, class_b, name="Inglês", joint=False, module_minutes=module_minutes
    )
    absent = []
    for index in range(lessons):
        start = FIRST_DAY + timedelta(days=index)
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=start.weekday(),
                start_time=time(10, 0),
                end_time=time(11, 0),
            )
        )
        absent.append(await _past_lesson(db_session, seed, version, index=index))
    await db_session.commit()
    substitute = assignments[seed.class_.id]
    for lesson in absent:
        await _report(db_session, seed, lesson, now=lesson.starts_at, teacher=False)
        await _decide(
            db_session,
            seed,
            lesson,
            SUBSTITUTED,
            now=lesson.starts_at,
            substitute_teacher_id=teacher.id,
            substitute_subject_id=subject.id,
        )
    return seed, version, absent, teacher, module, substitute


def _substitution_origin(log, teacher) -> str:
    return f"substitution:{log.id}:{teacher.id}"


async def _block_of(db_session, lesson_id: int) -> models.OperationalScheduleBlock:
    log = await _log(db_session, lesson_id)
    return await db_session.scalar(
        select(models.OperationalScheduleBlock)
        .where(models.OperationalScheduleBlock.source_v1_lesson_log_id == log.id)
        .order_by(models.OperationalScheduleBlock.id.desc())
        .execution_options(populate_existing=True)
    )


async def _block_log(db_session, block_id: int) -> models.LessonLog | None:
    await db_session.commit()
    return await db_session.scalar(
        select(models.LessonLog)
        .where(models.LessonLog.operational_block_id == block_id)
        .execution_options(populate_existing=True)
    )


async def test_f1_r27_a_past_substitution_credits_the_substitute_subject_once(db_session):
    seed, version, (lesson,), teacher, module, substitute = await _substitution_school(
        db_session, prefix="r27"
    )
    debt_id = await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        substitute.id,
        DebtOrigin(
            "occurrence:r27-old",
            1,
            date(2026, 9, 21),
            60,
            seed.membership.id,
            "Falta anterior",
            FIRST_DAY,
        ),
    )
    recovery = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="recovery",
        school_date=date(2027, 6, 1),
        start=datetime(2027, 6, 1, 9, 0, tzinfo=UTC),
        end=datetime(2027, 6, 1, 10, 0, tzinfo=UTC),
        assignment_id=substitute.id,
    )
    db_session.add_all(
        (
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=recovery.id,
                module_id=module.id,
                offset_minutes=0,
                minutes=60,
            ),
            SchedulerRecoveryReservationV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                version_id=version.id,
                assignment_id=substitute.id,
                lesson_id=recovery.id,
                debt_id=debt_id,
                minutes=60,
            ),
        )
    )
    await db_session.commit()
    await db_session.refresh(seed.state)
    revisions = (seed.state.input_revision, seed.state.planning_revision)
    block = await _block_of(db_session, lesson.id)
    log = await _log(db_session, lesson.id)
    assert await _debt(db_session, seed, substitute.id) == 60
    assert await _given(db_session, seed, substitute.id) == 0

    assert await _settle_at(db_session, seed, lesson.starts_at) == SettleResult()
    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed, substitute.id) == 60
    assert await _debt(db_session, seed, substitute.id) == 0
    assert (await db_session.scalars(select(SchedulerRecoveryReservationV1))).all() == []
    await db_session.refresh(block)
    assert block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED
    block_log = await _block_log(db_session, block.id)
    assert (block_log.status, block_log.counted_automatically) == (
        models.LessonLogStatus.COMPLETED,
        True,
    )
    assert await _ledger(db_session, _substitution_origin(log, teacher)) == [60]
    assert await _debt(db_session, seed) == 60
    assert await _given(db_session, seed) == 0
    await db_session.refresh(seed.state)
    assert (seed.state.input_revision, seed.state.planning_revision) == revisions

    assert await _settle_at(db_session, seed, NOW) == SettleResult()
    assert await _ledger(db_session, _substitution_origin(log, teacher)) == [60]


async def test_a_substitution_cancelled_after_it_counted_takes_the_hours_out_once(db_session):
    seed, _version, (lesson,), teacher, _module, substitute = await _substitution_school(
        db_session, prefix="r27c"
    )
    log = await _log(db_session, lesson.id)
    await _settle_at(db_session, seed, NOW)
    assert await _given(db_session, seed, substitute.id) == 60

    await _cancel(db_session, seed, lesson, now=LATER)

    assert await _given(db_session, seed, substitute.id) == 0
    assert await _ledger(db_session, _substitution_origin(log, teacher)) == [60, -60]
    assert await _settle_at(db_session, seed, LATER) == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed, substitute.id) == 0
    assert await _given(db_session, seed) == 60
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _ledger(db_session, _substitution_origin(log, teacher)) == [60, -60]


async def test_a_counted_substitution_changed_to_furo_takes_the_hours_out_once(db_session):
    seed, _version, (lesson,), teacher, _module, substitute = await _substitution_school(
        db_session, prefix="r27f"
    )
    log = await _log(db_session, lesson.id)
    await _settle_at(db_session, seed, NOW)

    await _decide(db_session, seed, lesson, GAP, now=LATER)

    assert await _given(db_session, seed, substitute.id) == 0
    assert await _debt(db_session, seed) == 60
    assert await _settle_at(db_session, seed, LATER) == SettleResult()
    assert await _ledger(db_session, _substitution_origin(log, teacher)) == [60, -60]
    block = await _block_of(db_session, lesson.id)
    assert block.status == models.OperationalBlockStatus.CANCELLED


async def test_a_substitution_the_direction_completed_stays_locked(db_session):
    from app.core.exceptions import AppError

    seed, _version, (lesson,), _teacher, _module, _substitute = await _substitution_school(
        db_session, prefix="r27l"
    )
    block = await _block_of(db_session, lesson.id)
    await db_session.execute(
        models.OrganizationSettings.__table__.update().values(lesson_logs_enabled=True)
    )
    await record_operational_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        operational_block_id=block.id,
        payload=schemas.LessonLogCreate(
            status=models.LessonLogStatus.COMPLETED, summary="Dada.", notes=None
        ),
        now_utc=NOW,
    )
    await db_session.commit()
    log = await _log(db_session, lesson.id)

    with pytest.raises(AppError) as locked:
        await occurrences_v1.cancel_occurrence(
            db_session,
            seed.organization.id,
            log.id,
            version=log.revision,
            reason="Falta anulada",
            cancelled_by_membership_id=seed.membership.id,
            now_utc=LATER,
        )

    assert locked.value.detail == "SUBSTITUTE_LOG_LOCKED"


async def test_a_substitution_without_room_in_the_subject_counts_with_a_warning(db_session):
    seed, _version, (lesson,), teacher, module, substitute = await _substitution_school(
        db_session, prefix="r27n"
    )
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        substitute.id,
        ExecutionEntry(
            "manual:full",
            1,
            seed.membership.id,
            "Horas",
            (ModuleCredit(module.id, 600),),
            recorded_at=FIRST_DAY,
        ),
        planning_relevant=False,
    )
    await db_session.commit()
    log = await _log(db_session, lesson.id)

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(
        warnings=(CreditWarning(lesson.id, NO_ROOM_SUBSTITUTION_WARNING),)
    )
    assert await _given(db_session, seed, substitute.id) == 600
    block = await _block_of(db_session, lesson.id)
    assert block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED
    assert (await _block_log(db_session, block.id)).counted_automatically is True
    assert await _ledger(db_session, _substitution_origin(log, teacher)) == []
    assert await _settle_at(db_session, seed, NOW) == SettleResult()


async def test_two_substitutions_never_spend_the_same_room_twice(db_session):
    seed, _version, (first, second), _teacher, module, substitute = await _substitution_school(
        db_session, prefix="r27t", lessons=2, module_minutes=120
    )
    # The module lost an hour after both substitutions were planned.
    for model, owner in (
        (models.Module, models.Module.id),
        (CurricularRequirement, CurricularRequirement.module_id),
    ):
        await db_session.execute(
            update(model)
            .where(model.organization_id == seed.organization.id, owner == module.id)
            .values(required_minutes=60)
        )
    await db_session.commit()

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(
        lessons=1, minutes=60, warnings=(CreditWarning(second.id, NO_ROOM_SUBSTITUTION_WARNING),)
    )
    assert await _given(db_session, seed, substitute.id) == 60


async def test_one_failing_substitution_does_not_stop_the_others(db_session, monkeypatch):
    seed, _version, (first, second), teacher, _module, substitute = await _substitution_school(
        db_session, prefix="r27x", lessons=2
    )
    real = planned_credit.record_executions
    first_log = await _log(db_session, first.id)

    async def failing(db, organization_id, year_id, assignment_id, entries, **kwargs):
        if entries[0].origin == _substitution_origin(first_log, teacher):
            raise ValueError("broken ledger")
        return await real(db, organization_id, year_id, assignment_id, entries, **kwargs)

    monkeypatch.setattr(planned_credit, "record_executions", failing)

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(
        lessons=1, minutes=60, warnings=(CreditWarning(first.id, SUBSTITUTION_FAILED_WARNING),)
    )
    assert await _given(db_session, seed, substitute.id) == 60
    assert (await _block_of(db_session, first.id)).execution_status == (
        models.OperationalBlockExecutionStatus.PENDING_LOG
    )


async def test_a_joint_substitution_credits_every_class_once(db_session):
    seed, class_b, lesson_a, teacher, assignments, blocks = await _joint_substitution(
        db_session, prefix="jsub", switches_off=True
    )
    await db_session.commit()

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(lessons=2, minutes=100)
    for class_id in (seed.class_.id, class_b.id):
        assert await _given(db_session, seed, assignments[class_id].id) == 50
    counted = await db_session.scalar(
        select(func.count()).where(models.LessonLog.counted_automatically.is_(True))
    )
    assert counted == 2
    for block in blocks.values():
        await db_session.refresh(block)
        assert block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED
    assert await _settle_at(db_session, seed, NOW) == SettleResult()
    assert await _given(db_session, seed, assignments[seed.class_.id].id) == 50


async def test_a_joint_substitution_without_room_counts_with_one_warning_per_class(db_session):
    seed, class_b, lesson_a, teacher, assignments, blocks = await _joint_substitution(
        db_session, prefix="jsubn", switches_off=True
    )
    for assignment in assignments.values():
        module_id = await db_session.scalar(
            select(CurricularRequirement.module_id).where(
                CurricularRequirement.assignment_id == assignment.id
            )
        )
        await record_execution(
            db_session,
            seed.organization.id,
            seed.year.id,
            assignment.id,
            ExecutionEntry(
                f"manual:full:{assignment.id}",
                1,
                seed.membership.id,
                "Horas",
                (ModuleCredit(module_id, 100),),
                recorded_at=FIRST_DAY,
            ),
            planning_relevant=False,
        )
    await db_session.commit()
    lesson_ids = sorted(
        await db_session.scalars(
            select(SchedulerLessonLogV1.lesson_id).where(
                SchedulerLessonLogV1.id.in_([b.source_v1_lesson_log_id for b in blocks.values()])
            )
        )
    )

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(
        warnings=tuple(
            CreditWarning(lesson_id, NO_ROOM_SUBSTITUTION_WARNING) for lesson_id in lesson_ids
        )
    )
    for block in blocks.values():
        await db_session.refresh(block)
        assert block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED


# Review fixes ---------------------------------------------------------------------


async def _second_subject(db_session, seed, teacher, *, name: str, module_minutes: int):
    """A second subject of the same teacher for the seed class, with one module."""
    subject = models.Subject(
        name=name, organization_id=seed.organization.id, room_type_id=seed.room.room_type_id
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject.id,
        name=f"Modulo {name}",
        required_minutes=module_minutes,
        order=1,
    )
    db_session.add(module)
    await db_session.flush()
    link = models.ClassSubjectLink(
        organization_id=seed.organization.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        grade_level=10,
        teacher_id=teacher.id,
    )
    db_session.add(link)
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link.id,
            module_id=module.id,
        )
    )
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    db_session.add(assignment)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment.id,
            module_id=module.id,
            sequence=1,
            required_minutes=module_minutes,
        )
    )
    await db_session.commit()
    return subject, assignment


async def test_the_same_teacher_replanned_with_another_subject_counts_each_once(db_session):
    seed, _version, (lesson,), teacher, _module, first = await _substitution_school(
        db_session, prefix="rev1"
    )
    log = await _log(db_session, lesson.id)
    second_subject, second = await _second_subject(
        db_session, seed, teacher, name="Francês", module_minutes=600
    )
    assert await _settle_at(db_session, seed, NOW) == SettleResult(lessons=1, minutes=60)

    await _decide(
        db_session,
        seed,
        lesson,
        SUBSTITUTED,
        now=LATER,
        substitute_teacher_id=teacher.id,
        substitute_subject_id=second_subject.id,
    )
    result = await _settle_at(db_session, seed, LATER)

    assert result == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed, first.id) == 0
    assert await _given(db_session, seed, second.id) == 60
    assert await _ledger(db_session, _substitution_origin(log, teacher)) == [60, -60, 60]
    assert await _settle_at(db_session, seed, LATER) == SettleResult()


async def test_a_ledger_clash_in_one_lesson_is_a_warning_and_the_others_count(
    db_session, monkeypatch
):
    seed, _version, (first, second), teacher, _module, substitute = await _substitution_school(
        db_session, prefix="clash", lessons=2
    )
    real = planned_credit.record_executions
    first_log = await _log(db_session, first.id)

    async def clashing(db, organization_id, year_id, assignment_id, entries, **kwargs):
        if entries[0].origin == _substitution_origin(first_log, teacher):
            raise IntegrityError("insert", {}, Exception("uq_curricular_execution_origin_revision"))
        return await real(db, organization_id, year_id, assignment_id, entries, **kwargs)

    monkeypatch.setattr(planned_credit, "record_executions", clashing)

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(
        lessons=1, minutes=60, warnings=(CreditWarning(first.id, SUBSTITUTION_FAILED_WARNING),)
    )
    assert await _given(db_session, seed, substitute.id) == 60


async def test_a_ledger_clash_in_one_assignment_is_a_warning_and_the_other_counts(
    db_session, monkeypatch
):
    seed, version = await _school(db_session, prefix="clashl", module_minutes=600)
    (lesson,) = await _lessons(db_session, seed, version, 1)

    async def clashing(*args, **kwargs):
        raise IntegrityError("insert", {}, Exception("uq_curricular_execution_origin_revision"))

    monkeypatch.setattr(planned_credit, "record_executions", clashing)

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(warnings=(CreditWarning(lesson.id, CREDIT_FAILED_WARNING),))
    assert await _given(db_session, seed) == 0


async def _fill(db_session, seed, assignment_id: int, module_id: int, minutes: int, origin: str):
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        assignment_id,
        ExecutionEntry(
            origin,
            1,
            seed.membership.id,
            "Horas",
            (ModuleCredit(module_id, minutes),),
            recorded_at=FIRST_DAY,
        ),
        planning_relevant=False,
    )
    await db_session.commit()


async def test_w11_a_substitution_with_less_room_than_the_lesson_credits_what_fits(db_session):
    seed, _version, (lesson,), _teacher, module, substitute = await _substitution_school(
        db_session, prefix="w11", module_minutes=90
    )
    await _fill(db_session, seed, substitute.id, module.id, 60, "manual:part")

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(lessons=1, minutes=30, warnings=())
    assert await _given(db_session, seed, substitute.id) == 90


async def test_w11_a_joint_substitution_with_less_room_credits_every_class_what_fits(db_session):
    seed, class_b, _lesson, _teacher, assignments, blocks = await _joint_substitution(
        db_session, prefix="w11j", switches_off=True
    )
    for index, assignment in enumerate(assignments.values()):
        module_id = await db_session.scalar(
            select(CurricularRequirement.module_id).where(
                CurricularRequirement.assignment_id == assignment.id
            )
        )
        await _fill(db_session, seed, assignment.id, module_id, 70, f"manual:part:{index}")

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(lessons=2, minutes=60, warnings=())
    for class_id in (seed.class_.id, class_b.id):
        assert await _given(db_session, seed, assignments[class_id].id) == 100


async def test_a_substitute_subject_without_any_module_says_so(db_session):
    seed, _version, (lesson,), _teacher, _module, substitute = await _substitution_school(
        db_session, prefix="nomod"
    )
    link_id = await db_session.scalar(
        select(models.ClassSubjectLink.id).where(
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == substitute.subject_id,
        )
    )
    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.class_subject_link_id == link_id
        )
    )
    await db_session.commit()

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(
        warnings=(CreditWarning(lesson.id, NO_MODULES_SUBSTITUTION_WARNING),)
    )


async def test_a_counted_joint_substitution_saved_again_by_hand_is_not_credited_twice(db_session):
    seed, class_b, lesson_a, _teacher, assignments, blocks = await _joint_substitution(
        db_session, prefix="twice", switches_off=True
    )
    await _settle_at(db_session, seed, NOW)
    await db_session.execute(
        models.OrganizationSettings.__table__.update().values(lesson_logs_enabled=True)
    )
    block = blocks[seed.class_.id]
    await record_operational_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        operational_block_id=block.id,
        payload=schemas.LessonLogCreate(
            status=models.LessonLogStatus.COMPLETED, summary="Sumário.", notes=None
        ),
        now_utc=NOW,
    )
    await db_session.commit()

    for class_id in (seed.class_.id, class_b.id):
        assert await _given(db_session, seed, assignments[class_id].id) == 50


async def _counted_partially(db_session, prefix: str, module_minutes: int):
    seed, version = await _school(db_session, prefix=prefix, module_minutes=module_minutes)
    first, second = await _lessons(db_session, seed, version, 2)
    result = await _settle_at(db_session, seed, NOW)
    await _report(db_session, seed, second, now=LATER)
    return seed, first, second, result


async def test_a_furo_over_a_lesson_counted_in_part_owes_only_what_the_module_still_has(db_session):
    seed, _first, second, result = await _counted_partially(db_session, "part", 90)
    assert result == SettleResult(lessons=2, minutes=90)
    assert await _given(db_session, seed) == 60

    await _decide(db_session, seed, second, GAP, now=LATER)

    assert await _debt(db_session, seed) == 30
    assert await _settle_at(db_session, seed, LATER) == SettleResult()


async def test_a_dada_over_a_lesson_counted_in_part_credits_what_fits(db_session):
    seed, _first, second, _result = await _counted_partially(db_session, "partd", 90)

    await _decide(db_session, seed, second, GIVEN, now=LATER)

    assert (await _given(db_session, seed), await _debt(db_session, seed)) == (90, 0)
    assert await _settle_at(db_session, seed, LATER) == SettleResult()


async def test_a_decision_over_a_lesson_counted_with_no_hours_never_fails(db_session):
    seed, first, second, result = await _counted_partially(db_session, "zero", 60)
    assert result == SettleResult(
        lessons=1, minutes=60, warnings=(CreditWarning(second.id, planned_credit.NO_ROOM_WARNING),)
    )

    await _decide(db_session, seed, second, GAP, now=LATER)

    assert (await _given(db_session, seed), await _debt(db_session, seed)) == (60, 0)

    await _decide(db_session, seed, second, GIVEN, now=LATER)

    assert (await _given(db_session, seed), await _debt(db_session, seed)) == (60, 0)
    log = await _log(db_session, second.id)
    assert (log.status, log.decision, log.counted_automatically) == ("COMPLETED", "GIVEN", False)


async def test_the_week_lets_the_direction_report_a_lesson_the_timetable_counted(db_session):
    seed, version = await _school(db_session, prefix="week")
    counted, decided = await _lessons(db_session, seed, version, 2)
    await _settle_at(db_session, seed, NOW)
    await _report(db_session, seed, decided, now=LATER)
    await _decide(db_session, seed, decided, GIVEN, now=LATER)

    slots = await week_schedule(
        db_session,
        seed.organization.id,
        week_start=FIRST_DAY.date() - timedelta(days=FIRST_DAY.weekday()),
        class_id=seed.class_.id,
        teacher_id=None,
        now_utc=LATER,
    )

    assert {slot["scheduler_lesson_id"]: slot["can_create_occurrence"] for slot in slots} == {
        counted.id: True,
        decided.id: False,
    }


async def _republish(db_session, seed, old_version, lessons):
    """The way an approved proposal does it: copy the lessons, then move the logs across."""
    old_version.status = "SUPERSEDED"
    await db_session.flush()
    new_version = await add_version(db_session, seed, status="ACTIVE", digest="b" * 64)
    copies = []
    for lesson in lessons:
        copy = await add_lesson(
            db_session,
            seed,
            new_version,
            stable_key=lesson.stable_key,
            school_date=lesson.school_date,
            start=lesson.starts_at,
            end=lesson.ends_at,
            credit_minutes=lesson.credit_minutes,
            assignment_id=lesson.assignment_id,
        )
        copies.append(copy)
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=copy.id,
                module_id=seed.module.id,
                offset_minutes=0,
                minutes=lesson.credit_minutes,
            )
        )
    await _repoint_lesson_logs(
        db_session,
        seed.organization.id,
        seed.year.id,
        previous_version_id=old_version.id,
        new_version_id=new_version.id,
    )
    await db_session.commit()
    return copies


async def test_a_new_version_published_after_a_late_absence_counts_the_lesson_once(db_session):
    seed, version = await _school(db_session, prefix="ver")
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await _settle_at(db_session, seed, NOW)
    await _report(db_session, seed, lesson, now=LATER)
    log_id = (await _log(db_session, lesson.id)).id
    (copy,) = await _republish(db_session, seed, version, [lesson])
    assert (await _log(db_session, copy.id)).id == log_id
    await _cancel(db_session, seed, copy, now=LATER)

    assert await _settle_at(db_session, seed, LATER) == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed) == 60
    assert await _settle_at(db_session, seed, LATER) == SettleResult()


async def test_a_new_version_published_after_a_substitution_counts_it_once(db_session):
    seed, version, (lesson,), teacher, _module, substitute = await _substitution_school(
        db_session, prefix="verb"
    )
    await _republish(db_session, seed, version, [lesson])

    assert await _settle_at(db_session, seed, NOW) == SettleResult(lessons=1, minutes=60)
    assert await _given(db_session, seed, substitute.id) == 60
    assert await _settle_at(db_session, seed, NOW) == SettleResult()


async def test_w07_a_substitution_planned_for_a_module_that_moved_still_credits_that_module(
    db_session, monkeypatch
):
    from app.scheduler.infrastructure import jobs as scheduler_jobs

    seed, _version, (_lesson,), _owner, module, substitute = await _substitution_school(
        db_session, prefix="w07"
    )
    other_module = models.Module(
        organization_id=seed.organization.id,
        subject_id=substitute.subject_id,
        name="Modulo seguinte",
        required_minutes=600,
        order=2,
    )
    db_session.add(other_module)
    await db_session.flush()
    link_id = await db_session.scalar(
        select(models.ClassSubjectLink.id).where(
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == substitute.subject_id,
        )
    )
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link_id,
            module_id=other_module.id,
        )
    )
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=substitute.id,
            module_id=other_module.id,
            sequence=2,
            required_minutes=600,
        )
    )
    new_owner = await _teacher(
        db_session, seed, name="Prof. Inglês Novo", subject_ids=[substitute.subject_id]
    )
    await db_session.flush()
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: FIRST_DAY - timedelta(hours=1))
    await class_service.update_class_subject(
        db_session,
        seed.class_.id,
        substitute.subject_id,
        schemas.ClassSubjectUpdate(
            modules=[schemas.ClassModuleValuesUpdate(module_id=module.id, teacher_id=new_owner.id)]
        ),
        seed.organization.id,
        seed.membership.id,
    )
    await db_session.commit()

    result = await _settle_at(db_session, seed, NOW)

    assert result == SettleResult(lessons=1, minutes=60, warnings=())
    given = await load_executed_minutes(db_session, seed.organization.id, [substitute.id])
    assert given[substitute.id][module.id] == 60
    assert sum(given[substitute.id].values()) == 60
