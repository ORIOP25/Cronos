"""Public class timetable link: login-free, read-only, subject and room only."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select

from app import models
from app.config import settings
from app.scheduler.infrastructure.models import SchedulerLessonLogV1
from tests._support.scheduler_v1 import (
    V1Seed,
    add_lesson,
    add_version,
    lesson_interval,
    seed_v1_assignment,
)

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
TOKEN = "publicTokenA0123456789"
WEEK_START = date(2026, 9, 21)
TUESDAY = date(2026, 9, 22)
MOMENT = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
PUBLIC_KEYS = {
    "date",
    "day_of_week",
    "start_time",
    "end_time",
    "subject_id",
    "subject_name",
    "room_name",
    "status",
}
UNAVAILABLE = {
    "code": "public_timetable_unavailable",
    "message": "Este link não está disponível.",
}


async def _publish(db_session, seed: V1Seed, *, token: str = TOKEN, enabled: bool = True) -> None:
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            public_timetable_enabled=enabled,
            public_timetable_token=token,
        )
    )
    await db_session.flush()


def _summary(async_client, token: str = TOKEN):
    return async_client.get(f"{API}/public/timetables/{token}")


def _week(async_client, class_id: int, token: str = TOKEN):
    return async_client.get(
        f"{API}/public/timetables/{token}/week",
        params={"class_id": class_id, "week_start": WEEK_START.isoformat()},
    )


def _log(seed: V1Seed, lesson_id: int, *, decision: str | None) -> SchedulerLessonLogV1:
    return SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=lesson_id,
        status="OCCURRENCE",
        decision=decision,
        decided_at=MOMENT if decision else None,
        decided_by_membership_id=seed.membership.id if decision else None,
        logged_by_membership_id=seed.membership.id,
        logged_at=MOMENT,
        created_at=MOMENT,
        updated_at=MOMENT,
    )


async def test_summary_lists_the_school_classes_year_and_grid(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed)
    await add_version(db_session, seed)
    archived = models.Class(
        name="Arquivada",
        size=20,
        start_year=2023,
        end_year=2026,
        grade_level=12,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
        is_archived=True,
    )
    db_session.add_all(
        (
            archived,
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=1,
                start_time=time(9, 0),
                end_time=time(10, 0),
            ),
        )
    )
    await db_session.commit()

    response = await _summary(async_client)

    assert response.status_code == 200
    assert response.json() == {
        "school_name": seed.organization.name,
        "start_date": "2026-09-01",
        "end_date": "2027-07-31",
        "has_schedule": True,
        "classes": [{"id": seed.class_.id, "name": "A"}],
        "timeslots": [{"day_of_week": 1, "start_time": "09:00", "end_time": "10:00"}],
        # W09: the public summary exposes the publication boundary.
        "publish_by_periods_enabled": False,
        "published_until": None,
    }


async def test_disabled_unknown_and_replaced_links_look_the_same(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed, enabled=False)
    await db_session.commit()

    responses = [
        await _summary(async_client),
        await _week(async_client, seed.class_.id),
        await _summary(async_client, "inventedTokenZZZZZZZZZ"),
    ]

    assert [response.status_code for response in responses] == [404, 404, 404]
    for response in responses:
        detail = response.json()["detail"]
        assert {"code": detail["code"], "message": detail["message"]} == UNAVAILABLE


async def test_a_token_with_a_nul_byte_answers_like_an_unknown_token(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed)
    await db_session.commit()

    unknown = await _summary(async_client, "inventedTokenZZZZZZZZZ")
    nul_summary = await _summary(async_client, "%00abc")
    nul_week = await _week(async_client, seed.class_.id, "%00abc")

    for response in (nul_summary, nul_week, unknown):
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert {"code": detail["code"], "message": detail["message"]} == UNAVAILABLE


async def test_a_new_link_replaces_the_old_one(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed)
    await db_session.commit()
    admin = {"Authorization": "Bearer test_v1_admin"}

    regenerated = await async_client.post(
        f"{API}/school/settings/public-timetable/regenerate", headers=admin
    )

    assert regenerated.status_code == 200
    new_token = regenerated.json()["token"]
    assert (await _summary(async_client)).status_code == 404
    assert (await _summary(async_client, new_token)).status_code == 200


async def test_a_class_of_another_school_is_not_found(async_client, db_session):
    seed_a = await seed_v1_assignment(db_session)
    seed_b = await seed_v1_assignment(
        db_session, clerk_user_id="public_b_admin", clerk_org_id="public_org_b"
    )
    await _publish(db_session, seed_a)
    version_b = await add_version(db_session, seed_b)
    start, end = lesson_interval(TUESDAY, 9)
    await add_lesson(
        db_session, seed_b, version_b, stable_key="b", school_date=TUESDAY, start=start, end=end
    )
    await db_session.commit()

    response = await _week(async_client, seed_b.class_.id)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "public_class_not_found"


async def test_week_shows_only_the_approved_version(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed)
    active = await add_version(db_session, seed)
    candidate = await add_version(db_session, seed, status="CANDIDATE", digest="b" * 64)
    nine, ten = lesson_interval(TUESDAY, 9)
    eleven, noon = lesson_interval(TUESDAY, 11)
    await add_lesson(
        db_session, seed, active, stable_key="a", school_date=TUESDAY, start=nine, end=ten
    )
    await add_lesson(
        db_session, seed, candidate, stable_key="c", school_date=TUESDAY, start=eleven, end=noon
    )
    await db_session.commit()

    before = await _week(async_client, seed.class_.id)
    active.status = "SUPERSEDED"
    await db_session.flush()
    candidate.status = "ACTIVE"
    candidate.approved_at = MOMENT
    await db_session.commit()
    after = await _week(async_client, seed.class_.id)

    # Lessons are stored in UTC; Lisbon is UTC+1 in September.
    assert [slot["start_time"] for slot in before.json()] == ["10:00"]
    assert [slot["start_time"] for slot in after.json()] == ["12:00"]


async def test_week_shows_subject_room_and_the_real_lesson_state(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed)
    version = await add_version(db_session, seed)
    lessons = {}
    for hour, key in ((8, "gap"), (9, "pending"), (10, "substituted"), (11, "normal")):
        start, end = lesson_interval(TUESDAY, hour)
        lessons[key] = await add_lesson(
            db_session, seed, version, stable_key=key, school_date=TUESDAY, start=start, end=end
        )
    slot = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=TUESDAY.weekday(),
        start_time=time(10, 0),
        end_time=time(11, 0),
    )
    substitution = _log(seed, lessons["substituted"].id, decision="SUBSTITUTED")
    db_session.add_all(
        (
            slot,
            substitution,
            _log(seed, lessons["gap"].id, decision="GAP"),
            _log(seed, lessons["pending"].id, decision=None),
        )
    )
    await db_session.flush()
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=seed.organization.id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_v1_lesson_log_id=substitution.id,
            substitute_curricular_assignment_id=seed.assignment.id,
            date=TUESDAY,
            timeslot_id=slot.id,
            room_id=seed.room.id,
            class_id=seed.class_.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.commit()
    teacher_name = await db_session.scalar(
        select(models.Teacher.name).where(models.Teacher.id == seed.assignment.teacher_id)
    )

    response = await _week(async_client, seed.class_.id)

    assert response.status_code == 200
    body = response.json()
    assert all(set(item) == PUBLIC_KEYS for item in body)
    assert teacher_name not in response.text
    assert [(item["start_time"], item["status"]) for item in body] == [
        ("09:00", "CANCELLED"),
        ("10:00", "SCHEDULED"),
        ("11:00", "SCHEDULED"),
        ("12:00", "SCHEDULED"),
    ]
    assert {(item["subject_name"], item["room_name"]) for item in body} == {("Subject", "Sala")}


async def test_a_school_without_an_approved_schedule_says_so(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed)
    await db_session.commit()

    summary = await _summary(async_client)
    week = await _week(async_client, seed.class_.id)

    assert summary.status_code == 200
    assert summary.json()["has_schedule"] is False
    assert week.status_code == 200
    assert week.json() == []


async def test_public_week_is_not_held_to_the_default_hourly_limit(
    async_client, db_session, enabled_rate_limiter
):
    seed = await seed_v1_assignment(db_session)
    await _publish(db_session, seed)
    await db_session.commit()

    statuses = [(await _week(async_client, seed.class_.id)).status_code for _ in range(60)]

    assert statuses == [200] * 60
