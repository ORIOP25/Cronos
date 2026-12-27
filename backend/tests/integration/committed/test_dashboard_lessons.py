"""Dashboard schedule health and insights over published lessons."""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from app import models
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.services.dashboard_service import get_dashboard_insights, get_dashboard_summary
from tests._support.occurrences_v1 import _decide, _lessons, _occurrence, _school
from tests._support.scheduler_v1 import (
    MOMENT,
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
