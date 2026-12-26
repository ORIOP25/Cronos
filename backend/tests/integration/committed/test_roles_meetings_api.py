"""API contracts for roles, meetings and directors (Phase 3 S16: W19, W21, W23).

Covers role types and teacher roles CRUD, role settings, the teacher role week
projection on read (F3-D35), meetings with affected published lessons and
confirmation (F3-R15, W23), class/course directors (F3-R32) and tenant
isolation (F3-R17).
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select

from app import models
from app.config import settings
from app.scheduler.infrastructure import jobs as scheduler_jobs
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
)
from app.services import foundation_service
from tests._support.db_fixtures import (
    MOCK_ORG_ID,
    create_org_and_user,
    create_teacher_profile,
)
from tests._support.scheduler_v1 import add_lesson, add_version, seed_v1_assignment

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
LISBON = ZoneInfo("Europe/Lisbon")


async def _organization_id(db_session, clerk_org_id: str = MOCK_ORG_ID) -> int:
    value = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == clerk_org_id)
    )
    assert value is not None
    return value


async def _admin_org(db_session, suffix: str):
    org, _user = await create_org_and_user(
        db_session,
        clerk_user_id=f"admin_{suffix}",
        email=f"admin_{suffix}@test.pt",
        role="admin",
        org_name=f"Escola {suffix}",
        clerk_org_id=f"org_{suffix}",
    )
    await foundation_service.ensure_default_role_types(db_session, org.id)
    await db_session.commit()
    return org, {"Authorization": f"Bearer test_admin_{suffix}"}


async def _seed_default_roles(db_session, org_id: int) -> None:
    await foundation_service.ensure_default_role_types(db_session, org_id)
    await db_session.commit()


async def _role_type_id(db_session, org_id: int, code: str) -> int:
    value = await db_session.scalar(
        select(models.SchoolRoleType.id).where(
            models.SchoolRoleType.organization_id == org_id,
            models.SchoolRoleType.code == code,
        )
    )
    assert value is not None
    return value


async def _seed_school_year(db_session, org_id: int, marker: str):
    year = models.SchedulerSchoolYear(
        organization_id=org_id,
        label=f"2030/31-{marker[:8]}",
        start_date=date(2030, 9, 1),
        hard_end_date=date(2031, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(year)
    await db_session.flush()
    state = models.SchedulerSchoolYearState(
        organization_id=org_id,
        school_year_id=year.id,
        scheduler_state_version=0,
        lock_version=0,
    )
    db_session.add(state)
    await db_session.flush()
    return year, state


async def _first_building_id(db_session, org_id: int) -> int:
    value = await db_session.scalar(
        select(models.SchoolBuilding.id)
        .where(models.SchoolBuilding.organization_id == org_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )
    assert value is not None
    return value


def datetime_on(day: date, moment: time, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, moment, tzinfo=zone).astimezone(UTC)


async def _events(db_session, org_id: int, entity_type: str):
    return (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent)
            .where(
                models.SchedulerStateVersionEvent.organization_id == org_id,
                models.SchedulerStateVersionEvent.entity_type == entity_type,
            )
            .order_by(models.SchedulerStateVersionEvent.id)
        )
    ).all()


# ============================================================
# ROLE TYPES (W21, F3-D31)
# ============================================================


async def test_role_types_crud_protects_system_types_and_rejects_duplicates(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await _organization_id(db_session)
    await _seed_default_roles(db_session, org_id)

    listed = await async_client.get(f"{API}/role-types", headers=clerk_admin_headers)
    assert listed.status_code == 200
    rows = listed.json()
    assert [(row["name"], row["code"], row["is_system"]) for row in rows] == [
        ("Direção de turma", "DT", True),
        ("Direção de curso", "DC", True),
        ("Direção", "DIRECAO", True),
        ("Outros", "OUTROS", True),
    ]
    system_id = next(row["id"] for row in rows if row["code"] == "DT")

    created = await async_client.post(
        f"{API}/role-types",
        json={"name": "Coordenação", "sort_order": 9},
        headers=clerk_admin_headers,
    )
    assert created.status_code == 201, created.text
    custom = created.json()
    assert custom["name"] == "Coordenação"
    assert custom["code"] == "COORDENACAO"
    assert custom["is_system"] is False
    assert custom["sort_order"] == 9

    duplicate = await async_client.post(
        f"{API}/role-types",
        json={"name": "coordenacao"},
        headers=clerk_admin_headers,
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "role_type_name_taken"

    duplicate_code = await async_client.post(
        f"{API}/role-types",
        json={"name": "Outra coordenação", "code": "coordenacao"},
        headers=clerk_admin_headers,
    )
    assert duplicate_code.status_code == 409
    assert duplicate_code.json()["detail"]["code"] == "role_type_code_taken"

    renamed = await async_client.patch(
        f"{API}/role-types/{custom['id']}",
        json={"name": "Coordenação Pedagógica", "sort_order": 5},
        headers=clerk_admin_headers,
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Coordenação Pedagógica"
    assert renamed.json()["sort_order"] == 5

    fixed = await async_client.patch(
        f"{API}/role-types/{system_id}",
        json={"name": "Direção de turma (antiga)"},
        headers=clerk_admin_headers,
    )
    assert fixed.status_code == 409
    assert fixed.json()["detail"]["code"] == "role_type_fixed"
    delete_system = await async_client.delete(
        f"{API}/role-types/{system_id}", headers=clerk_admin_headers
    )
    assert delete_system.status_code == 409
    assert delete_system.json()["detail"]["code"] == "role_type_fixed"

    deleted = await async_client.delete(
        f"{API}/role-types/{custom['id']}", headers=clerk_admin_headers
    )
    assert deleted.status_code == 200, deleted.text
    after = await async_client.get(f"{API}/role-types", headers=clerk_admin_headers)
    assert all(row["id"] != custom["id"] for row in after.json())


# ============================================================
# TEACHER ROLES (W21, W19)
# ============================================================


async def test_teacher_roles_crud_persists_slots_and_records_scheduler_changes(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await _organization_id(db_session)
    await _seed_default_roles(db_session, org_id)
    _year, state = await _seed_school_year(db_session, org_id, "teacher-roles")
    teacher = await create_teacher_profile(db_session, organization_id=org_id, name="Prof. Cargos")
    building_id = await _first_building_id(db_session, org_id)
    course = models.Course(
        organization_id=org_id, name="Curso Cargos", abbreviation="CCG", director_teacher_id=None
    )
    db_session.add(course)
    await db_session.flush()
    school_class = models.Class(
        name="10CG",
        size=20,
        start_year=2030,
        end_year=2033,
        grade_level=10,
        course_id=course.id,
        building_id=building_id,
        organization_id=org_id,
    )
    slot_a = models.Timeslot(
        organization_id=org_id, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    slot_b = models.Timeslot(
        organization_id=org_id, day_of_week=0, start_time=time(10), end_time=time(11)
    )
    db_session.add_all([school_class, slot_a, slot_b])
    await db_session.commit()

    dc_type = await _role_type_id(db_session, org_id, "DC")
    custom_type_response = await async_client.post(
        f"{API}/role-types",
        json={"name": "Coordenação"},
        headers=clerk_admin_headers,
    )
    assert custom_type_response.status_code == 201, custom_type_response.text
    custom_type = custom_type_response.json()["id"]

    non_protected = await async_client.post(
        f"{API}/teachers/{teacher.id}/roles",
        json={
            "role_type_id": custom_type,
            "annual_minutes": 2400,
            "protected": False,
            "class_id": school_class.id,
            "course_id": course.id,
            "slots": [{"timeslot_id": slot_a.id, "week": 1}],
        },
        headers=clerk_admin_headers,
    )
    assert non_protected.status_code == 201, non_protected.text
    first = non_protected.json()
    assert first["protected"] is False
    assert first["slots"] == []
    assert first["role_type_name"] == "Coordenação"
    assert first["class_id"] == school_class.id
    assert first["course_id"] == course.id
    assert first["source"] == "manual"

    protected = await async_client.post(
        f"{API}/teachers/{teacher.id}/roles",
        json={
            "role_type_id": dc_type,
            "annual_minutes": 4800,
            "protected": True,
            "slots": [
                {"timeslot_id": slot_a.id, "week": 1},
                {"timeslot_id": slot_b.id, "week": 1},
            ],
        },
        headers=clerk_admin_headers,
    )
    assert protected.status_code == 201, protected.text
    second = protected.json()
    assert second["protected"] is True
    assert [(slot["timeslot_id"], slot["week"]) for slot in second["slots"]] == [
        (slot_a.id, 1),
        (slot_b.id, 1),
    ]
    assert second["role_type_name"] == "Direção de curso"

    listed = await async_client.get(
        f"{API}/teachers/{teacher.id}/roles", headers=clerk_admin_headers
    )
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [first["id"], second["id"]]
    assert listed.json()[1]["slots"][0]["timeslot_id"] == slot_a.id

    await db_session.refresh(state)
    assert state.scheduler_state_version == 2
    created_events = await _events(db_session, org_id, "TEACHER_ROLE")
    assert [event.operation for event in created_events] == [
        models.SchedulerStateChangeOperation.CREATE,
        models.SchedulerStateChangeOperation.CREATE,
    ]
    assert all(
        event.change_scope == models.SchedulerStateChangeScope.FUTURE_IMPACTING
        for event in created_events
    )

    updated = await async_client.patch(
        f"{API}/teachers/{teacher.id}/roles/{second['id']}",
        json={"protected": False, "annual_minutes": 3600, "class_id": school_class.id},
        headers=clerk_admin_headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["protected"] is False
    assert updated.json()["annual_minutes"] == 3600
    assert updated.json()["slots"] == []
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(models.TeacherRoleSlot)
            .where(models.TeacherRoleSlot.teacher_role_id == second["id"])
        )
        == 0
    )

    protected_again = await async_client.patch(
        f"{API}/teachers/{teacher.id}/roles/{second['id']}",
        json={
            "protected": True,
            "slots": [{"timeslot_id": slot_b.id, "week": 2}],
        },
        headers=clerk_admin_headers,
    )
    assert protected_again.status_code == 200, protected_again.text
    assert [(slot["timeslot_id"], slot["week"]) for slot in protected_again.json()["slots"]] == [
        (slot_b.id, 2)
    ]

    in_use = await async_client.delete(
        f"{API}/role-types/{custom_type}", headers=clerk_admin_headers
    )
    assert in_use.status_code == 409
    assert in_use.json()["detail"]["code"] == "resource_in_use"

    deleted = await async_client.delete(
        f"{API}/teachers/{teacher.id}/roles/{first['id']}", headers=clerk_admin_headers
    )
    assert deleted.status_code == 200, deleted.text
    deleted_protected = await async_client.delete(
        f"{API}/teachers/{teacher.id}/roles/{second['id']}", headers=clerk_admin_headers
    )
    assert deleted_protected.status_code == 200, deleted_protected.text
    assert (
        await async_client.get(f"{API}/teachers/{teacher.id}/roles", headers=clerk_admin_headers)
    ).json() == []
    after_roles = await async_client.delete(
        f"{API}/role-types/{custom_type}", headers=clerk_admin_headers
    )
    assert after_roles.status_code == 200, after_roles.text

    await db_session.refresh(state)
    events = await _events(db_session, org_id, "TEACHER_ROLE")
    assert [event.operation for event in events] == [
        models.SchedulerStateChangeOperation.CREATE,
        models.SchedulerStateChangeOperation.CREATE,
        models.SchedulerStateChangeOperation.UPDATE,
        models.SchedulerStateChangeOperation.UPDATE,
        models.SchedulerStateChangeOperation.DELETE,
        models.SchedulerStateChangeOperation.DELETE,
    ]
    assert all(
        event.change_scope == models.SchedulerStateChangeScope.FUTURE_IMPACTING for event in events
    )
    assert state.scheduler_state_version == 6


async def test_teacher_role_week_projection_uses_protected_slots_meetings_and_cargos_first(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="roles_week_admin", clerk_org_id="roles_week_org"
    )
    await foundation_service.ensure_default_role_types(db_session, seed.organization.id)
    headers = {"Authorization": "Bearer test_roles_week_admin"}
    teacher_id = seed.assignment.teacher_id
    dt_type = await _role_type_id(db_session, seed.organization.id, "DT")
    dc_type = await _role_type_id(db_session, seed.organization.id, "DC")
    week_start = date(2026, 9, 7)  # Monday; no alternation means week 1
    lesson_date = date(2026, 9, 7)

    timeslots = {
        "mon_cargos": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=0,
            start_time=time(9),
            end_time=time(10),
        ),
        "mon_lesson": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=0,
            start_time=time(10),
            end_time=time(11),
        ),
        "mon_aulas": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=0,
            start_time=time(11),
            end_time=time(12),
        ),
        "tue_cargos": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=1,
            start_time=time(9),
            end_time=time(10),
        ),
        "tue_adicionais": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=1,
            start_time=time(10),
            end_time=time(11),
        ),
        "wed_blank": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=2,
            start_time=time(9),
            end_time=time(10),
        ),
        "thu_protected": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=3,
            start_time=time(9),
            end_time=time(10),
        ),
        "tue_meeting": models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=1,
            start_time=time(11),
            end_time=time(12),
        ),
    }
    db_session.add_all(timeslots.values())
    await db_session.flush()
    db_session.add_all(
        [
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=timeslots["mon_cargos"].id,
                week=1,
                score=3,
            ),
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=timeslots["mon_lesson"].id,
                week=1,
                score=3,
            ),
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=timeslots["mon_aulas"].id,
                week=1,
                score=2,
            ),
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=timeslots["tue_cargos"].id,
                week=1,
                score=3,
            ),
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=timeslots["tue_adicionais"].id,
                week=1,
                score=0,
            ),
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=timeslots["thu_protected"].id,
                week=1,
                score=3,
            ),
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=timeslots["tue_meeting"].id,
                week=1,
                score=3,
            ),
        ]
    )
    teacher = await db_session.get(models.Teacher, teacher_id)
    teacher.availability_submitted = True
    db_session.add(
        models.TeacherRole(
            organization_id=seed.organization.id,
            teacher_id=teacher_id,
            role_type_id=dt_type,
            annual_minutes=7200,  # 180 minutes per week with 40 role weeks.
            protected=False,
        )
    )
    protected_role = models.TeacherRole(
        organization_id=seed.organization.id,
        teacher_id=teacher_id,
        role_type_id=dc_type,
        annual_minutes=4800,
        protected=True,
    )
    db_session.add(protected_role)
    await db_session.flush()
    db_session.add(
        models.TeacherRoleSlot(
            organization_id=seed.organization.id,
            teacher_role_id=protected_role.id,
            timeslot_id=timeslots["thu_protected"].id,
            week=1,
        )
    )
    meeting = models.SchoolMeeting(
        organization_id=seed.organization.id,
        title="Reunião de departamento",
        date=date(2026, 9, 8),
        start_time=time(11),
        end_time=time(12),
        role_type_id=dc_type,
        participant_mode="LISTED",
    )
    db_session.add(meeting)
    await db_session.flush()
    db_session.add(
        models.SchoolMeetingTeacher(
            organization_id=seed.organization.id,
            meeting_id=meeting.id,
            teacher_id=teacher_id,
        )
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    lesson_start = datetime_on(lesson_date, time(10), LISBON)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="week-projection-lesson",
        school_date=lesson_date,
        start=lesson_start,
        end=lesson_start + timedelta(hours=1),
    )
    await db_session.commit()

    response = await async_client.get(
        f"{API}/teachers/{teacher_id}/roles/week",
        params={"week_start": week_start.isoformat()},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["teacher_id"] == teacher_id
    assert data["week_start"] == week_start.isoformat()
    assert data["week"] == 1

    entries = data["entries"]
    protected_entries = [entry for entry in entries if entry["kind"] == "protected_role"]
    meeting_entries = [entry for entry in entries if entry["kind"] == "meeting"]
    role_entries = [entry for entry in entries if entry["kind"] == "role"]

    assert [(entry["timeslot_id"], entry["week"]) for entry in protected_entries] == [
        (timeslots["thu_protected"].id, 1)
    ]
    assert protected_entries[0]["role_type_name"] == "Direção de curso"

    assert [
        (entry["meeting_id"], entry["date"], entry["start_time"], entry["end_time"])
        for entry in meeting_entries
    ] == [(meeting.id, "2026-09-08", "11:00", "12:00")]
    assert meeting_entries[0]["title"] == "Reunião de departamento"

    placed = [entry["timeslot_id"] for entry in role_entries]
    assert placed == [
        timeslots["mon_cargos"].id,
        timeslots["tue_cargos"].id,
        timeslots["mon_aulas"].id,
    ]
    assert timeslots["mon_lesson"].id not in placed  # occupied by the published lesson
    assert timeslots["wed_blank"].id not in placed  # blank cell is not free
    assert timeslots["tue_meeting"].id not in placed  # meeting occupies the cell
    assert timeslots["thu_protected"].id not in placed  # protected role occupies the cell
    assert all(entry["role_type_name"] == "Direção de turma" for entry in role_entries)
    assert sum(entry["minutes"] for entry in role_entries) == 180


async def test_teacher_role_week_projection_never_double_books_overlapping_multi_building_grids(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="roles_overlap_admin", clerk_org_id="roles_overlap_org"
    )
    await foundation_service.ensure_default_role_types(db_session, seed.organization.id)
    headers = {"Authorization": "Bearer test_roles_overlap_admin"}
    teacher_id = seed.assignment.teacher_id
    dt_type = await _role_type_id(db_session, seed.organization.id, "DT")
    dc_type = await _role_type_id(db_session, seed.organization.id, "DC")
    outros_type = await _role_type_id(db_session, seed.organization.id, "OUTROS")
    week_start = date(2026, 9, 7)  # Monday
    requested_week_start = date(2026, 9, 9)  # Wednesday normalises to the Monday

    first_building = await db_session.scalar(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == seed.organization.id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )
    assert first_building is not None
    second_building = models.SchoolBuilding(
        organization_id=seed.organization.id,
        name="Polo",
        code="PL",
        has_own_grid=True,
        sort_order=1,
    )
    db_session.add(second_building)
    await db_session.flush()
    first_version = models.GridVersion(
        organization_id=seed.organization.id,
        building_id=first_building.id,
        effective_date=date(2026, 9, 1),
        state=models.GridVersionState.ACTIVE,
    )
    second_version = models.GridVersion(
        organization_id=seed.organization.id,
        building_id=second_building.id,
        effective_date=date(2026, 9, 1),
        state=models.GridVersionState.ACTIVE,
    )
    db_session.add_all([first_version, second_version])
    await db_session.flush()
    slot_a = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=0,
        start_time=time(10),
        end_time=time(10, 50),
        grid_version_id=first_version.id,
    )
    slot_b = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=0,
        start_time=time(10),
        end_time=time(11),
        grid_version_id=second_version.id,
    )
    slot_c = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=0,
        start_time=time(11),
        end_time=time(12),
        grid_version_id=second_version.id,
    )
    slot_d = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=0,
        start_time=time(11, 30),
        end_time=time(12, 30),
        grid_version_id=second_version.id,
    )
    slot_e = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=0,
        start_time=time(12, 30),
        end_time=time(13, 30),
        grid_version_id=second_version.id,
    )
    db_session.add_all([slot_a, slot_b, slot_c, slot_d, slot_e])
    await db_session.flush()
    db_session.add_all(
        [
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=slot.id,
                week=1,
                score=3,
            )
            for slot in (slot_a, slot_b, slot_c, slot_d, slot_e)
        ]
    )
    teacher = await db_session.get(models.Teacher, teacher_id)
    teacher.availability_submitted = True
    protected_role = models.TeacherRole(
        organization_id=seed.organization.id,
        teacher_id=teacher_id,
        role_type_id=dc_type,
        annual_minutes=4800,
        protected=True,
    )
    db_session.add(protected_role)
    await db_session.flush()
    db_session.add(
        models.TeacherRoleSlot(
            organization_id=seed.organization.id,
            teacher_role_id=protected_role.id,
            timeslot_id=slot_a.id,
            week=1,
        )
    )
    db_session.add_all(
        [
            models.TeacherRole(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                role_type_id=dt_type,
                annual_minutes=2400,  # 60 weekly minutes
                protected=False,
            ),
            models.TeacherRole(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                role_type_id=outros_type,
                annual_minutes=2400,  # 60 weekly minutes
                protected=False,
            ),
        ]
    )
    await db_session.commit()

    response = await async_client.get(
        f"{API}/teachers/{teacher_id}/roles/week",
        params={"week_start": requested_week_start.isoformat()},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["week_start"] == week_start.isoformat()
    entries = data["entries"]
    protected = [entry for entry in entries if entry["kind"] == "protected_role"]
    roles = [entry for entry in entries if entry["kind"] == "role"]
    assert [entry["timeslot_id"] for entry in protected] == [slot_a.id]
    # B overlaps the protected 10:00-10:50 slot; D overlaps the 11:00-12:00 role.
    assert [entry["timeslot_id"] for entry in roles] == [slot_c.id, slot_e.id]
    assert all(entry["minutes"] == 60 for entry in roles)


async def test_teacher_role_week_deducts_matching_meeting_minutes_without_double_counting(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="roles_meeting_admin", clerk_org_id="roles_meeting_org"
    )
    await foundation_service.ensure_default_role_types(db_session, seed.organization.id)
    headers = {"Authorization": "Bearer test_roles_meeting_admin"}
    teacher_id = seed.assignment.teacher_id
    dt_type = await _role_type_id(db_session, seed.organization.id, "DT")
    week_start = date(2026, 9, 7)
    slots = [
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=0,
            start_time=time(9),
            end_time=time(10),
        ),
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=0,
            start_time=time(10),
            end_time=time(11),
        ),
    ]
    db_session.add_all(slots)
    await db_session.flush()
    db_session.add_all(
        [
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                timeslot_id=slot.id,
                week=1,
                score=3,
            )
            for slot in slots
        ]
    )
    teacher = await db_session.get(models.Teacher, teacher_id)
    teacher.availability_submitted = True
    db_session.add_all(
        [
            models.TeacherRole(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                role_type_id=dt_type,
                annual_minutes=2400,  # 60 weekly minutes
                protected=False,
            ),
            models.TeacherRole(
                organization_id=seed.organization.id,
                teacher_id=teacher_id,
                role_type_id=dt_type,
                annual_minutes=2400,  # 60 weekly minutes
                protected=False,
            ),
        ]
    )
    meeting = models.SchoolMeeting(
        organization_id=seed.organization.id,
        title="Reunião DT",
        date=date(2026, 9, 8),
        start_time=time(9),
        end_time=time(10),
        role_type_id=dt_type,
        participant_mode="LISTED",
    )
    db_session.add(meeting)
    await db_session.flush()
    db_session.add(
        models.SchoolMeetingTeacher(
            organization_id=seed.organization.id,
            meeting_id=meeting.id,
            teacher_id=teacher_id,
        )
    )
    await db_session.commit()

    response = await async_client.get(
        f"{API}/teachers/{teacher_id}/roles/week",
        params={"week_start": week_start.isoformat()},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    entries = response.json()["entries"]
    meetings = [entry for entry in entries if entry["kind"] == "meeting"]
    roles = [entry for entry in entries if entry["kind"] == "role"]
    assert [(entry["meeting_id"], entry["role_type_id"]) for entry in meetings] == [
        (meeting.id, dt_type)
    ]
    # Two 60-minute DT roles share one 60-minute DT meeting: 120 - 60 = 60 total.
    assert [entry["minutes"] for entry in roles] == [60]
    assert sum(entry["minutes"] for entry in roles) == 60


# ============================================================
# ROLE SETTINGS (W19, F3-D32, F3-D33)
# ============================================================


async def test_role_settings_update_validates_and_records_future_impacting_change(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await _organization_id(db_session)
    _year, state = await _seed_school_year(db_session, org_id, "role-settings")
    await db_session.commit()

    read = await async_client.get(f"{API}/role-settings", headers=clerk_admin_headers)
    assert read.status_code == 200
    assert (read.json()["role_weeks_per_year"], read.json()["role_margin_percent"]) == (40, 50)

    updated = await async_client.put(
        f"{API}/role-settings",
        json={"role_weeks_per_year": 36, "role_margin_percent": 25},
        headers=clerk_admin_headers,
    )
    assert updated.status_code == 200, updated.text
    assert (updated.json()["role_weeks_per_year"], updated.json()["role_margin_percent"]) == (
        36,
        25,
    )
    await db_session.refresh(state)
    assert state.scheduler_state_version == 1
    events = await _events(db_session, org_id, "ROLE_SETTINGS")
    assert len(events) == 1
    assert events[0].change_scope == models.SchedulerStateChangeScope.FUTURE_IMPACTING
    assert events[0].after_metadata_json == {"role_weeks_per_year": 36, "role_margin_percent": 25}

    for payload in (
        {"role_weeks_per_year": 0},
        {"role_margin_percent": 101},
        {"role_margin_percent": -1},
    ):
        invalid = await async_client.put(
            f"{API}/role-settings", json=payload, headers=clerk_admin_headers
        )
        assert invalid.status_code == 422, payload


# ============================================================
# MEETINGS (W23, F3-R15, I03)
# ============================================================


async def _add_teacher_lesson(
    db_session, seed, version, *, teacher_id: int, day: date, key: str, hour: int = 10
):
    school_class = models.Class(
        name=f"T-{key}",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    db_session.add(school_class)
    await db_session.flush()
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=school_class.id,
        subject_id=seed.subject.id,
        teacher_id=teacher_id,
    )
    db_session.add(assignment)
    await db_session.flush()
    start = datetime_on(day, time(hour), LISBON)
    return await add_lesson(
        db_session,
        seed,
        version,
        stable_key=key,
        school_date=day,
        start=start,
        end=start + timedelta(hours=1),
        assignment_id=assignment.id,
    )


async def _group_class(db_session, seed, name: str) -> models.Class:
    school_class = models.Class(
        name=name,
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    db_session.add(school_class)
    await db_session.flush()
    return school_class


async def _add_group_lesson(
    db_session,
    seed,
    version,
    *,
    teacher_id: int,
    group_name: str,
    classes: list[models.Class],
    day: date,
    start: datetime,
    end: datetime,
    key: str,
) -> SchedulerGroupLessonV1:
    room = models.Room(
        name=f"Sala {group_name}",
        capacity=30,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(room)
    await db_session.flush()
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name=group_name,
        teacher_id=teacher_id,
        room_id=room.id,
        weekly_minutes=60,
        lessons_per_day=1,
        starts_on=day,
        ends_on=day,
        class_count=len(classes),
        classes=[
            models.StudentGroupClass(
                organization_id=seed.organization.id,
                class_id=school_class.id,
                student_count=5,
                linked=False,
            )
            for school_class in classes
        ],
    )
    db_session.add(group)
    await db_session.flush()
    row = SchedulerGroupLessonV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        version_id=version.id,
        group_id=group.id,
        stable_key=key,
        teacher_id=teacher_id,
        room_id=room.id,
        starts_at=start,
        ends_at=end,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def test_meeting_all_except_resolves_participants_and_requires_confirmation(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="meeting_admin", clerk_org_id="meeting_org"
    )
    headers = {"Authorization": "Bearer test_meeting_admin"}
    today = date.today()
    future_date = today + timedelta(days=30)
    past_date = today - timedelta(days=30)

    for weekday in {future_date.weekday(), past_date.weekday()}:
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=weekday,
                start_time=time(10),
                end_time=time(11),
            )
        )
    await db_session.flush()

    seed_teacher = seed.assignment.teacher_id
    participant_other = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Participante"
    )
    excluded = [
        await create_teacher_profile(
            db_session, organization_id=seed.organization.id, name=f"Prof. Excluído {index}"
        )
        for index in range(3)
    ]
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED

    participant_lessons = [
        await _add_teacher_lesson(
            db_session,
            seed,
            version,
            teacher_id=seed_teacher,
            day=future_date,
            key="meeting-participant-a",
        ),
        await _add_teacher_lesson(
            db_session,
            seed,
            version,
            teacher_id=participant_other.id,
            day=future_date,
            key="meeting-participant-b",
        ),
    ]
    excluded_lessons = [
        await _add_teacher_lesson(
            db_session,
            seed,
            version,
            teacher_id=teacher.id,
            day=future_date,
            key=f"meeting-excluded-{teacher.id}",
        )
        for teacher in excluded
    ]
    past_lesson = await _add_teacher_lesson(
        db_session,
        seed,
        version,
        teacher_id=seed_teacher,
        day=past_date,
        key="meeting-past",
    )
    await db_session.commit()

    excluded_ids = [teacher.id for teacher in excluded]
    payload = {
        "title": "Reunião geral",
        "date": future_date.isoformat(),
        "start_time": "10:00",
        "end_time": "11:00",
        "participant_mode": "ALL_EXCEPT",
        "teacher_ids": excluded_ids,
    }
    preview = await async_client.post(
        f"{API}/meetings/preview",
        json={"operation": "create", **payload},
        headers=headers,
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["requires_confirmation"] is True
    assert preview_data["confirmation_fingerprint"]
    assert sorted(preview_data["participant_teacher_ids"]) == sorted(
        [seed_teacher, participant_other.id]
    )
    assert sorted(row["lesson_id"] for row in preview_data["affected_lessons"]) == sorted(
        lesson.id for lesson in participant_lessons
    )

    unconfirmed = await async_client.post(f"{API}/meetings", json=payload, headers=headers)
    assert unconfirmed.status_code == 409
    assert unconfirmed.json()["detail"]["code"] == "MEETING_CONFIRMATION_REQUIRED"

    created = await async_client.post(
        f"{API}/meetings",
        json={**payload, "confirmation_fingerprint": preview_data["confirmation_fingerprint"]},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    meeting = created.json()
    assert meeting["participant_mode"] == "ALL_EXCEPT"
    assert sorted(meeting["teacher_ids"]) == sorted(excluded_ids)
    assert sorted(meeting["participant_teacher_ids"]) == sorted(
        [seed_teacher, participant_other.id]
    )

    logs = {
        log.lesson_id: log
        for log in (
            await db_session.scalars(
                select(SchedulerLessonLogV1).where(
                    SchedulerLessonLogV1.organization_id == seed.organization.id
                )
            )
        ).all()
    }
    for lesson in participant_lessons:
        assert lesson.id in logs
        assert logs[lesson.id].decision == "GAP"
        assert logs[lesson.id].withdrawn_at is not None
    for lesson in excluded_lessons:
        assert lesson.id not in logs
    assert past_lesson.id not in logs

    await db_session.refresh(seed.state)
    events = await _events(db_session, seed.organization.id, "MEETING")
    assert len(events) == 1
    assert events[0].change_scope == models.SchedulerStateChangeScope.FUTURE_IMPACTING
    assert events[0].operation == models.SchedulerStateChangeOperation.CREATE

    past_preview = await async_client.post(
        f"{API}/meetings/preview",
        json={
            "operation": "create",
            "title": "Reunião passada",
            "date": past_date.isoformat(),
            "start_time": "10:00",
            "end_time": "11:00",
            "participant_mode": "LISTED",
            "teacher_ids": [seed_teacher],
        },
        headers=headers,
    )
    assert past_preview.status_code == 200, past_preview.text
    assert past_preview.json()["requires_confirmation"] is False
    assert past_preview.json()["affected_lessons"] == []
    past_meeting = await async_client.post(
        f"{API}/meetings",
        json={
            "title": "Reunião passada",
            "date": past_date.isoformat(),
            "start_time": "10:00",
            "end_time": "11:00",
            "participant_mode": "LISTED",
            "teacher_ids": [seed_teacher],
        },
        headers=headers,
    )
    assert past_meeting.status_code == 201, past_meeting.text

    past_log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(
            SchedulerLessonLogV1.organization_id == seed.organization.id,
            SchedulerLessonLogV1.lesson_id == past_lesson.id,
        )
    )
    assert past_log is None
    stored_past = await db_session.scalar(
        select(SchedulerLessonV1).where(SchedulerLessonV1.id == past_lesson.id)
    )
    assert stored_past is not None

    patched = await async_client.patch(
        f"{API}/meetings/{meeting['id']}",
        json={"title": "Reunião geral atualizada"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "Reunião geral atualizada"

    listed = await async_client.get(
        f"{API}/meetings",
        params={"date_from": future_date.isoformat(), "date_to": future_date.isoformat()},
        headers=headers,
    )
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [meeting["id"]]

    deleted = await async_client.delete(f"{API}/meetings/{meeting['id']}", headers=headers)
    assert deleted.status_code == 200, deleted.text
    events = await _events(db_session, seed.organization.id, "MEETING")
    assert [event.operation for event in events] == [
        models.SchedulerStateChangeOperation.CREATE,
        models.SchedulerStateChangeOperation.CREATE,
        models.SchedulerStateChangeOperation.UPDATE,
        models.SchedulerStateChangeOperation.DELETE,
    ]


async def test_meeting_time_validation_returns_422(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    invalid_time = await async_client.post(
        f"{API}/meetings",
        json={
            "title": "Hora trocada",
            "date": (date.today() + timedelta(days=10)).isoformat(),
            "start_time": "11:00",
            "end_time": "10:00",
            "participant_mode": "ALL",
        },
        headers=clerk_admin_headers,
    )
    assert invalid_time.status_code == 422
    invalid_mode = await async_client.post(
        f"{API}/meetings",
        json={
            "title": "Modo inválido",
            "date": (date.today() + timedelta(days=10)).isoformat(),
            "start_time": "10:00",
            "end_time": "11:00",
            "participant_mode": "SOME",
        },
        headers=clerk_admin_headers,
    )
    assert invalid_mode.status_code == 422


async def test_meeting_today_keeps_started_lesson_and_affects_future_lesson(
    async_client: AsyncClient, db_session, monkeypatch
):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="meeting_today_admin", clerk_org_id="meeting_today_org"
    )
    headers = {"Authorization": "Bearer test_meeting_today_admin"}
    today = datetime.now(LISBON).date()
    noon = datetime.combine(today, time(12), tzinfo=LISBON).astimezone(UTC)
    monkeypatch.setattr(scheduler_jobs, "scheduler_now", lambda: noon)
    for hour, end_hour in ((9, 10), (14, 15)):
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=today.weekday(),
                start_time=time(hour),
                end_time=time(end_hour),
            )
        )
    await db_session.flush()
    seed_teacher = seed.assignment.teacher_id
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    started = await _add_teacher_lesson(
        db_session,
        seed,
        version,
        teacher_id=seed_teacher,
        day=today,
        key="today-started",
        hour=9,
    )
    future = await _add_teacher_lesson(
        db_session,
        seed,
        version,
        teacher_id=seed_teacher,
        day=today,
        key="today-future",
        hour=14,
    )
    org_id = seed.organization.id
    started_id = started.id
    future_id = future.id
    await db_session.commit()

    payload = {
        "title": "Reunião de hoje",
        "date": today.isoformat(),
        "start_time": "08:00",
        "end_time": "18:00",
        "participant_mode": "LISTED",
        "teacher_ids": [seed_teacher],
    }
    preview = await async_client.post(
        f"{API}/meetings/preview", json={"operation": "create", **payload}, headers=headers
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["requires_confirmation"] is True
    assert [row["lesson_id"] for row in preview_data["affected_lessons"]] == [future_id]

    created = await async_client.post(
        f"{API}/meetings",
        json={**payload, "confirmation_fingerprint": preview_data["confirmation_fingerprint"]},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    db_session.expire_all()
    started_log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(
            SchedulerLessonLogV1.organization_id == org_id,
            SchedulerLessonLogV1.lesson_id == started_id,
        )
    )
    assert started_log is None or started_log.decision != "GAP"
    assert started_log is None or started_log.withdrawn_at is None
    future_log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(
            SchedulerLessonLogV1.organization_id == org_id,
            SchedulerLessonLogV1.lesson_id == future_id,
        )
    )
    assert future_log is not None
    assert future_log.decision == "GAP"
    assert future_log.withdrawn_at is not None


async def test_meeting_preview_lists_group_lesson_at_the_same_hour(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="meeting_group_admin", clerk_org_id="meeting_group_org"
    )
    headers = {"Authorization": "Bearer test_meeting_group_admin"}
    future_date = date.today() + timedelta(days=30)
    group_teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Grupo"
    )
    first_class = await _group_class(db_session, seed, "10.º A")
    second_class = await _group_class(db_session, seed, "10.º B")
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    start = datetime_on(future_date, time(10), LISBON)
    group_lesson = await _add_group_lesson(
        db_session,
        seed,
        version,
        teacher_id=group_teacher.id,
        group_name="Nível secreto",
        classes=[second_class, first_class],
        day=future_date,
        start=start,
        end=start + timedelta(minutes=50),
        key="meeting-group-impact",
    )
    await db_session.commit()

    payload = {
        "title": "Reunião com grupo",
        "date": future_date.isoformat(),
        "start_time": "10:00",
        "end_time": "11:00",
        "participant_mode": "LISTED",
        "teacher_ids": [group_teacher.id],
    }
    expected_group_lesson = {
        "group_id": group_lesson.group_id,
        "group_name": "Nível secreto",
        "class_names": ["10.º A", "10.º B"],
        "teacher_name": "Prof. Grupo",
        "date": future_date.isoformat(),
        "start_time": "10:00:00",
        "end_time": "10:50:00",
    }
    preview = await async_client.post(
        f"{API}/meetings/preview", json={"operation": "create", **payload}, headers=headers
    )
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["requires_confirmation"] is False
    assert data["confirmation_fingerprint"] is None
    assert data["affected_lessons"] == []
    assert data["affected_group_lessons"] == [expected_group_lesson]
    assert data["message"] == (
        "A reunião coincide com 1 aula(s) de grupo, que continuam no horário."
    )

    created = await async_client.post(f"{API}/meetings", json=payload, headers=headers)
    assert created.status_code == 201, created.text
    meeting_id = created.json()["id"]
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(SchedulerGroupLessonV1)
            .where(SchedulerGroupLessonV1.organization_id == seed.organization.id)
        )
        == 1
    )

    updated_preview = await async_client.post(
        f"{API}/meetings/preview",
        json={"operation": "update", "meeting_id": meeting_id, **payload},
        headers=headers,
    )
    assert updated_preview.status_code == 200, updated_preview.text
    assert updated_preview.json()["affected_group_lessons"] == [expected_group_lesson]
    assert updated_preview.json()["requires_confirmation"] is False

    deleted_preview = await async_client.post(
        f"{API}/meetings/preview",
        json={"operation": "delete", "meeting_id": meeting_id},
        headers=headers,
    )
    assert deleted_preview.status_code == 200, deleted_preview.text
    assert deleted_preview.json()["affected_group_lessons"] == []


async def test_meeting_preview_omits_group_lessons_outside_the_impact(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id="meeting_group_filter_admin",
        clerk_org_id="meeting_group_filter_org",
    )
    headers = {"Authorization": "Bearer test_meeting_group_filter_admin"}
    future_date = date.today() + timedelta(days=30)
    group_teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Grupo Filtro"
    )
    other_teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Fora"
    )
    school_class = await _group_class(db_session, seed, "10.º F")
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    matching_start = datetime_on(future_date, time(10), LISBON)
    matching = await _add_group_lesson(
        db_session,
        seed,
        version,
        teacher_id=group_teacher.id,
        group_name="Nível presente",
        classes=[school_class],
        day=future_date,
        start=matching_start,
        end=matching_start + timedelta(minutes=50),
        key="filter-matching",
    )
    await _add_group_lesson(
        db_session,
        seed,
        version,
        teacher_id=other_teacher.id,
        group_name="Nível de outro professor",
        classes=[school_class],
        day=future_date,
        start=matching_start,
        end=matching_start + timedelta(minutes=50),
        key="filter-other-teacher",
    )
    edge_start = datetime_on(future_date, time(9), LISBON)
    await _add_group_lesson(
        db_session,
        seed,
        version,
        teacher_id=group_teacher.id,
        group_name="Nível encostado",
        classes=[school_class],
        day=future_date,
        start=edge_start,
        end=edge_start + timedelta(hours=1),
        key="filter-edge",
    )
    superseded = await add_version(db_session, seed, status="SUPERSEDED", digest="b" * 64)
    await _add_group_lesson(
        db_session,
        seed,
        superseded,
        teacher_id=group_teacher.id,
        group_name="Nível antigo",
        classes=[school_class],
        day=future_date,
        start=matching_start,
        end=matching_start + timedelta(minutes=50),
        key="filter-superseded",
    )

    other_seed = await seed_v1_assignment(
        db_session,
        clerk_user_id="meeting_group_foreign_admin",
        clerk_org_id="meeting_group_foreign_org",
        label="2026/27-foreign",
    )
    other_group_teacher = await create_teacher_profile(
        db_session, organization_id=other_seed.organization.id, name="Prof. Grupo Estrangeiro"
    )
    other_class = await _group_class(db_session, other_seed, "10.º X")
    other_version = await add_version(db_session, other_seed, status="ACTIVE")
    other_seed.state.active_schedule_version_id = str(other_version.id)
    other_seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await _add_group_lesson(
        db_session,
        other_seed,
        other_version,
        teacher_id=other_group_teacher.id,
        group_name="Nível estrangeiro",
        classes=[other_class],
        day=future_date,
        start=matching_start,
        end=matching_start + timedelta(minutes=50),
        key="filter-foreign",
    )
    await db_session.commit()

    preview = await async_client.post(
        f"{API}/meetings/preview",
        json={
            "operation": "create",
            "title": "Reunião filtrada",
            "date": future_date.isoformat(),
            "start_time": "10:00",
            "end_time": "11:00",
            "participant_mode": "LISTED",
            "teacher_ids": [group_teacher.id],
        },
        headers=headers,
    )
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert [row["group_id"] for row in data["affected_group_lessons"]] == [matching.group_id]
    assert [row["group_name"] for row in data["affected_group_lessons"]] == ["Nível presente"]
    assert data["requires_confirmation"] is False
    assert data["confirmation_fingerprint"] is None


async def test_meeting_group_lesson_does_not_change_the_class_lesson_fingerprint(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id="meeting_group_fp_admin",
        clerk_org_id="meeting_group_fp_org",
    )
    headers = {"Authorization": "Bearer test_meeting_group_fp_admin"}
    future_date = date.today() + timedelta(days=30)
    group_teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Grupo Fingerprint"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    class_lesson = await _add_teacher_lesson(
        db_session,
        seed,
        version,
        teacher_id=group_teacher.id,
        day=future_date,
        key="group-fp-class",
    )
    await db_session.commit()

    payload = {
        "operation": "create",
        "title": "Reunião fingerPrint",
        "date": future_date.isoformat(),
        "start_time": "10:00",
        "end_time": "11:00",
        "participant_mode": "LISTED",
        "teacher_ids": [group_teacher.id],
    }
    before = await async_client.post(f"{API}/meetings/preview", json=payload, headers=headers)
    assert before.status_code == 200, before.text
    before_data = before.json()
    assert before_data["requires_confirmation"] is True
    assert before_data["affected_group_lessons"] == []
    assert [row["lesson_id"] for row in before_data["affected_lessons"]] == [class_lesson.id]
    class_message = (
        "1 aula(s) serão retiradas do horário ativo. "
        "As aulas já dadas e os registos existentes são preservados."
    )
    assert before_data["message"] == class_message
    fingerprint = before_data["confirmation_fingerprint"]
    assert fingerprint

    school_class = await _group_class(db_session, seed, "10.º G")
    start = datetime_on(future_date, time(10), LISBON)
    await _add_group_lesson(
        db_session,
        seed,
        version,
        teacher_id=group_teacher.id,
        group_name="Nível simultâneo",
        classes=[school_class],
        day=future_date,
        start=start,
        end=start + timedelta(minutes=50),
        key="group-fp-group",
    )
    await db_session.commit()

    after = await async_client.post(f"{API}/meetings/preview", json=payload, headers=headers)
    assert after.status_code == 200, after.text
    after_data = after.json()
    assert after_data["requires_confirmation"] is True
    assert after_data["confirmation_fingerprint"] == fingerprint
    assert [row["lesson_id"] for row in after_data["affected_lessons"]] == [class_lesson.id]
    assert len(after_data["affected_group_lessons"]) == 1
    assert after_data["message"] == (
        f"{class_message} "
        "A reunião coincide com 1 aula(s) de grupo, que continuam no horário."
    )


async def test_meeting_affects_active_substitute_block_of_participating_teacher(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="meeting_block_admin", clerk_org_id="meeting_block_org"
    )
    headers = {"Authorization": "Bearer test_meeting_block_admin"}
    future_date = date.today() + timedelta(days=30)
    timeslot = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=future_date.weekday(),
        start_time=time(10),
        end_time=time(11),
    )
    db_session.add(timeslot)
    await db_session.flush()
    substitute = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Substituto"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    start = datetime_on(future_date, time(10), LISBON)
    original = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="block-original",
        school_date=future_date,
        start=start,
        end=start + timedelta(hours=1),
    )
    substitute_assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=seed.subject.id,
        teacher_id=substitute.id,
    )
    db_session.add(substitute_assignment)
    await db_session.flush()
    now = datetime.now(UTC)
    source_log = SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=original.id,
        status="OCCURRENCE",
        decision="SUBSTITUTED",
        decided_at=now,
        decided_by_membership_id=seed.membership.id,
        logged_by_membership_id=seed.membership.id,
        logged_at=now,
        revision=1,
        notes="Substituição planeada",
        created_at=now,
        updated_at=now,
    )
    db_session.add(source_log)
    await db_session.flush()
    block = models.OperationalScheduleBlock(
        organization_id=seed.organization.id,
        source_occurrence_revision=1,
        origin_kind=models.OperationalBlockOrigin.V1,
        source_v1_lesson_log_id=source_log.id,
        substitute_curricular_assignment_id=substitute_assignment.id,
        date=future_date,
        timeslot_id=timeslot.id,
        room_id=seed.room.id,
        class_id=seed.class_.id,
        teacher_id=substitute.id,
        subject_id=seed.subject.id,
        module_id=seed.module.id,
        status=models.OperationalBlockStatus.ACTIVE,
        execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        created_by_membership_id=seed.membership.id,
        created_at=now,
    )
    db_session.add(block)
    await db_session.flush()
    original_id = original.id
    block_id = block.id
    source_log_id = source_log.id
    await db_session.commit()

    payload = {
        "title": "Reunião do substituto",
        "date": future_date.isoformat(),
        "start_time": "10:00",
        "end_time": "11:00",
        "participant_mode": "LISTED",
        "teacher_ids": [substitute.id],
    }
    preview = await async_client.post(
        f"{API}/meetings/preview", json={"operation": "create", **payload}, headers=headers
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["requires_confirmation"] is True
    assert [row["lesson_id"] for row in preview_data["affected_lessons"]] == [original_id]

    created = await async_client.post(
        f"{API}/meetings",
        json={**payload, "confirmation_fingerprint": preview_data["confirmation_fingerprint"]},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    db_session.expire_all()
    stored_block = await db_session.get(models.OperationalScheduleBlock, block_id)
    assert stored_block.status == models.OperationalBlockStatus.CANCELLED
    assert stored_block.execution_status == models.OperationalBlockExecutionStatus.CANCELLED
    stored_log = await db_session.get(SchedulerLessonLogV1, source_log_id)
    assert stored_log.decision == "GAP"
    assert stored_log.withdrawn_at is not None


async def _seed_active_substitution(db_session, *, suffix: str) -> dict:
    seed = await seed_v1_assignment(
        db_session, clerk_user_id=f"{suffix}_admin", clerk_org_id=f"{suffix}_org"
    )
    headers = {"Authorization": f"Bearer test_{suffix}_admin"}
    future_date = date.today() + timedelta(days=30)
    timeslot = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=future_date.weekday(),
        start_time=time(10),
        end_time=time(11),
    )
    db_session.add(timeslot)
    await db_session.flush()
    substitute = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name=f"Prof. Substituto {suffix}"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    start = datetime_on(future_date, time(10), LISBON)
    original = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=f"{suffix}-original",
        school_date=future_date,
        start=start,
        end=start + timedelta(hours=1),
    )
    substitute_assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=seed.subject.id,
        teacher_id=substitute.id,
    )
    db_session.add(substitute_assignment)
    await db_session.flush()
    now = datetime.now(UTC)
    source_log = SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=original.id,
        status="OCCURRENCE",
        decision="SUBSTITUTED",
        decided_at=now,
        decided_by_membership_id=seed.membership.id,
        logged_by_membership_id=seed.membership.id,
        logged_at=now,
        revision=1,
        notes="Substituição planeada",
        created_at=now,
        updated_at=now,
    )
    db_session.add(source_log)
    await db_session.flush()
    block = models.OperationalScheduleBlock(
        organization_id=seed.organization.id,
        source_occurrence_revision=1,
        origin_kind=models.OperationalBlockOrigin.V1,
        source_v1_lesson_log_id=source_log.id,
        substitute_curricular_assignment_id=substitute_assignment.id,
        date=future_date,
        timeslot_id=timeslot.id,
        room_id=seed.room.id,
        class_id=seed.class_.id,
        teacher_id=substitute.id,
        subject_id=seed.subject.id,
        module_id=seed.module.id,
        status=models.OperationalBlockStatus.ACTIVE,
        execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        created_by_membership_id=seed.membership.id,
        created_at=now,
    )
    db_session.add(block)
    await db_session.flush()
    data = {
        "headers": headers,
        "original_teacher_id": seed.assignment.teacher_id,
        "substitute_id": substitute.id,
        "future_date": future_date,
        "original_id": original.id,
        "block_id": block.id,
        "source_log_id": source_log.id,
    }
    await db_session.commit()
    return data


async def test_meeting_ignores_a_lesson_covered_by_a_non_participant_substitute(
    async_client: AsyncClient, db_session
):
    ctx = await _seed_active_substitution(db_session, suffix="meeting_block_guard")
    payload = {
        "title": "Reunião do professor ausente",
        "date": ctx["future_date"].isoformat(),
        "start_time": "10:00",
        "end_time": "11:00",
        "participant_mode": "LISTED",
        "teacher_ids": [ctx["original_teacher_id"]],
    }
    preview = await async_client.post(
        f"{API}/meetings/preview",
        json={"operation": "create", **payload},
        headers=ctx["headers"],
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["requires_confirmation"] is False
    assert preview_data["affected_lessons"] == []

    created = await async_client.post(f"{API}/meetings", json=payload, headers=ctx["headers"])
    assert created.status_code == 201, created.text
    db_session.expire_all()
    stored_block = await db_session.get(models.OperationalScheduleBlock, ctx["block_id"])
    assert stored_block.status == models.OperationalBlockStatus.ACTIVE
    assert stored_block.execution_status == models.OperationalBlockExecutionStatus.PENDING_LOG
    assert stored_block.cancelled_at is None
    stored_log = await db_session.get(SchedulerLessonLogV1, ctx["source_log_id"])
    assert stored_log.decision == "SUBSTITUTED"
    assert stored_log.withdrawn_at is None


async def test_meeting_lists_substituted_lesson_once_when_both_teachers_participate(
    async_client: AsyncClient, db_session
):
    ctx = await _seed_active_substitution(db_session, suffix="meeting_block_both")
    payload = {
        "title": "Reunião com ambos",
        "date": ctx["future_date"].isoformat(),
        "start_time": "10:00",
        "end_time": "11:00",
        "participant_mode": "LISTED",
        "teacher_ids": [ctx["original_teacher_id"], ctx["substitute_id"]],
    }
    preview = await async_client.post(
        f"{API}/meetings/preview",
        json={"operation": "create", **payload},
        headers=ctx["headers"],
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["requires_confirmation"] is True
    assert [row["lesson_id"] for row in preview_data["affected_lessons"]] == [ctx["original_id"]]

    created = await async_client.post(
        f"{API}/meetings",
        json={**payload, "confirmation_fingerprint": preview_data["confirmation_fingerprint"]},
        headers=ctx["headers"],
    )
    assert created.status_code == 201, created.text
    db_session.expire_all()
    stored_block = await db_session.get(models.OperationalScheduleBlock, ctx["block_id"])
    assert stored_block.status == models.OperationalBlockStatus.CANCELLED
    stored_log = await db_session.get(SchedulerLessonLogV1, ctx["source_log_id"])
    assert stored_log.decision == "GAP"
    assert stored_log.withdrawn_at is not None


async def test_meeting_all_clears_stored_participant_links_on_create_and_update(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await _organization_id(db_session)
    first = await create_teacher_profile(db_session, organization_id=org_id, name="Prof. Todos A")
    second = await create_teacher_profile(db_session, organization_id=org_id, name="Prof. Todos B")
    await db_session.commit()
    first_date = (date.today() + timedelta(days=10)).isoformat()
    second_date = (date.today() + timedelta(days=11)).isoformat()

    created_all = await async_client.post(
        f"{API}/meetings",
        json={
            "title": "Reunião de todos",
            "date": first_date,
            "start_time": "10:00",
            "end_time": "11:00",
            "participant_mode": "ALL",
            "teacher_ids": [first.id],
        },
        headers=clerk_admin_headers,
    )
    assert created_all.status_code == 201, created_all.text
    all_data = created_all.json()
    assert all_data["teacher_ids"] == []
    assert sorted(all_data["participant_teacher_ids"]) == sorted([first.id, second.id])
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(models.SchoolMeetingTeacher)
            .where(models.SchoolMeetingTeacher.meeting_id == all_data["id"])
        )
        == 0
    )

    created_listed = await async_client.post(
        f"{API}/meetings",
        json={
            "title": "Reunião de alguns",
            "date": second_date,
            "start_time": "10:00",
            "end_time": "11:00",
            "participant_mode": "LISTED",
            "teacher_ids": [first.id],
        },
        headers=clerk_admin_headers,
    )
    assert created_listed.status_code == 201, created_listed.text
    listed_data = created_listed.json()
    assert listed_data["teacher_ids"] == [first.id]

    patched = await async_client.patch(
        f"{API}/meetings/{listed_data['id']}",
        json={"participant_mode": "ALL"},
        headers=clerk_admin_headers,
    )
    assert patched.status_code == 200, patched.text
    patched_data = patched.json()
    assert patched_data["participant_mode"] == "ALL"
    assert patched_data["teacher_ids"] == []
    assert sorted(patched_data["participant_teacher_ids"]) == sorted([first.id, second.id])
    db_session.expire_all()
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(models.SchoolMeetingTeacher)
            .where(models.SchoolMeetingTeacher.meeting_id == listed_data["id"])
        )
        == 0
    )


def test_role_and_meeting_error_catalog_messages():
    from app.core.error_catalog import PUBLIC_ERROR_CATALOG

    expected = {
        "role_type_fixed": "Os tipos de cargo do sistema não podem ser alterados nem removidos.",
        "role_type_name_taken": "Já existe um tipo de cargo com este nome.",
        "role_type_code_taken": "Já existe um tipo de cargo com este código.",
        "MEETING_CONFIRMATION_REQUIRED": (
            "A reunião ocupa aulas publicadas. Pré-visualize e confirme a alteração."
        ),
        "MEETING_STALE": (
            "As aulas afetadas mudaram desde a pré-visualização. Repita a pré-visualização."
        ),
        "MEETING_INVALID": "Verifique os dados da reunião e tente novamente.",
    }
    for code, message in expected.items():
        assert PUBLIC_ERROR_CATALOG[code]["message"] == message


# ============================================================
# DIRECTORS (F3-R32, F3-D38)
# ============================================================


async def test_directors_assign_clear_and_survive_teacher_removal(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await _organization_id(db_session)
    teacher = await create_teacher_profile(db_session, organization_id=org_id, name="Diretor")
    await db_session.commit()

    course_response = await async_client.post(
        f"{API}/courses/",
        json={"name": "Curso Direção", "abbreviation": "CDIR"},
        headers=clerk_admin_headers,
    )
    assert course_response.status_code == 200, course_response.text
    course_id = course_response.json()["id"]
    class_response = await async_client.post(
        f"{API}/courses/{course_id}/classes",
        json={
            "name": "10DIR",
            "grade_level": 10,
            "start_year": 2030,
            "end_year": 2033,
            "size": 20,
        },
        headers=clerk_admin_headers,
    )
    assert class_response.status_code == 200, class_response.text
    class_id = class_response.json()["id"]

    assigned_course = await async_client.patch(
        f"{API}/courses/{course_id}",
        json={"director_teacher_id": teacher.id},
        headers=clerk_admin_headers,
    )
    assert assigned_course.status_code == 200, assigned_course.text
    assert assigned_course.json()["director_teacher_id"] == teacher.id
    assigned_class = await async_client.patch(
        f"{API}/courses/{course_id}/classes/{class_id}",
        json={"director_teacher_id": teacher.id},
        headers=clerk_admin_headers,
    )
    assert assigned_class.status_code == 200, assigned_class.text
    assert assigned_class.json()["director_teacher_id"] == teacher.id
    class_detail = await async_client.get(f"{API}/classes/{class_id}", headers=clerk_admin_headers)
    assert class_detail.status_code == 200, class_detail.text
    assert class_detail.json()["director_teacher_id"] == teacher.id

    cleared_course = await async_client.patch(
        f"{API}/courses/{course_id}",
        json={"director_teacher_id": None},
        headers=clerk_admin_headers,
    )
    assert cleared_course.status_code == 200, cleared_course.text
    assert cleared_course.json()["director_teacher_id"] is None
    cleared_class = await async_client.patch(
        f"{API}/courses/{course_id}/classes/{class_id}",
        json={"director_teacher_id": None},
        headers=clerk_admin_headers,
    )
    assert cleared_class.status_code == 200, cleared_class.text
    assert cleared_class.json()["director_teacher_id"] is None

    await async_client.patch(
        f"{API}/courses/{course_id}",
        json={"director_teacher_id": teacher.id},
        headers=clerk_admin_headers,
    )
    await async_client.patch(
        f"{API}/courses/{course_id}/classes/{class_id}",
        json={"director_teacher_id": teacher.id},
        headers=clerk_admin_headers,
    )
    await db_session.commit()
    await db_session.execute(delete(models.Teacher).where(models.Teacher.id == teacher.id))
    await db_session.commit()
    db_session.expire_all()

    course_after = await async_client.get(f"{API}/courses/{course_id}", headers=clerk_admin_headers)
    assert course_after.status_code == 200, course_after.text
    assert course_after.json()["director_teacher_id"] is None
    assert course_after.json()["name"] == "Curso Direção"
    class_after = await async_client.get(f"{API}/classes/{class_id}", headers=clerk_admin_headers)
    assert class_after.status_code == 200, class_after.text
    assert class_after.json()["director_teacher_id"] is None
    assert class_after.json()["name"] == "10DIR"


async def test_director_rejects_foreign_or_archived_teacher(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_id = await _organization_id(db_session)
    org_b, headers_b = await _admin_org(db_session, "director_b")
    foreign_teacher = await create_teacher_profile(
        db_session, organization_id=org_b.id, name="Professor Estrangeiro"
    )
    archived_teacher = await create_teacher_profile(
        db_session, organization_id=org_id, name="Professor Arquivado"
    )
    membership = await db_session.get(
        models.OrganizationMembership, archived_teacher.organization_membership_id
    )
    membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.commit()

    course = await async_client.post(
        f"{API}/courses/",
        json={"name": "Curso Diretor Validação", "abbreviation": "CDV"},
        headers=clerk_admin_headers,
    )
    course_id = course.json()["id"]
    school_class = await async_client.post(
        f"{API}/courses/{course_id}/classes",
        json={
            "name": "10CDV",
            "grade_level": 10,
            "start_year": 2030,
            "end_year": 2033,
            "size": 20,
        },
        headers=clerk_admin_headers,
    )
    class_id = school_class.json()["id"]

    for teacher_id in (foreign_teacher.id, archived_teacher.id):
        bad_course = await async_client.patch(
            f"{API}/courses/{course_id}",
            json={"director_teacher_id": teacher_id},
            headers=clerk_admin_headers,
        )
        assert bad_course.status_code == 404
        bad_class = await async_client.patch(
            f"{API}/courses/{course_id}/classes/{class_id}",
            json={"director_teacher_id": teacher_id},
            headers=clerk_admin_headers,
        )
        assert bad_class.status_code == 404

    foreign_course = await async_client.patch(
        f"{API}/courses/{course_id}",
        json={"director_teacher_id": teacher_id},
        headers=headers_b,
    )
    assert foreign_course.status_code == 404


# ============================================================
# TENANT ISOLATION (F3-R17)
# ============================================================


async def test_roles_are_tenant_isolated(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_a = await _organization_id(db_session)
    await _seed_default_roles(db_session, org_a)
    org_b, headers_b = await _admin_org(db_session, "roles_iso_b")
    teacher_a = await create_teacher_profile(db_session, organization_id=org_a, name="Prof. A")
    teacher_b = await create_teacher_profile(db_session, organization_id=org_b.id, name="Prof. B")
    building_a = await _first_building_id(db_session, org_a)
    course_a = models.Course(organization_id=org_a, name="Curso A", abbreviation="CA")
    course_b = models.Course(organization_id=org_b.id, name="Curso B", abbreviation="CB")
    db_session.add_all([course_a, course_b])
    await db_session.flush()
    class_a = models.Class(
        name="10A",
        size=20,
        start_year=2030,
        end_year=2033,
        grade_level=10,
        course_id=course_a.id,
        building_id=building_a,
        organization_id=org_a,
    )
    class_b = models.Class(
        name="10B",
        size=20,
        start_year=2030,
        end_year=2033,
        grade_level=10,
        course_id=course_b.id,
        building_id=await _first_building_id(db_session, org_b.id),
        organization_id=org_b.id,
    )
    timeslot_a = models.Timeslot(
        organization_id=org_a, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    timeslot_b = models.Timeslot(
        organization_id=org_b.id, day_of_week=0, start_time=time(9), end_time=time(10)
    )
    db_session.add_all([class_a, class_b, timeslot_a, timeslot_b])
    await db_session.commit()
    role_type_a = await _role_type_id(db_session, org_a, "DT")
    role_type_b = await _role_type_id(db_session, org_b.id, "DT")

    created = await async_client.post(
        f"{API}/teachers/{teacher_a.id}/roles",
        json={"role_type_id": role_type_a, "annual_minutes": 2400, "protected": False},
        headers=clerk_admin_headers,
    )
    assert created.status_code == 201, created.text
    role_a_id = created.json()["id"]

    foreign_paths = [
        ("get", f"{API}/teachers/{teacher_a.id}/roles", None),
        (
            "post",
            f"{API}/teachers/{teacher_a.id}/roles",
            {"role_type_id": role_type_a, "annual_minutes": 600},
        ),
        ("patch", f"{API}/teachers/{teacher_a.id}/roles/{role_a_id}", {"annual_minutes": 600}),
        ("delete", f"{API}/teachers/{teacher_a.id}/roles/{role_a_id}", None),
        ("get", f"{API}/teachers/{teacher_a.id}/roles/week", None),
    ]
    for method, path, body in foreign_paths:
        kwargs = {"headers": headers_b}
        if body is not None:
            kwargs["json"] = body
        elif method == "get" and path.endswith("/week"):
            kwargs["params"] = {"week_start": "2026-09-07"}
        response = await getattr(async_client, method)(path, **kwargs)
        assert response.status_code == 404, (method, path, response.text)

    for body in (
        {"role_type_id": role_type_a, "annual_minutes": 600},
        {"role_type_id": role_type_b, "annual_minutes": 600, "class_id": class_a.id},
        {"role_type_id": role_type_b, "annual_minutes": 600, "course_id": course_a.id},
        {
            "role_type_id": role_type_b,
            "annual_minutes": 600,
            "protected": True,
            "slots": [{"timeslot_id": timeslot_a.id, "week": 1}],
        },
    ):
        response = await async_client.post(
            f"{API}/teachers/{teacher_b.id}/roles", json=body, headers=headers_b
        )
        assert response.status_code == 404, (body, response.text)


async def test_meetings_are_tenant_isolated(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    org_a = await _organization_id(db_session)
    await _seed_default_roles(db_session, org_a)
    org_b, headers_b = await _admin_org(db_session, "meetings_iso_b")
    teacher_a = await create_teacher_profile(db_session, organization_id=org_a, name="Prof. A")
    teacher_b = await create_teacher_profile(db_session, organization_id=org_b.id, name="Prof. B")
    role_type_a = await _role_type_id(db_session, org_a, "DT")
    role_type_b = await _role_type_id(db_session, org_b.id, "DT")
    await db_session.commit()
    branch = await async_client.post(
        f"{API}/buildings/", json={"name": "Polo A", "code": "PA"}, headers=clerk_admin_headers
    )
    assert branch.status_code == 201, branch.text

    created = await async_client.post(
        f"{API}/meetings",
        json={
            "title": "Reunião A",
            "date": "2027-06-02",
            "start_time": "10:00",
            "end_time": "11:00",
            "building_id": branch.json()["id"],
            "role_type_id": role_type_a,
            "participant_mode": "LISTED",
            "teacher_ids": [teacher_a.id],
        },
        headers=clerk_admin_headers,
    )
    assert created.status_code == 201, created.text
    meeting_a = created.json()

    foreign_read = await async_client.get(f"{API}/meetings", headers=headers_b)
    assert foreign_read.status_code == 200
    assert all(row["id"] != meeting_a["id"] for row in foreign_read.json())
    assert (
        await async_client.patch(
            f"{API}/meetings/{meeting_a['id']}",
            json={"title": "Roubada"},
            headers=headers_b,
        )
    ).status_code == 404
    assert (
        await async_client.delete(f"{API}/meetings/{meeting_a['id']}", headers=headers_b)
    ).status_code == 404
    assert (
        await async_client.delete(f"{API}/role-types/{role_type_a}", headers=headers_b)
    ).status_code == 404
    assert (
        await async_client.post(
            f"{API}/role-types",
            json={"name": "Coordenação B"},
            headers=headers_b,
        )
    ).status_code == 201
    assert (
        await async_client.patch(
            f"{API}/role-types/{role_type_a}", json={"name": "X"}, headers=headers_b
        )
    ).status_code == 404

    for body in (
        {
            "title": "Edifício estrangeiro",
            "date": "2027-06-03",
            "start_time": "10:00",
            "end_time": "11:00",
            "building_id": branch.json()["id"],
            "participant_mode": "ALL",
        },
        {
            "title": "Tipo estrangeiro",
            "date": "2027-06-03",
            "start_time": "10:00",
            "end_time": "11:00",
            "role_type_id": role_type_a,
            "participant_mode": "ALL",
        },
        {
            "title": "Professor estrangeiro",
            "date": "2027-06-03",
            "start_time": "10:00",
            "end_time": "11:00",
            "participant_mode": "LISTED",
            "teacher_ids": [teacher_a.id],
        },
    ):
        response = await async_client.post(f"{API}/meetings", json=body, headers=headers_b)
        assert response.status_code == 404, (body, response.text)

    valid_b = await async_client.post(
        f"{API}/meetings",
        json={
            "title": "Reunião B",
            "date": "2027-06-02",
            "start_time": "10:00",
            "end_time": "11:00",
            "role_type_id": role_type_b,
            "participant_mode": "LISTED",
            "teacher_ids": [teacher_b.id],
        },
        headers=headers_b,
    )
    assert valid_b.status_code == 201, valid_b.text
    assert valid_b.json()["organization_id"] == org_b.id
