"""Dashboard schedule health and insights over published lessons."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event

from app import models
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
)
from app.services.dashboard_service import (
    _get_v1_schedule_health,
    get_dashboard_insights,
    get_dashboard_summary,
)
from tests._support.db_fixtures import create_teacher_profile
from tests._support.occurrences_v1 import _decide, _lessons, _occurrence, _school
from tests._support.scheduler_v1 import (
    MOMENT,
    add_class_sharing_subject,
    add_lesson,
    add_version,
    seed_joint_school,
    seed_published_baseline,
)

pytestmark = pytest.mark.postgresql


async def test_dashboard_identifies_conflicting_published_lessons(db_session):
    seed = await _school(db_session, suffix="_conflicts")
    version = await add_version(db_session, seed)
    seed.organization.first_real_schedule_approved_at = MOMENT
    lessons_rows = [
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"conflict-{index}",
            school_date=MOMENT.date(),
            start=MOMENT,
            end=MOMENT + timedelta(minutes=50),
        )
        for index in range(2)
    ]
    await db_session.commit()
    dashboard = await get_dashboard_summary(db_session, seed.organization.id)
    health = dashboard.schedule_health
    assert health.duplicate_teacher_slots == 1
    assert health.duplicate_class_slots == 1
    assert {row.lesson_id for row in health.conflicting_lessons} == {row.id for row in lessons_rows}
    for row in health.conflicting_lessons:
        assert row.class_name == seed.class_.name
        assert row.teacher_id == seed.assignment.teacher_id
        assert row.subject_name == seed.subject.name
        assert row.school_date == MOMENT.date()

    lessons_rows[1].starts_at = lessons_rows[0].ends_at
    lessons_rows[1].ends_at = lessons_rows[1].starts_at + timedelta(minutes=50)
    await db_session.commit()
    health = (await get_dashboard_summary(db_session, seed.organization.id)).schedule_health
    assert health.duplicate_teacher_slots == health.duplicate_class_slots == 0
    assert health.conflicting_lessons == []


async def test_dashboard_does_not_flag_joint_lessons_as_conflicts(db_session):
    joint = await seed_joint_school(db_session)
    seed = joint.base
    version = await add_version(db_session, seed)
    seed.organization.first_real_schedule_approved_at = MOMENT
    key = f"J:{joint.group_id}:{seed.module.id}"
    for index, assignment_id in enumerate(joint.assignment_ids):
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"joint-{index}",
            school_date=MOMENT.date(),
            start=MOMENT,
            end=MOMENT + timedelta(minutes=50),
            assignment_id=assignment_id,
            teaching_unit_key=key,
        )
    await db_session.commit()
    health = (await get_dashboard_summary(db_session, seed.organization.id)).schedule_health
    assert health.duplicate_teacher_slots == health.duplicate_class_slots == 0
    assert health.conflicting_lessons == []

    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="solo",
        school_date=MOMENT.date(),
        start=MOMENT,
        end=MOMENT + timedelta(minutes=50),
        assignment_id=joint.assignment_ids[0],
    )
    await db_session.commit()
    health = (await get_dashboard_summary(db_session, seed.organization.id)).schedule_health
    assert health.duplicate_teacher_slots == 1
    assert len(health.conflicting_lessons) == 3


async def test_dashboard_insights_follow_a_real_gap_decision(db_session):
    seed = await _school(db_session, suffix="_insights")
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    lesson = (await _lessons(db_session, seed))[0]
    await _occurrence(db_session, seed, lesson)
    item = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"][0]
    await _decide(db_session, seed, item, models.LessonOccurrenceStatus.GAP, now=lesson.ends_at)
    now = lesson.ends_at + timedelta(days=1)

    insights = await get_dashboard_insights(db_session, seed.organization.id, now=now)

    lesson_week = lesson.school_date - timedelta(days=lesson.school_date.weekday())
    week = next(week for week in insights.weeks if week.week_start == lesson_week)
    assert week.absence_minutes == lesson.physical_minutes
    assert week.substituted_minutes == 0
    assert week.lessons_given == 0
    debt_week = next(week for week in insights.debt_weeks if week.week_start == lesson_week)
    assert debt_week.minutes_by_class == {seed.class_.id: lesson.credit_minutes}
    assert [(row.teacher_id, row.value) for row in insights.teacher_absence_minutes] == [
        (seed.assignment.teacher_id, lesson.physical_minutes)
    ]
    assert insights.planned_minutes_to_date[seed.class_.id] >= lesson.credit_minutes
    assert insights.as_of_date == now.astimezone(ZoneInfo(seed.year.timezone)).date()


@contextmanager
def _statement_counter(db):
    statements: list[str] = []
    engine = db.get_bind()

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_schedule_health_counts_joint_lessons_once_and_real_conflicts(db_session):
    joint = await seed_joint_school(db_session)
    seed = joint.base
    version = await add_version(db_session, seed)
    seed.organization.first_real_schedule_approved_at = MOMENT
    today = date.today()
    week_day = today - timedelta(days=today.weekday())

    def at(hour: int) -> tuple[datetime, datetime]:
        start = datetime.combine(week_day, time(hour, 0), tzinfo=UTC)
        return start, start + timedelta(minutes=50)

    key = f"J:{joint.group_id}:{seed.module.id}"
    for index, assignment_id in enumerate(joint.assignment_ids):
        start, end = at(8)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"joint-{index}",
            school_date=week_day,
            start=start,
            end=end,
            assignment_id=assignment_id,
            teaching_unit_key=key,
        )
    for index, assignment_id in enumerate(joint.assignment_ids):
        start, end = at(9)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"teacher-conflict-{index}",
            school_date=week_day,
            start=start,
            end=end,
            assignment_id=assignment_id,
        )
    second_teacher = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name="Prof. B",
    )
    class_assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=seed.subject.id,
        teacher_id=second_teacher.id,
    )
    db_session.add(class_assignment)
    await db_session.flush()
    for index, assignment_id in enumerate((seed.assignment.id, class_assignment.id)):
        start, end = at(10)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"class-conflict-{index}",
            school_date=week_day,
            start=start,
            end=end,
            assignment_id=assignment_id,
        )
    start, end = at(11)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="ordinary",
        school_date=week_day,
        start=start,
        end=end,
        assignment_id=seed.assignment.id,
    )
    archived_class, archived_assignment, _ = await add_class_sharing_subject(
        db_session,
        seed,
        name="C",
        module_minutes=seed.module.required_minutes,
    )
    archived_class.is_archived = True
    start, end = at(12)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="archived",
        school_date=week_day,
        start=start,
        end=end,
        assignment_id=archived_assignment.id,
    )
    _, idle_assignment, _ = await add_class_sharing_subject(
        db_session,
        seed,
        name="D",
        module_minutes=seed.module.required_minutes,
    )
    previous_day = week_day - timedelta(days=7)
    previous_start = datetime.combine(previous_day, time(9, 0), tzinfo=UTC)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="previous-week",
        school_date=previous_day,
        start=previous_start,
        end=previous_start + timedelta(minutes=50),
        assignment_id=idle_assignment.id,
    )
    await db_session.commit()

    actual = await db_session.run_sync(
        lambda sync_db: _get_v1_schedule_health(sync_db, seed.organization.id, today)
    )

    # Nine lessons: this week class A has 5, B 2 and the archived C 1; D had one last week.
    assert actual.model_dump(exclude={"conflicting_lessons", "generation_id"}) == {
        "blocks_count": 9,
        "classes_total": 4,
        "classes_archived": 1,
        "classes_empty_week": 1,
        "week_slots_avg": 2.0,
        "duplicate_teacher_slots": 1,
        "duplicate_class_slots": 1,
        "weekly_fairness_spread": 1.6,
        "teacher_week_slots_avg": 4.0,
        "annual_class_average": 2.2,
        "annual_teacher_average": 4.5,
        "teachers_total": 2,
        "period_start": previous_day,
        "period_end": week_day,
    }
    assert [(row.starts_at.hour, row.class_name) for row in actual.conflicting_lessons] == [
        (9, "A"),
        (9, "B"),
        (10, "A"),
        (10, "A"),
    ]


async def test_schedule_health_statement_count_does_not_grow_with_lessons(db_session):
    seed = await seed_joint_school(db_session)
    base = seed.base
    version = await add_version(db_session, base)
    day = date(2026, 9, 1)
    start = datetime.combine(day, time(8, 0), tzinfo=UTC)
    for index in range(2):
        await add_lesson(
            db_session,
            base,
            version,
            stable_key=f"few-{index}",
            school_date=day,
            start=start,
            end=start + timedelta(minutes=50),
            assignment_id=base.assignment.id,
        )
    await db_session.commit()
    today = date.today()
    with _statement_counter(db_session) as few:
        await db_session.run_sync(
            lambda sync_db: _get_v1_schedule_health(sync_db, base.organization.id, today)
        )
    for index in range(10):
        slot_day = day + timedelta(days=index + 1)
        pair_start = datetime.combine(slot_day, time(9, 0), tzinfo=UTC)
        for part in range(2):
            await add_lesson(
                db_session,
                base,
                version,
                stable_key=f"many-{index}-{part}",
                school_date=slot_day,
                start=pair_start,
                end=pair_start + timedelta(minutes=50),
                assignment_id=base.assignment.id,
            )
    await db_session.commit()
    with _statement_counter(db_session) as many:
        await db_session.run_sync(
            lambda sync_db: _get_v1_schedule_health(sync_db, base.organization.id, today)
        )

    assert len(few) > 0
    assert len(many) == len(few)
    assert len(few) <= 6


async def test_insights_include_only_future_lessons_that_are_absences(db_session):
    seed = await _school(db_session, suffix="_future")
    await db_session.commit()
    version = await seed_published_baseline(db_session, seed)
    now = MOMENT
    baseline = await get_dashboard_insights(db_session, seed.organization.id, now=now)

    future_date = date(2026, 10, 5)
    future_start = datetime.combine(future_date, time(9, 0), tzinfo=UTC)
    future = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="future-no-log",
        school_date=future_date,
        start=future_start,
        end=future_start + timedelta(minutes=50),
    )
    await db_session.commit()
    unchanged = await get_dashboard_insights(db_session, seed.organization.id, now=now)
    assert unchanged == baseline

    await _occurrence(db_session, seed, future)
    with_absence = await get_dashboard_insights(db_session, seed.organization.id, now=now)
    assert [(row.teacher_id, row.value) for row in with_absence.teacher_absence_minutes] == [
        (seed.assignment.teacher_id, future.physical_minutes)
    ]
