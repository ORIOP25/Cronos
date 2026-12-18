"""Counting the past lessons of a school without lesson logs (phase 1, S17).

Scenario IDs (F1-R07, R08, R10, R11, R22, R47) come from the phase 1 WBS. The
settlement is a function nobody calls yet, so the tests call it directly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from joint_lesson_support import add_joint_lesson, seed_joint_pair
from sqlalchemy import event, func, select, text
from test_module_teacher_change import _change, _decide, _teacher, _two_module_school
from test_module_teachers import _assignment_id

from app import models, schemas
from app.db.tenant import set_async_tenant_context
from app.scheduler.infrastructure import planned_credit as planned_credit_module
from app.scheduler.infrastructure.models import (
    CurricularExecution,
    CurricularExecutionCredit,
    SchedulerJobV1,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import record_lesson_log, week_schedule
from app.scheduler.infrastructure.planned_credit import (
    CREDIT_FAILED_WARNING,
    NO_ROOM_WARNING,
    CreditWarning,
    SettleResult,
    settle_past_lessons,
)
from app.scheduler.infrastructure.progress import load_executed_minutes, load_open_debt
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_v1_assignment,
)

pytestmark = pytest.mark.postgresql

FIRST_DAY = datetime(2026, 9, 22, 10, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


async def _school(db_session, *, prefix: str, logs_enabled: bool = False, module_minutes=1500):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"{prefix}_admin",
        clerk_org_id=f"{prefix}_org",
        module_minutes=module_minutes,
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=logs_enabled,
            lesson_approval_enabled=logs_enabled,
        )
    )
    await db_session.commit()
    return seed, version


async def _past_lesson(
    db_session, seed, version, *, index: int, minutes: int = 60, assignment_id=None, stable_key=None
) -> SchedulerLessonV1:
    start = FIRST_DAY + timedelta(days=index)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=stable_key or f"k{index}",
        school_date=start.date(),
        start=start,
        end=start + timedelta(minutes=minutes),
        credit_minutes=minutes,
        assignment_id=assignment_id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=minutes,
        )
    )
    await db_session.commit()
    return lesson


async def _lessons(db_session, seed, version, count: int, *, minutes: int = 60):
    return [
        await _past_lesson(db_session, seed, version, index=index, minutes=minutes)
        for index in range(count)
    ]


async def _settle(db_session, seed) -> SettleResult:
    result = await settle_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    await db_session.commit()
    return result


async def _given(db_session, seed, assignment_id=None) -> int:
    assignment_id = assignment_id or seed.assignment.id
    executed = await load_executed_minutes(db_session, seed.organization.id, [assignment_id])
    return sum(executed.get(assignment_id, {}).values())


async def _log(db_session, lesson_id: int) -> SchedulerLessonLogV1 | None:
    return await db_session.scalar(
        select(SchedulerLessonLogV1)
        .where(SchedulerLessonLogV1.lesson_id == lesson_id)
        .execution_options(populate_existing=True)
    )


async def _execution_count(db_session) -> int:
    return await db_session.scalar(select(func.count()).select_from(CurricularExecution))


async def _add_log(db_session, seed, lesson, *, status: str, revision: int = 1) -> None:
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            status=status,
            summary="Falta.",
            revision=revision,
            logged_by_membership_id=seed.membership.id,
            logged_at=lesson.ends_at,
            created_at=lesson.ends_at,
            updated_at=lesson.ends_at,
        )
    )
    await db_session.commit()


async def test_r07_twenty_past_lessons_with_one_undecided_absence_give_nineteen_hours(db_session):
    seed, version = await _school(db_session, prefix="r07")
    lessons = await _lessons(db_session, seed, version, 20)
    await _add_log(db_session, seed, lessons[7], status="OCCURRENCE")

    result = await _settle(db_session, seed)

    assert result == SettleResult(lessons=19, minutes=1140, warnings=())
    assert await _given(db_session, seed) == 1140
    open_debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(open_debt.values()) == 0
    absence = await _log(db_session, lessons[7].id)
    assert (absence.status, absence.counted_automatically) == ("OCCURRENCE", False)
    counted = await db_session.scalar(
        select(func.count()).where(
            SchedulerLessonLogV1.status == "COMPLETED",
            SchedulerLessonLogV1.counted_automatically.is_(True),
        )
    )
    assert counted == 19


async def test_counted_lesson_has_the_same_origin_slices_and_author_as_a_teacher_log(db_session):
    seed, version = await _school(db_session, prefix="shape")
    (lesson,) = await _lessons(db_session, seed, version, 1)

    await _settle(db_session, seed)

    execution = await db_session.scalar(select(CurricularExecution))
    assert execution.origin == f"lesson-log:{lesson.id}"
    teacher_membership = await db_session.scalar(
        select(models.Teacher.organization_membership_id).where(
            models.Teacher.id == seed.assignment.teacher_id
        )
    )
    assert execution.author_membership_id == teacher_membership
    assert execution.planning_relevant is False
    log = await _log(db_session, lesson.id)
    assert (log.status, log.logged_by_membership_id) == ("COMPLETED", teacher_membership)


async def test_r08_a_second_run_counts_nothing_new(db_session):
    seed, version = await _school(db_session, prefix="r08")
    await _lessons(db_session, seed, version, 5)
    await _settle(db_session, seed)
    executions = await _execution_count(db_session)

    result = await _settle(db_session, seed)

    assert result == SettleResult()
    assert await _execution_count(db_session) == executions
    assert await _given(db_session, seed) == 300


async def test_r10_a_school_with_lesson_logs_counts_no_past_lesson(db_session):
    seed, version = await _school(db_session, prefix="r10", logs_enabled=True)
    (lesson,) = await _lessons(db_session, seed, version, 1)

    result = await _settle(db_session, seed)

    assert result == SettleResult()
    assert await _execution_count(db_session) == 0
    assert await _log(db_session, lesson.id) is None


async def test_a_school_without_settings_row_keeps_lesson_logs_on(db_session):
    seed = await seed_v1_assignment(db_session, clerk_user_id="nosets_admin", clerk_org_id="ns_org")
    version = await add_version(db_session, seed, status="ACTIVE")
    await db_session.commit()
    await _lessons(db_session, seed, version, 1)

    assert await _settle(db_session, seed) == SettleResult()


async def test_a_lesson_that_has_not_ended_is_not_counted(db_session):
    seed, version = await _school(db_session, prefix="future")
    lesson = await _past_lesson(db_session, seed, version, index=0)

    result = await settle_past_lessons(
        db_session, seed.organization.id, seed.year, lesson.ends_at - timedelta(seconds=1)
    )

    assert result == SettleResult()


async def test_r11_a_joint_lesson_counts_only_for_the_class_that_was_not_absent(db_session):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="r11_admin", clerk_org_id="r11_org", module_minutes=600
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
    await _add_log(db_session, seed, lesson_b, status="OCCURRENCE")

    result = await _settle(db_session, seed)

    assert result == SettleResult(lessons=1, minutes=60, warnings=())
    assert await _given(db_session, seed, seed.assignment.id) == 60
    assert await _given(db_session, seed, assignment_b.id) == 0
    assert lesson_a.teacher_id == lesson_b.teacher_id
    teacher_executions = await db_session.scalar(
        select(func.count()).select_from(CurricularExecution)
    )
    assert teacher_executions == 1


async def test_r22_a_lesson_after_the_module_is_full_counts_without_hours_and_warns(db_session):
    seed, version = await _school(db_session, prefix="r22", module_minutes=1320)
    lessons = await _lessons(db_session, seed, version, 23)

    result = await _settle(db_session, seed)

    assert result == SettleResult(
        lessons=22, minutes=1320, warnings=(CreditWarning(lessons[22].id, NO_ROOM_WARNING),)
    )
    assert await _given(db_session, seed) == 1320
    extra = await _log(db_session, lessons[22].id)
    assert (extra.status, extra.counted_automatically) == ("COMPLETED", True)
    assert await _execution_count(db_session) == 22


async def test_r22_a_lesson_that_only_partly_fits_credits_what_is_left(db_session):
    seed, version = await _school(db_session, prefix="r22p", module_minutes=90)
    await _lessons(db_session, seed, version, 2)

    result = await _settle(db_session, seed)

    assert result == SettleResult(lessons=2, minutes=90, warnings=())
    assert await _given(db_session, seed) == 90


async def test_r47_only_the_school_without_lesson_logs_gains_hours(db_session, runtime_db_session):
    off, off_version = await _school(db_session, prefix="r47a")
    on, on_version = await _school(db_session, prefix="r47b", logs_enabled=True)
    await _lessons(db_session, off, off_version, 2)
    await _lessons(db_session, on, on_version, 2)

    await set_async_tenant_context(runtime_db_session, off.organization.id)
    off_year = await runtime_db_session.get(models.SchedulerSchoolYear, off.year.id)
    result = await settle_past_lessons(runtime_db_session, off.organization.id, off_year, NOW)
    await runtime_db_session.commit()
    await set_async_tenant_context(runtime_db_session, on.organization.id)
    on_year = await runtime_db_session.get(models.SchedulerSchoolYear, on.year.id)
    other = await settle_past_lessons(runtime_db_session, on.organization.id, on_year, NOW)
    await runtime_db_session.commit()

    assert result == SettleResult(lessons=2, minutes=120, warnings=())
    assert other == SettleResult()
    assert await _given(db_session, off) == 120
    assert await _given(db_session, on) == 0


async def test_the_planning_and_input_revisions_do_not_move(db_session):
    seed, version = await _school(db_session, prefix="rev")
    await _lessons(db_session, seed, version, 3)
    await db_session.refresh(seed.state)
    before = (seed.state.input_revision, seed.state.planning_revision)

    await _settle(db_session, seed)

    await db_session.refresh(seed.state)
    assert (seed.state.input_revision, seed.state.planning_revision) == before


async def test_nothing_counts_while_a_generation_is_queued(db_session):
    seed, version = await _school(db_session, prefix="job")
    await _lessons(db_session, seed, version, 2)
    db_session.add(
        SchedulerJobV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            strategy="COMPLETE_GENERATION",
            status="QUEUED",
            origin="test:job",
            revision=1,
            queued_at=NOW,
        )
    )
    await db_session.commit()

    result = await _settle(db_session, seed)

    assert result == SettleResult()
    assert await _execution_count(db_session) == 0


async def test_a_rejected_log_counts_and_loses_its_rejection(db_session):
    seed, version = await _school(db_session, prefix="rej")
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await _add_log(db_session, seed, lesson, status="REJECTED", revision=2)
    log = await _log(db_session, lesson.id)
    log.rejection_reason = "Sumário em falta."
    log.reviewed_at = NOW
    log.reviewed_by_membership_id = seed.membership.id
    await db_session.commit()

    result = await _settle(db_session, seed)

    assert result == SettleResult(lessons=1, minutes=60, warnings=())
    log = await _log(db_session, lesson.id)
    assert (log.status, log.revision, log.rejection_reason, log.reviewed_at) == (
        "COMPLETED",
        3,
        None,
        None,
    )
    assert log.counted_automatically is True


async def test_a_lesson_already_credited_in_an_earlier_version_is_not_counted_again(db_session):
    seed, old_version = await _school(db_session, prefix="lin", logs_enabled=True)
    (old,) = await _lessons(db_session, seed, old_version, 1)
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=old.id,
        status="COMPLETED",
        summary="Dada.",
        notes=None,
        now_utc=old.ends_at,
    )
    await db_session.execute(
        text("UPDATE scheduler_version_v1 SET status = 'SUPERSEDED' WHERE id = :id"),
        {"id": old_version.id},
    )
    new_version = await add_version(db_session, seed, status="ACTIVE", digest="b" * 64)
    copy = await add_lesson(
        db_session,
        seed,
        new_version,
        stable_key=old.stable_key,
        school_date=old.school_date,
        start=old.starts_at,
        end=old.ends_at,
        credit_minutes=60,
    )
    copy.source_lesson_id = old.id
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=copy.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    await db_session.execute(
        text(
            "UPDATE organization_settings SET lesson_logs_enabled = false, lesson_approval_enabled = false"
        )
    )
    await db_session.commit()

    result = await _settle(db_session, seed)

    assert result == SettleResult()
    assert await _given(db_session, seed) == 60


async def test_the_number_of_selects_does_not_grow_with_the_lessons_of_an_assignment(db_session):
    small, small_version = await _school(db_session, prefix="sel_s")
    large, large_version = await _school(db_session, prefix="sel_l")
    await _lessons(db_session, small, small_version, 3)
    await _lessons(db_session, large, large_version, 12)
    selects: list[str] = []

    def count(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        await _settle(db_session, small)
        small_selects = len(selects)
        selects.clear()
        await _settle(db_session, large)
        large_selects = len(selects)
    finally:
        event.remove(engine, "before_cursor_execute", count)

    assert large_selects == small_selects


async def test_the_new_flag_is_not_null_and_false_by_default(db_session):
    rows = (
        await db_session.execute(
            text(
                "SELECT table_name, is_nullable, column_default FROM information_schema.columns "
                "WHERE column_name = 'counted_automatically' ORDER BY table_name"
            )
        )
    ).all()

    assert [tuple(row) for row in rows] == [
        ("lesson_log", "NO", "false"),
        ("scheduler_lesson_log_v1", "NO", "false"),
    ]


async def test_the_week_map_flags_the_lessons_the_timetable_counted(db_session):
    seed, version = await _school(db_session, prefix="week")
    counted, waiting = await _lessons(db_session, seed, version, 2)
    await _add_log(db_session, seed, waiting, status="OCCURRENCE")
    await _settle(db_session, seed)

    slots = await week_schedule(
        db_session,
        seed.organization.id,
        week_start=FIRST_DAY.date() - timedelta(days=FIRST_DAY.weekday()),
        class_id=seed.class_.id,
        teacher_id=None,
        now_utc=NOW,
    )

    flags = {slot["scheduler_lesson_id"]: slot["counted_automatically"] for slot in slots}
    assert flags == {counted.id: True, waiting.id: False}


async def test_the_settings_request_accepts_the_confirmation_flag_without_effect(
    db_session, async_client
):
    seed, version = await _school(db_session, prefix="conf", logs_enabled=True)
    await _lessons(db_session, seed, version, 1)

    response = await async_client.post(
        "/api/v1/school/settings/",
        json={"lesson_logs_enabled": False, "confirm_lesson_credit": True},
        headers={"Authorization": "Bearer test_conf_admin"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["lesson_logs_enabled"] is False
    assert await _execution_count(db_session) == 0


def test_the_confirmation_detail_names_lessons_and_minutes():
    detail = schemas.LessonCreditConfirmation(lessons=3, minutes=180)

    assert detail.model_dump() == {"lessons": 3, "minutes": 180}


async def test_a_counted_credit_keeps_the_slice_module_minutes_and_a_growing_offset(db_session):
    seed, version = await _school(db_session, prefix="offs")
    await _lessons(db_session, seed, version, 2)

    await _settle(db_session, seed)

    rows = (
        await db_session.execute(
            select(
                CurricularExecutionCredit.module_id,
                CurricularExecutionCredit.delta_minutes,
                CurricularExecutionCredit.offset_minutes,
            ).order_by(CurricularExecutionCredit.id)
        )
    ).all()
    assert [tuple(row) for row in rows] == [(seed.module.id, 60, 0), (seed.module.id, 60, 60)]


async def test_counted_lessons_settle_the_oldest_open_debt_first(db_session):
    seed, version = await _school(db_session, prefix="debt")
    first, second = (
        await _past_lesson(db_session, seed, version, index=0, minutes=60),
        await _past_lesson(db_session, seed, version, index=1, minutes=30),
    )
    for lesson in (first, second):
        await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=lesson.id,
            status="OCCURRENCE",
            summary="Falta.",
            notes=None,
            now_utc=lesson.ends_at,
            planning_relevant=True,
        )
        await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GAP)
    await db_session.commit()
    await _past_lesson(db_session, seed, version, index=2, minutes=50)
    await _past_lesson(db_session, seed, version, index=3, minutes=20)

    before, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    older, newer = sorted(before)
    assert (before[older], before[newer]) == (60, 30)

    result = await _settle(db_session, seed)

    assert result == SettleResult(lessons=2, minutes=70, warnings=())
    after, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert after == {newer: 20}


async def _two_owners_of_one_module(db_session, past_lessons: tuple[int, int]):
    """Module 2 (120 min) moved from the first teacher to a second: both have past lessons."""
    seed, second = await _two_module_school(db_session, first=120, second=120)
    other = await _teacher(db_session, seed)
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    version = await add_version(db_session, seed, status="ACTIVE")
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    old_owner = seed.assignment.id
    new_owner = await _assignment_id(db_session, seed, other.id)
    hour = 8
    for assignment_id, count in zip((old_owner, new_owner), past_lessons, strict=True):
        for _ in range(count):
            start, end = lesson_interval(seed.year.start_date, hour, 60)
            lesson = await add_lesson(
                db_session,
                seed,
                version,
                stable_key=f"h{hour}",
                school_date=seed.year.start_date,
                start=start,
                end=end,
                assignment_id=assignment_id,
            )
            db_session.add(
                SchedulerLessonSliceV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    lesson_id=lesson.id,
                    module_id=second.id,
                    offset_minutes=0,
                    minutes=60,
                )
            )
            hour += 1
    await db_session.commit()
    return seed, second, (old_owner, new_owner)


@pytest.mark.parametrize("past_lessons", [(1, 2), (2, 1)])
async def test_two_teachers_of_one_module_never_spend_the_same_hours_twice(
    db_session, past_lessons
):
    seed, second, assignments = await _two_owners_of_one_module(db_session, past_lessons)

    result = await _settle(db_session, seed)

    given = await load_executed_minutes(db_session, seed.organization.id, list(assignments))
    assert sum(by_module.get(second.id, 0) for by_module in given.values()) == 120
    assert (result.lessons, result.minutes, len(result.warnings)) == (2, 120, 1)


async def test_a_credit_that_fails_leaves_the_other_classes_counted(db_session, monkeypatch):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="fail_admin", clerk_org_id="fail_org", module_minutes=600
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
        db_session, seed, assignment_b, version, stable_key="f1", start=FIRST_DAY, minutes=60
    )
    await db_session.commit()
    real = planned_credit_module.record_executions

    async def fails_for_b(db, organization_id, year_id, assignment_id, entries, **kwargs):
        written = await real(db, organization_id, year_id, assignment_id, entries, **kwargs)
        if assignment_id == assignment_b.id:
            raise ValueError("No free curricular interval can hold the new credit.")
        return written

    monkeypatch.setattr(planned_credit_module, "record_executions", fails_for_b)

    result = await _settle(db_session, seed)

    assert result == SettleResult(
        lessons=1, minutes=60, warnings=(CreditWarning(lesson_b.id, CREDIT_FAILED_WARNING),)
    )
    assert await _given(db_session, seed, seed.assignment.id) == 60
    assert await _given(db_session, seed, assignment_b.id) == 0
    assert await _execution_count(db_session) == 1
    assert await _log(db_session, lesson_b.id) is None
    assert (await _log(db_session, lesson_a.id)).status == "COMPLETED"


async def test_a_rejected_log_keeps_the_text_the_teacher_wrote(db_session):
    seed, version = await _school(db_session, prefix="text")
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await _add_log(db_session, seed, lesson, status="REJECTED", revision=2)
    log = await _log(db_session, lesson.id)
    log.summary = "Resolvemos exercícios de funções."
    await db_session.commit()

    await _settle(db_session, seed)

    assert (await _log(db_session, lesson.id)).summary == "Resolvemos exercícios de funções."


async def test_the_candidates_are_read_fresh_from_the_database(db_session):
    seed, version = await _school(db_session, prefix="fresh")
    (lesson,) = await _lessons(db_session, seed, version, 1)
    await _add_log(db_session, seed, lesson, status="OCCURRENCE")
    stale = await _log(db_session, lesson.id)
    assert stale.status == "OCCURRENCE"
    await db_session.execute(
        text("UPDATE scheduler_lesson_log_v1 SET status = 'REJECTED' WHERE lesson_id = :id"),
        {"id": lesson.id},
    )

    result = await _settle(db_session, seed)

    assert result == SettleResult(lessons=1, minutes=60, warnings=())


async def test_copies_of_other_lessons_of_a_weekly_slot_are_not_the_same_lesson(db_session):
    """V1 w1, w2, w3; V2 w2, w3, w4 (w4 sourced from V1.w1); V3 all four (w4 from V2.w4)."""
    seed, v1 = await _school(db_session, prefix="weekly", logs_enabled=True)
    week = [7 * number for number in range(4)]
    v1_lessons = [
        await _past_lesson(db_session, seed, v1, index=day, stable_key=f"slot-{day}")
        for day in week[:3]
    ]
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=v1_lessons[0].id,
        status="COMPLETED",
        summary="Dada.",
        notes=None,
        now_utc=v1_lessons[0].ends_at,
    )
    v2 = await add_version(db_session, seed, status="SUPERSEDED", digest="b" * 64)
    v2_lessons = [
        await _past_lesson(db_session, seed, v2, index=day, stable_key=f"slot-{day}")
        for day in week[1:]
    ]
    v2_lessons[-1].source_lesson_id = v1_lessons[0].id
    v3 = await add_version(db_session, seed, status="SUPERSEDED", digest="c" * 64)
    v3_lessons = [
        await _past_lesson(db_session, seed, v3, index=day, stable_key=f"slot-{day}")
        for day in week
    ]
    v3_lessons[-1].source_lesson_id = v2_lessons[-1].id
    await db_session.execute(
        text("UPDATE scheduler_version_v1 SET status = 'SUPERSEDED' WHERE id = :id"),
        {"id": v1.id},
    )
    await db_session.execute(
        text(
            "UPDATE scheduler_version_v1 SET status = 'ACTIVE', approved_at = created_at WHERE id = :id"
        ),
        {"id": v3.id},
    )
    await db_session.execute(
        text(
            "UPDATE organization_settings SET lesson_logs_enabled = false, "
            "lesson_approval_enabled = false"
        )
    )
    await db_session.commit()

    result = await _settle(db_session, seed)

    assert result == SettleResult(lessons=3, minutes=180, warnings=())
    assert await _given(db_session, seed) == 240
    first = await _log(db_session, v3_lessons[0].id)
    assert (first.status, first.counted_automatically) == ("COMPLETED", True)
    assert await _execution_count(db_session) == 4
