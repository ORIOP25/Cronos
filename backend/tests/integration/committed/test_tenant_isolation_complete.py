"""
TESTES DE TENANT ISOLATION — COBERTURA COMPLETA (CLERK)
======================================================
Valida isolamento entre organizacoes para TODAS as entidades:
Rooms, Courses, Timeslots, Occurrences, Settings, IDOR.
Reescrito para usar Clerk mock fixtures apos migracao.
"""

from datetime import date, time

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.config import settings
from app.scheduler.infrastructure.models import SchedulerGroupLessonV1
from tests._support.db_fixtures import (
    create_org_and_user,
    create_teacher_profile,
    get_school_room_type_id,
)
from tests._support.scheduler_v1 import add_version, lesson_interval, seed_v1_assignment

API = settings.API_V1_STR


async def _setup_pair(
    db_session: AsyncSession,
    suffix: str,
) -> tuple[tuple[models.Organization, models.User], tuple[models.Organization, models.User]]:
    """Create two organizations with separate persisted administrators."""
    org_a, user_a = await create_org_and_user(
        db_session,
        clerk_user_id=f"user_{suffix}_a",
        email=f"{suffix}_a@test.pt",
        role="admin",
        org_name=f"Org {suffix} A",
        clerk_org_id=f"org_{suffix}_a",
    )
    org_b, user_b = await create_org_and_user(
        db_session,
        clerk_user_id=f"user_{suffix}_b",
        email=f"{suffix}_b@test.pt",
        role="admin",
        org_name=f"Org {suffix} B",
        clerk_org_id=f"org_{suffix}_b",
    )
    await db_session.commit()
    return (org_a, user_a), (org_b, user_b)


def _hdr(user_id: str) -> dict:
    return {"Authorization": f"Bearer test_{user_id}"}


# ============================================================
# ROOMS
# ============================================================
async def test_rooms_isolated_between_orgs(async_client: AsyncClient, db_session: AsyncSession):
    (_org_a, _), (_org_b, _) = await _setup_pair(db_session, "rooms")

    r = await async_client.post(
        f"{API}/rooms/",
        json={
            "name": "Sala Exclusiva A",
            "room_type_id": await get_school_room_type_id(db_session, _org_a.id, "Normal"),
            "capacity": 30,
        },
        headers=_hdr("user_rooms_a"),
    )
    assert r.status_code == 200

    r = await async_client.post(
        f"{API}/rooms/",
        json={
            "name": "Sala Exclusiva B",
            "room_type_id": await get_school_room_type_id(db_session, _org_b.id, "Laboratório"),
            "capacity": 20,
        },
        headers=_hdr("user_rooms_b"),
    )
    assert r.status_code == 200

    resp_a = await async_client.get(f"{API}/rooms/", headers=_hdr("user_rooms_a"))
    names_a = [item["name"] for item in resp_a.json()]
    assert "Sala Exclusiva A" in names_a
    assert "Sala Exclusiva B" not in names_a

    resp_b = await async_client.get(f"{API}/rooms/", headers=_hdr("user_rooms_b"))
    names_b = [item["name"] for item in resp_b.json()]
    assert "Sala Exclusiva B" in names_b
    assert "Sala Exclusiva A" not in names_b


# ============================================================
# COURSES
# ============================================================
async def test_courses_isolated_between_orgs(async_client: AsyncClient, db_session: AsyncSession):
    (_org_a, _), (_org_b, _) = await _setup_pair(db_session, "courses")

    r = await async_client.post(
        f"{API}/courses/",
        json={
            "name": "Curso Exclusivo A",
            "abbreviation": "CEA",
        },
        headers=_hdr("user_courses_a"),
    )
    assert r.status_code == 200

    r = await async_client.post(
        f"{API}/courses/",
        json={
            "name": "Curso Exclusivo B",
            "abbreviation": "CEB",
        },
        headers=_hdr("user_courses_b"),
    )
    assert r.status_code == 200

    resp_a = await async_client.get(f"{API}/courses/", headers=_hdr("user_courses_a"))
    names_a = [c["name"] for c in resp_a.json()]
    assert "Curso Exclusivo A" in names_a
    assert "Curso Exclusivo B" not in names_a

    resp_b = await async_client.get(f"{API}/courses/", headers=_hdr("user_courses_b"))
    names_b = [c["name"] for c in resp_b.json()]
    assert "Curso Exclusivo B" in names_b
    assert "Curso Exclusivo A" not in names_b


# ============================================================
# TIMESLOTS
# ============================================================
async def test_timeslots_isolated_between_orgs(async_client: AsyncClient, db_session: AsyncSession):
    (_org_a, _), (_org_b, _) = await _setup_pair(db_session, "slots")

    r = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json={
            "grid_settings": {},
            "timeslots": {
                "start_time": "08:00",
                "end_time": "10:00",
                "slot_duration_minutes": 50,
                "break_duration_minutes": 10,
                "days_of_week": [0],
            },
        },
        headers=_hdr("user_slots_a"),
    )
    assert r.status_code == 200

    r = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json={
            "grid_settings": {},
            "timeslots": {
                "start_time": "14:00",
                "end_time": "16:00",
                "slot_duration_minutes": 50,
                "break_duration_minutes": 10,
                "days_of_week": [1],
            },
        },
        headers=_hdr("user_slots_b"),
    )
    assert r.status_code == 200

    resp_a = await async_client.get(f"{API}/timeslots/", headers=_hdr("user_slots_a"))
    day_a = {ts["day_of_week"] for ts in resp_a.json()}
    assert day_a == {0}

    resp_b = await async_client.get(f"{API}/timeslots/", headers=_hdr("user_slots_b"))
    day_b = {ts["day_of_week"] for ts in resp_b.json()}
    assert day_b == {1}


# ============================================================
# OCCURRENCES
# ============================================================
async def test_occurrences_not_visible_across_orgs(
    async_client: AsyncClient, db_session: AsyncSession
):
    (_org_a, _), (_org_b, _) = await _setup_pair(db_session, "occ")

    r = await async_client.get(f"{API}/occurrences/", headers=_hdr("user_occ_b"))
    assert r.status_code == 200
    assert r.json()["items"] == []

    resp_cross = await async_client.get(
        f"{API}/occurrences/99999/substitutes/recommendations",
        headers=_hdr("user_occ_a"),
    )
    assert resp_cross.status_code == 404


# ============================================================
# SETTINGS
# ============================================================
async def test_settings_isolated_between_orgs(async_client: AsyncClient, db_session: AsyncSession):
    (_org_a, _), (_org_b, _) = await _setup_pair(db_session, "set")

    r = await async_client.post(
        f"{API}/school/settings/",
        json={
            "school_start_date": "2025-09-01",
            "school_hard_end_date": "2026-07-31",
        },
        headers=_hdr("user_set_a"),
    )
    assert r.status_code == 200

    resp_a = await async_client.get(f"{API}/school/settings/", headers=_hdr("user_set_a"))
    assert resp_a.status_code == 200
    data_a = resp_a.json()
    assert "school_start_date" in data_a

    resp_b = await async_client.get(f"{API}/school/settings/", headers=_hdr("user_set_b"))
    assert resp_b.status_code == 404


# ============================================================
# IDOR — Insecure Direct Object Reference
# ============================================================
async def test_cannot_access_room_from_other_org(
    async_client: AsyncClient, db_session: AsyncSession
):
    (_org_a, _), (_org_b, _) = await _setup_pair(db_session, "idor_room")

    r = await async_client.post(
        f"{API}/rooms/",
        json={
            "name": "Sala IDOR",
            "room_type_id": await get_school_room_type_id(db_session, _org_a.id, "Normal"),
            "capacity": 30,
        },
        headers=_hdr("user_idor_room_a"),
    )
    room_id = r.json()["id"]

    r = await async_client.get(f"{API}/rooms/{room_id}", headers=_hdr("user_idor_room_b"))
    assert r.status_code == 405


async def test_cannot_access_course_from_other_org(
    async_client: AsyncClient, db_session: AsyncSession
):
    (_org_a, _), (_org_b, _) = await _setup_pair(db_session, "idor_course")

    r = await async_client.post(
        f"{API}/courses/",
        json={
            "name": "Curso IDOR",
            "abbreviation": "CID",
        },
        headers=_hdr("user_idor_course_a"),
    )
    course_id = r.json()["id"]

    r = await async_client.get(f"{API}/courses/{course_id}", headers=_hdr("user_idor_course_b"))
    assert r.status_code == 404


async def test_teacher_lunch_preference_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "lunch")
    teacher_a = await create_teacher_profile(db_session, organization_id=org_a.id, name="Lunch A")
    db_session.add(
        models.TeacherLunchPreference(
            organization_id=org_a.id,
            teacher_id=teacher_a.id,
            weekday=0,
            week=1,
            start_time=time(12, 0),
        )
    )
    await db_session.commit()

    async def _set_tenant(organization_id: int) -> None:
        await runtime_db_session.execute(
            text("SELECT set_config('app.current_organization_id', :org, true)"),
            {"org": str(organization_id)},
        )

    await _set_tenant(org_b.id)
    assert (await runtime_db_session.scalars(select(models.TeacherLunchPreference))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.TeacherLunchPreference(
                organization_id=org_a.id,
                teacher_id=teacher_a.id,
                weekday=1,
                week=1,
                start_time=time(12, 0),
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_tenant(org_a.id)
    rows = (await runtime_db_session.scalars(select(models.TeacherLunchPreference))).all()
    assert [(row.teacher_id, row.weekday) for row in rows] == [(teacher_a.id, 0)]


async def test_school_building_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "building")
    building_a = await db_session.scalar(
        select(models.SchoolBuilding).where(models.SchoolBuilding.organization_id == org_a.id)
    )
    building_b = await db_session.scalar(
        select(models.SchoolBuilding).where(models.SchoolBuilding.organization_id == org_b.id)
    )
    assert building_a is not None and building_b is not None

    async def _set_tenant(organization_id: int) -> None:
        await runtime_db_session.execute(
            text("SELECT set_config('app.current_organization_id', :org, true)"),
            {"org": str(organization_id)},
        )

    await _set_tenant(org_b.id)
    visible = (await runtime_db_session.scalars(select(models.SchoolBuilding))).all()
    assert [(row.id, row.organization_id) for row in visible] == [(building_b.id, org_b.id)]
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.SchoolBuilding(
                organization_id=org_a.id,
                name="Outra Escola",
                code="OE",
                has_own_grid=True,
                sort_order=2,
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_tenant(org_a.id)
    visible_a = (await runtime_db_session.scalars(select(models.SchoolBuilding))).all()
    assert [(row.id, row.organization_id) for row in visible_a] == [(building_a.id, org_a.id)]


async def test_class_building_day_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "building_day")
    building_a = await db_session.scalar(
        select(models.SchoolBuilding).where(models.SchoolBuilding.organization_id == org_a.id)
    )
    course = models.Course(organization_id=org_a.id, name="Curso Isolado", abbreviation="CISO")
    db_session.add(course)
    await db_session.flush()
    school_class = models.Class(
        organization_id=org_a.id,
        name="Turma Isolada",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=course.id,
        building_id=building_a.id,
    )
    db_session.add(school_class)
    await db_session.flush()
    db_session.add(
        models.ClassBuildingDay(
            organization_id=org_a.id,
            class_id=school_class.id,
            building_id=building_a.id,
            weekday=2,
        )
    )
    await db_session.commit()

    async def _set_tenant(organization_id: int) -> None:
        await runtime_db_session.execute(
            text("SELECT set_config('app.current_organization_id', :org, true)"),
            {"org": str(organization_id)},
        )

    await _set_tenant(org_b.id)
    assert (await runtime_db_session.scalars(select(models.ClassBuildingDay))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.ClassBuildingDay(
                organization_id=org_a.id,
                class_id=school_class.id,
                building_id=building_a.id,
                weekday=3,
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_tenant(org_a.id)
    rows = (await runtime_db_session.scalars(select(models.ClassBuildingDay))).all()
    assert [(row.class_id, row.weekday) for row in rows] == [(school_class.id, 2)]


async def _set_runtime_tenant(runtime_db_session: AsyncSession, organization_id: int) -> None:
    await runtime_db_session.execute(
        text("SELECT set_config('app.current_organization_id', :org, true)"),
        {"org": str(organization_id)},
    )


async def test_school_role_type_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "role_type")
    role_a = models.SchoolRoleType(organization_id=org_a.id, name="Direção de turma", code="DT")
    role_b = models.SchoolRoleType(organization_id=org_b.id, name="Direção de curso", code="DC")
    db_session.add_all([role_a, role_b])
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    visible = (await runtime_db_session.scalars(select(models.SchoolRoleType))).all()
    assert [(row.id, row.organization_id) for row in visible] == [(role_b.id, org_b.id)]
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.SchoolRoleType(organization_id=org_a.id, name="Outros", code="OUTROS")
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    visible_a = (await runtime_db_session.scalars(select(models.SchoolRoleType))).all()
    assert [(row.id, row.organization_id) for row in visible_a] == [(role_a.id, org_a.id)]


async def test_teacher_role_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "teacher_role")
    teacher_a = await create_teacher_profile(db_session, organization_id=org_a.id, name="Role A")
    role_type_a = models.SchoolRoleType(organization_id=org_a.id, name="Outros", code="OUTROS")
    db_session.add(role_type_a)
    await db_session.flush()
    role_a = models.TeacherRole(
        organization_id=org_a.id,
        teacher_id=teacher_a.id,
        role_type_id=role_type_a.id,
        annual_minutes=4800,
        source="manual",
    )
    db_session.add(role_a)
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    assert (await runtime_db_session.scalars(select(models.TeacherRole))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.TeacherRole(
                organization_id=org_a.id,
                teacher_id=teacher_a.id,
                role_type_id=role_type_a.id,
                annual_minutes=600,
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    rows = (await runtime_db_session.scalars(select(models.TeacherRole))).all()
    assert [(row.id, row.organization_id) for row in rows] == [(role_a.id, org_a.id)]


async def test_teacher_role_slot_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "role_slot")
    teacher_a = await create_teacher_profile(db_session, organization_id=org_a.id, name="Slot A")
    role_type_a = models.SchoolRoleType(organization_id=org_a.id, name="Outros", code="OUTROS")
    db_session.add(role_type_a)
    await db_session.flush()
    role_a = models.TeacherRole(
        organization_id=org_a.id,
        teacher_id=teacher_a.id,
        role_type_id=role_type_a.id,
        annual_minutes=4800,
    )
    timeslot_a = models.Timeslot(
        organization_id=org_a.id, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    db_session.add_all([role_a, timeslot_a])
    await db_session.flush()
    slot_a = models.TeacherRoleSlot(
        organization_id=org_a.id,
        teacher_role_id=role_a.id,
        timeslot_id=timeslot_a.id,
        week=1,
    )
    db_session.add(slot_a)
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    assert (await runtime_db_session.scalars(select(models.TeacherRoleSlot))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.TeacherRoleSlot(
                organization_id=org_a.id,
                teacher_role_id=role_a.id,
                timeslot_id=timeslot_a.id,
                week=2,
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    rows = (await runtime_db_session.scalars(select(models.TeacherRoleSlot))).all()
    assert [(row.id, row.organization_id) for row in rows] == [(slot_a.id, org_a.id)]


async def test_school_meeting_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "meeting")
    meeting_a = models.SchoolMeeting(
        organization_id=org_a.id,
        title="Reunião A",
        date=date(2026, 9, 1),
        start_time=time(9),
        end_time=time(10),
        participant_mode="ALL",
    )
    db_session.add(meeting_a)
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    assert (await runtime_db_session.scalars(select(models.SchoolMeeting))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.SchoolMeeting(
                organization_id=org_a.id,
                title="Reunião de outra escola",
                date=date(2026, 9, 2),
                start_time=time(9),
                end_time=time(10),
                participant_mode="ALL",
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    rows = (await runtime_db_session.scalars(select(models.SchoolMeeting))).all()
    assert [(row.id, row.organization_id) for row in rows] == [(meeting_a.id, org_a.id)]


async def test_school_meeting_teacher_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "meeting_teacher")
    teacher_a = await create_teacher_profile(db_session, organization_id=org_a.id, name="Meeting A")
    meeting_a = models.SchoolMeeting(
        organization_id=org_a.id,
        title="Reunião com docente",
        date=date(2026, 9, 1),
        start_time=time(9),
        end_time=time(10),
        participant_mode="LISTED",
    )
    db_session.add(meeting_a)
    await db_session.flush()
    attendee_a = models.SchoolMeetingTeacher(
        organization_id=org_a.id, meeting_id=meeting_a.id, teacher_id=teacher_a.id
    )
    db_session.add(attendee_a)
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    assert (await runtime_db_session.scalars(select(models.SchoolMeetingTeacher))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.SchoolMeetingTeacher(
                organization_id=org_a.id, meeting_id=meeting_a.id, teacher_id=teacher_a.id
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    rows = (await runtime_db_session.scalars(select(models.SchoolMeetingTeacher))).all()
    assert [(row.id, row.organization_id) for row in rows] == [(attendee_a.id, org_a.id)]


async def test_school_rule_and_target_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "school_rule")
    teacher_a = await create_teacher_profile(db_session, organization_id=org_a.id, name="Rule A")
    rule_a = models.SchoolRule(
        organization_id=org_a.id,
        kind="UNAVAILABLE",
        strength="HARD",
        target_count=1,
        targets=[models.SchoolRuleTarget(organization_id=org_a.id, teacher_id=teacher_a.id)],
    )
    db_session.add(rule_a)
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    for model in (models.SchoolRule, models.SchoolRuleTarget):
        assert (await runtime_db_session.scalars(select(model))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.SchoolRule(
                organization_id=org_a.id, kind="UNAVAILABLE", strength="HARD", target_count=0
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    rules = (await runtime_db_session.scalars(select(models.SchoolRule))).all()
    targets = (await runtime_db_session.scalars(select(models.SchoolRuleTarget))).all()
    assert [(row.id, row.organization_id) for row in rules] == [(rule_a.id, org_a.id)]
    assert [(row.rule_id, row.organization_id) for row in targets] == [(rule_a.id, org_a.id)]


async def test_student_groups_and_their_lessons_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    seed = await seed_v1_assignment(db_session)
    version = await add_version(db_session, seed)
    (org_b, _), _ = await _setup_pair(db_session, "student_group")
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name="Grupo",
        teacher_id=seed.assignment.teacher_id,
        room_id=seed.room.id,
        weekly_minutes=50,
        lessons_per_day=1,
        class_count=1,
        classes=[
            models.StudentGroupClass(
                organization_id=seed.organization.id,
                class_id=seed.assignment.class_id,
                student_count=5,
            )
        ],
    )
    db_session.add(group)
    await db_session.flush()
    starts_at, ends_at = lesson_interval(date(2026, 9, 22), 10)
    db_session.add(
        SchedulerGroupLessonV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            version_id=version.id,
            group_id=group.id,
            stable_key="G:1",
            teacher_id=seed.assignment.teacher_id,
            room_id=seed.room.id,
            starts_at=starts_at,
            ends_at=ends_at,
        )
    )
    await db_session.commit()
    org_id, teacher_id, room_id = seed.organization.id, group.teacher_id, group.room_id
    tables = (models.StudentGroup, models.StudentGroupClass, SchedulerGroupLessonV1)

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    for model in tables:
        assert (await runtime_db_session.scalars(select(model))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.StudentGroup(
                organization_id=org_id,
                name="Intruso",
                teacher_id=teacher_id,
                room_id=room_id,
                weekly_minutes=50,
                lessons_per_day=1,
                class_count=0,
            )
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_id)
    for model in tables:
        assert len((await runtime_db_session.scalars(select(model))).all()) == 1


async def test_building_lunch_turn_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "lunch_turn")
    building_a = models.SchoolBuilding(organization_id=org_a.id, name="Turn A", code="TA")
    db_session.add(building_a)
    await db_session.flush()
    turn = dict(
        organization_id=org_a.id,
        building_id=building_a.id,
        start_time=time(12, 0),
        end_time=time(13, 0),
    )
    turn_a = models.BuildingLunchTurn(**turn)
    db_session.add(turn_a)
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    assert (await runtime_db_session.scalars(select(models.BuildingLunchTurn))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(models.BuildingLunchTurn(**{**turn, "start_time": time(11, 0)}))
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    rows = (await runtime_db_session.scalars(select(models.BuildingLunchTurn))).all()
    assert [(row.id, row.organization_id) for row in rows] == [(turn_a.id, org_a.id)]


async def test_room_course_isolated_between_orgs(
    db_session: AsyncSession, runtime_db_session: AsyncSession
):
    (org_a, _), (org_b, _) = await _setup_pair(db_session, "room_course")
    building = models.SchoolBuilding(organization_id=org_a.id, name="Courses", code="CO")
    room_type_id = await get_school_room_type_id(db_session, org_a.id, "Normal")
    course = models.Course(organization_id=org_a.id, name="Curso A", abbreviation="CA")
    db_session.add_all([building, course])
    await db_session.flush()
    room = models.Room(
        organization_id=org_a.id,
        name="Sala A",
        building_id=building.id,
        room_type_id=room_type_id,
        course_links=[models.RoomCourse(organization_id=org_a.id, course_id=course.id)],
    )
    db_session.add(room)
    await db_session.commit()

    await _set_runtime_tenant(runtime_db_session, org_b.id)
    assert (await runtime_db_session.scalars(select(models.RoomCourse))).all() == []
    with pytest.raises(DBAPIError):
        runtime_db_session.add(
            models.RoomCourse(organization_id=org_a.id, room_id=room.id, course_id=course.id)
        )
        await runtime_db_session.flush()
    await runtime_db_session.rollback()

    await _set_runtime_tenant(runtime_db_session, org_a.id)
    links = (await runtime_db_session.scalars(select(models.RoomCourse))).all()
    assert [(row.room_id, row.course_id) for row in links] == [(room.id, course.id)]
