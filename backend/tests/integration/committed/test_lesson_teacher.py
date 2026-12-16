"""Every lesson stores and returns its own teacher (F1-D11, W06, F1-I04).

Changing the teacher of a class subject moves the assignment, but a published
lesson keeps the teacher recorded on it until a new timetable is approved.
"""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.infrastructure.curriculum import sync_curricular_projection
from app.scheduler.infrastructure.models import SchedulerLessonV1
from app.scheduler.infrastructure.operations import week_schedule
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    publish_schedule,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql

PAST_WEEK = date(2026, 9, 14)
FUTURE_WEEK = date(2026, 9, 21)
TODAY = date(2026, 9, 17)


async def _published_school(db_session, *, record_teacher: bool = True):
    seed = await seed_generatable_school(db_session)
    version = await add_version(db_session, seed)
    for week in (PAST_WEEK, FUTURE_WEEK):
        start, end = lesson_interval(week, 9)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"lesson-{week}",
            school_date=week,
            start=start,
            end=end,
            record_teacher=record_teacher,
        )
    teacher_b = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. B"
    )
    return seed, teacher_b


async def _give_the_subject_to(db_session, seed, teacher) -> None:
    link = await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )
    link.teacher_id = teacher.id
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.refresh(seed.assignment)


async def _week_teachers(db_session, seed, week: date, **filters) -> list[int]:
    slots = await week_schedule(
        db_session,
        seed.organization.id,
        week_start=week,
        class_id=None,
        teacher_id=filters.get("teacher_id"),
        today=TODAY,
        now_utc=datetime(2026, 9, 17, 12, tzinfo=UTC),
    )
    return [slot["teacher"]["id"] for slot in slots]


async def test_past_and_published_future_lessons_keep_the_recorded_teacher(db_session):
    seed, teacher_b = await _published_school(db_session)
    teacher_a_id = seed.assignment.teacher_id

    await _give_the_subject_to(db_session, seed, teacher_b)

    assert seed.assignment.teacher_id == teacher_b.id
    assert await _week_teachers(db_session, seed, PAST_WEEK) == [teacher_a_id]
    assert await _week_teachers(db_session, seed, FUTURE_WEEK) == [teacher_a_id]
    assert await _week_teachers(db_session, seed, FUTURE_WEEK, teacher_id=teacher_b.id) == []
    assert await _week_teachers(db_session, seed, FUTURE_WEEK, teacher_id=teacher_a_id) == [
        teacher_a_id
    ]


async def test_a_lesson_written_by_old_code_without_teacher_uses_the_assignment_teacher(
    db_session,
):
    seed, _teacher_b = await _published_school(db_session, record_teacher=False)

    assert await _week_teachers(db_session, seed, FUTURE_WEEK) == [seed.assignment.teacher_id]
    assert await _week_teachers(
        db_session, seed, FUTURE_WEEK, teacher_id=seed.assignment.teacher_id
    ) == [seed.assignment.teacher_id]


async def test_an_approved_timetable_records_the_teacher_of_every_lesson(db_session, monkeypatch):
    seed = await seed_generatable_school(db_session)
    teacher_id = seed.assignment.teacher_id
    await db_session.commit()

    await publish_schedule(db_session, monkeypatch, seed)

    rows = (
        await db_session.scalars(
            select(SchedulerLessonV1).where(
                SchedulerLessonV1.organization_id == seed.organization.id
            )
        )
    ).all()
    assert rows
    assert {row.teacher_id for row in rows} == {teacher_id}
