"""Timetable by room (F5-D24): lessons, substitutions and groups of one room."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app import models
from app.config import settings
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
)
from app.scheduler.infrastructure.operations import week_schedule
from tests._support.db_fixtures import (
    accept_current_legal_documents,
    create_teacher_profile,
    create_teacher_user,
)
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_v1_assignment,
)
from tests.integration.committed.joint_lesson_support import (
    SCHOOL_DATE,
    add_joint_lesson,
    seed_joint_pair,
)

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
WEEK_START = SCHOOL_DATE - timedelta(days=SCHOOL_DATE.weekday())
NOW = datetime(2026, 9, 22, 10, tzinfo=UTC)


async def _add_room(db_session, seed, name: str) -> models.Room:
    room = models.Room(
        name=name,
        capacity=25,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(room)
    await db_session.flush()
    return room


async def _week(
    db_session,
    seed,
    *,
    room_id: int | None = None,
    class_id: int | None = None,
    teacher_id: int | None = None,
) -> list[dict]:
    return await week_schedule(
        db_session,
        seed.organization.id,
        week_start=WEEK_START,
        class_id=class_id,
        teacher_id=teacher_id,
        room_id=room_id,
        today=SCHOOL_DATE,
    )


async def _substitute(
    db_session, seed, lesson, class_id: int, substitute, *, room_id=None, status="ACTIVE"
) -> models.OperationalScheduleBlock:
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_id,
        subject_id=seed.subject.id,
        teacher_id=substitute.id,
    )
    timeslot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.day_of_week == SCHOOL_DATE.weekday(),
            models.Timeslot.start_time == time(9, 0),
        )
    ) or models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=SCHOOL_DATE.weekday(),
        start_time=time(9, 0),
        end_time=time(10, 0),
    )
    log = SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        decision="SUBSTITUTED",
        decided_at=NOW,
        decided_by_membership_id=seed.membership.id,
        logged_by_membership_id=seed.membership.id,
        logged_at=NOW,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )
    db_session.add_all((assignment, timeslot, log))
    await db_session.flush()
    block = models.OperationalScheduleBlock(
        organization_id=seed.organization.id,
        origin_kind=models.OperationalBlockOrigin.V1,
        source_v1_lesson_log_id=log.id,
        substitute_curricular_assignment_id=assignment.id,
        date=SCHOOL_DATE,
        timeslot_id=timeslot.id,
        room_id=room_id or lesson.room_id,
        class_id=class_id,
        teacher_id=substitute.id,
        subject_id=seed.subject.id,
        module_id=seed.module.id,
        status=models.OperationalBlockStatus[status],
        execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        created_by_membership_id=seed.membership.id,
    )
    db_session.add(block)
    await db_session.flush()
    return block


async def _teacher_headers(db_session, seed, suffix: str) -> dict[str, str]:
    teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name=f"Prof. {suffix}"
    )
    user = await create_teacher_user(
        db_session,
        clerk_user_id=f"room_{suffix}",
        email=f"room.{suffix}@escola.pt",
        name=f"Prof. {suffix}",
        org_id=seed.organization.id,
        teacher_id=teacher.id,
    )
    membership = await db_session.scalar(
        select(models.OrganizationMembership).where(
            models.OrganizationMembership.organization_id == seed.organization.id,
            models.OrganizationMembership.account_id == user.id,
        )
    )
    await accept_current_legal_documents(
        db_session, organization_id=seed.organization.id, membership_id=membership.id
    )
    await db_session.commit()
    return {"Authorization": f"Bearer test_room_{suffix}"}


async def test_room_shows_only_its_own_lessons(db_session):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="room_a_admin", clerk_org_id="room_a_org"
    )
    room_b = await _add_room(db_session, seed, "Sala B")
    version = await add_version(db_session, seed, status="ACTIVE")
    start_a, end_a = lesson_interval(SCHOOL_DATE, 9)
    lesson_a = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="room-a",
        school_date=SCHOOL_DATE,
        start=start_a,
        end=end_a,
        room_id=seed.room.id,
    )
    start_b, end_b = lesson_interval(SCHOOL_DATE, 10)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="room-b",
        school_date=SCHOOL_DATE,
        start=start_b,
        end=end_b,
        room_id=room_b.id,
    )
    await db_session.commit()

    slots = await _week(db_session, seed, room_id=seed.room.id)

    assert [slot["scheduler_lesson_id"] for slot in slots] == [lesson_a.id]
    assert slots[0]["room"]["id"] == seed.room.id


async def test_joint_lesson_of_the_room_is_one_card_with_all_classes(db_session):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="room_joint_admin", clerk_org_id="room_joint_org"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="room-joint"
    )
    await db_session.commit()

    slots = await _week(db_session, seed, room_id=seed.room.id)

    joint = [slot for slot in slots if slot["scheduler_lesson_id"] in {lesson_a.id, lesson_b.id}]
    assert len(joint) == 1, "A sala mostra um só cartão para a aula conjunta."
    assert {info["id"] for info in joint[0]["class_infos"]} == {seed.class_.id, class_b.id}


async def test_substitution_in_another_room_hides_the_lesson_from_the_original_room(db_session):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="room_sub_admin", clerk_org_id="room_sub_org"
    )
    room_b = await _add_room(db_session, seed, "Sala B")
    version = await add_version(db_session, seed, status="ACTIVE")
    start, end = lesson_interval(SCHOOL_DATE, 9)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="room-sub",
        school_date=SCHOOL_DATE,
        start=start,
        end=end,
        room_id=seed.room.id,
    )
    substitute = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Substituto"
    )
    block = await _substitute(
        db_session, seed, lesson, seed.class_.id, substitute, room_id=room_b.id
    )
    await db_session.commit()

    original_room = await _week(db_session, seed, room_id=seed.room.id)
    substitute_room = await _week(db_session, seed, room_id=room_b.id)

    assert original_room == []
    assert [slot["operational_block_id"] for slot in substitute_room] == [block.id]
    assert substitute_room[0]["scheduler_lesson_id"] is None
    assert substitute_room[0]["room"]["id"] == room_b.id
    assert substitute_room[0]["is_substituted_block"] is True


async def test_joint_substitution_undone_for_one_class_still_shows_the_substitute(db_session):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="room_jsub_admin", clerk_org_id="room_jsub_org"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="room-joint-sub"
    )
    substitute = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Substituto"
    )
    block_a = await _substitute(
        db_session, seed, lesson_a, seed.class_.id, substitute, status="ACTIVE"
    )
    await _substitute(db_session, seed, lesson_b, class_b.id, substitute, status="CANCELLED")
    await db_session.commit()

    slots = await _week(db_session, seed, room_id=seed.room.id)

    shown = {(slot["operational_block_id"], slot["teacher"]["id"]) for slot in slots}
    assert (block_a.id, substitute.id) in shown, "A aula do substituto desapareceu da sala."
    assert len(slots) == 2


async def test_group_lesson_is_filtered_by_its_room(db_session):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="room_group_admin", clerk_org_id="room_group_org"
    )
    room_b = await _add_room(db_session, seed, "Sala B")
    version = await add_version(db_session, seed, status="ACTIVE")
    teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Grupo"
    )
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name="Grupo Sala",
        teacher_id=teacher.id,
        room_id=seed.room.id,
        weekly_minutes=50,
        lessons_per_day=1,
        starts_on=SCHOOL_DATE,
        ends_on=SCHOOL_DATE,
        class_count=1,
        classes=[
            models.StudentGroupClass(
                organization_id=seed.organization.id,
                class_id=seed.class_.id,
                student_count=5,
                linked=False,
            )
        ],
    )
    db_session.add(group)
    await db_session.flush()
    start_a = datetime(2026, 9, 22, 9, tzinfo=UTC)
    start_b = datetime(2026, 9, 22, 10, tzinfo=UTC)
    db_session.add_all(
        (
            SchedulerGroupLessonV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                version_id=version.id,
                group_id=group.id,
                stable_key="room-group-a",
                teacher_id=teacher.id,
                room_id=seed.room.id,
                starts_at=start_a,
                ends_at=start_a + timedelta(minutes=50),
            ),
            SchedulerGroupLessonV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                version_id=version.id,
                group_id=group.id,
                stable_key="room-group-b",
                teacher_id=teacher.id,
                room_id=room_b.id,
                starts_at=start_b,
                ends_at=start_b + timedelta(minutes=50),
            ),
        )
    )
    await db_session.commit()

    room_a = await _week(db_session, seed, room_id=seed.room.id)
    other_room = await _week(db_session, seed, room_id=room_b.id)

    assert len(room_a) == 1
    assert room_a[0]["block_source"] == "group"
    assert room_a[0]["room"]["id"] == seed.room.id
    assert room_a[0]["student_group"]["id"] == group.id
    assert [info["id"] for info in room_a[0]["class_infos"]] == [seed.class_.id]
    assert len(other_room) == 1
    assert other_room[0]["block_source"] == "group"
    assert other_room[0]["room"]["id"] == room_b.id


async def test_teacher_without_admin_cannot_filter_by_room(async_client: AsyncClient, db_session):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="room_http_admin", clerk_org_id="room_http_org"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    start, end = lesson_interval(SCHOOL_DATE, 9)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="room-http",
        school_date=SCHOOL_DATE,
        start=start,
        end=end,
        room_id=seed.room.id,
    )
    await db_session.commit()

    admin_response = await async_client.get(
        f"{API}/schedule/week",
        headers={"Authorization": "Bearer test_room_http_admin"},
        params={"week_start": WEEK_START.isoformat(), "room_id": seed.room.id},
    )
    assert admin_response.status_code == 200, admin_response.text
    assert [slot["scheduler_lesson_id"] for slot in admin_response.json()] == [lesson.id]

    teacher_headers = await _teacher_headers(db_session, seed, "schedule_teacher")
    teacher_response = await async_client.get(
        f"{API}/schedule/week",
        headers=teacher_headers,
        params={"week_start": WEEK_START.isoformat(), "room_id": seed.room.id},
    )
    assert teacher_response.status_code == 403
    assert teacher_response.json()["detail"]["code"] == "teacher_schedule_forbidden"


async def test_room_of_another_organization_returns_no_lessons(db_session):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="room_tenant_a", clerk_org_id="room_tenant_a_org"
    )
    other = await seed_v1_assignment(
        db_session, clerk_user_id="room_tenant_b", clerk_org_id="room_tenant_b_org"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    start, end = lesson_interval(SCHOOL_DATE, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="room-tenant",
        school_date=SCHOOL_DATE,
        start=start,
        end=end,
        room_id=seed.room.id,
    )
    await db_session.commit()

    assert await _week(db_session, seed, room_id=other.room.id) == []
