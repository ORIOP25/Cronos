"""Contracts for building-aware readers, availability, CSV import and substitute travel (S11).

Covers the class's building grid on a date across every reader (F3-R26), per-building
availability grids with tenant isolation (F3-D19, F3-R17), the optional CSV ``Edifício``
column (W10) and substitute travel exclusions (W18, F3-R20).
"""

from __future__ import annotations

import base64
from datetime import date, time, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app import models
from app.config import settings
from app.core.exceptions import AppError
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerLessonLogV1,
)
from app.scheduler.infrastructure.operations import record_lesson_log, week_schedule
from app.services import (
    availability_matrix_service,
    grid_version_service,
    internship_flow_service,
    school_readiness_service,
)
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import MOMENT, add_lesson, add_version, seed_v1_assignment

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
MONDAY = date(2026, 9, 7)
WEDNESDAY = date(2026, 9, 9)
TIMEZONE = "Europe/Lisbon"
PUBLIC_TOKEN = "publicTokenS11Readers01"


def _local_interval(day: date, start: time, end: time) -> tuple:
    period = normalize_period(day, start, end, TIMEZONE)
    return period.start_utc, period.end_utc


async def _add_building(
    db_session, organization_id: int, *, name: str, code: str, sort_order: int = 1
) -> models.SchoolBuilding:
    building = models.SchoolBuilding(
        organization_id=organization_id,
        name=name,
        code=code,
        has_own_grid=True,
        sort_order=sort_order,
    )
    db_session.add(building)
    await db_session.flush()
    return building


async def _add_grid(
    db_session,
    organization_id: int,
    building_id: int,
    blocks: dict[str, tuple[int, time, time]],
) -> tuple[models.GridVersion, dict[str, models.Timeslot]]:
    version = models.GridVersion(
        organization_id=organization_id,
        building_id=building_id,
        effective_date=date(2026, 9, 1),
        state=models.GridVersionState.ACTIVE,
    )
    db_session.add(version)
    await db_session.flush()
    slots: dict[str, models.Timeslot] = {}
    for key, (weekday, start, end) in blocks.items():
        slot = models.Timeslot(
            organization_id=organization_id,
            grid_version_id=version.id,
            day_of_week=weekday,
            start_time=start,
            end_time=end,
        )
        db_session.add(slot)
        slots[key] = slot
    await db_session.flush()
    return version, slots


async def _two_building_school(db_session, *, key: str) -> dict:
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"{key}-admin",
        clerk_org_id=f"{key}-org",
    )
    organization_id = seed.organization.id
    sede = await grid_version_service.read_building(db_session, organization_id, None)
    assert sede is not None
    polo = await _add_building(db_session, organization_id, name="Polo", code="P")
    seed.class_.building_id = sede.id
    seed.room.building_id = sede.id
    polo_room = models.Room(
        name="Sala Polo",
        capacity=25,
        organization_id=organization_id,
        room_type_id=seed.room.room_type_id,
        building_id=polo.id,
    )
    db_session.add(polo_room)
    await db_session.flush()
    # Polo blocks are inserted first so an org-wide map would favour Sede.
    _polo_version, polo_slots = await _add_grid(
        db_session,
        organization_id,
        polo.id,
        {
            "mon_early": (0, time(8, 30), time(9, 30)),
            "mon": (0, time(9, 0), time(10, 0)),
            "wed": (2, time(9, 0), time(10, 0)),
        },
    )
    _sede_version, sede_slots = await _add_grid(
        db_session,
        organization_id,
        sede.id,
        {
            "mon": (0, time(9, 0), time(10, 0)),
            "wed": (2, time(9, 0), time(10, 0)),
        },
    )
    db_session.add(
        models.ClassBuildingDay(
            organization_id=organization_id,
            class_id=seed.class_.id,
            building_id=polo.id,
            weekday=2,
        )
    )
    await db_session.flush()
    return {
        "seed": seed,
        "org_id": organization_id,
        "sede": sede,
        "polo": polo,
        "sala_sede": seed.room,
        "sala_polo": polo_room,
        "sede_mon": sede_slots["mon"],
        "sede_wed": sede_slots["wed"],
        "polo_mon": polo_slots["mon"],
        "polo_early": polo_slots["mon_early"],
        "polo_wed": polo_slots["wed"],
    }


# ============================================================
# F3-R26 - READERS RESOLVE THE CLASS BUILDING GRID ON THE DATE
# ============================================================


async def test_readers_resolve_the_timeslot_of_the_class_building_on_the_date(
    async_client: AsyncClient, db_session
):
    school = await _two_building_school(db_session, key="readers")
    seed = school["seed"]
    organization_id = school["org_id"]
    version = await add_version(db_session, seed)
    mon_start, mon_end = _local_interval(MONDAY, time(9), time(10))
    wed_start, wed_end = _local_interval(WEDNESDAY, time(9), time(10))
    lesson_mon = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="monday-sede",
        school_date=MONDAY,
        start=mon_start,
        end=mon_end,
        room_id=school["sala_sede"].id,
    )
    lesson_wed = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="wednesday-polo",
        school_date=WEDNESDAY,
        start=wed_start,
        end=wed_end,
        room_id=school["sala_polo"].id,
    )
    for lesson in (lesson_mon, lesson_wed):
        await record_lesson_log(
            db_session,
            organization_id,
            membership_id=seed.membership.id,
            lesson_id=lesson.id,
            status="OCCURRENCE",
            summary="Falta registada.",
            notes=None,
            now_utc=MOMENT,
            planning_relevant=True,
        )

    # Occurrences: the list and _timeslot_ids resolve the class's building on the date.
    page = await occurrences_v1.list_occurrences(db_session, organization_id)
    by_date = {item["date"]: item for item in page["items"]}
    assert by_date[MONDAY]["timeslot_id"] == school["sede_mon"].id
    assert by_date[WEDNESDAY]["timeslot_id"] == school["polo_wed"].id
    resolved = await occurrences_v1._timeslot_ids(
        db_session, organization_id, class_id=seed.class_.id, on_date=WEDNESDAY
    )
    assert resolved[(2, time(9), time(10))] == school["polo_wed"].id

    # Weekly schedule: timeslot ids and the lesson building metadata.
    week = await week_schedule(
        db_session,
        organization_id,
        week_start=MONDAY,
        class_id=seed.class_.id,
        teacher_id=None,
        now_utc=MOMENT,
    )
    by_date_slot = {slot["date"]: slot for slot in week}
    assert by_date_slot[MONDAY.isoformat()]["timeslot"]["id"] == school["sede_mon"].id
    assert by_date_slot[WEDNESDAY.isoformat()]["timeslot"]["id"] == school["polo_wed"].id
    assert by_date_slot[MONDAY.isoformat()]["building"] == {
        "id": school["sede"].id,
        "name": school["sede"].name,
        "code": school["sede"].code,
    }
    assert by_date_slot[WEDNESDAY.isoformat()]["building"] == {
        "id": school["polo"].id,
        "name": school["polo"].name,
        "code": school["polo"].code,
    }

    # Internship flow impact: the affected lesson carries the right building's timeslot.
    impact = await internship_flow_service.compute_impact(
        db_session, organization_id, [seed.class_.id], MONDAY, WEDNESDAY
    )
    impact_by_date = {row.date: row for row in impact.lessons}
    assert impact_by_date[MONDAY].timeslot_id == school["sede_mon"].id
    assert impact_by_date[WEDNESDAY].timeslot_id == school["polo_wed"].id

    # Public timetable: the summary lists every grid building's distinct blocks and the
    # week shows the class's lessons.
    db_session.add(
        models.OrganizationSettings(
            organization_id=organization_id,
            public_timetable_enabled=True,
            public_timetable_token=PUBLIC_TOKEN,
        )
    )
    await db_session.commit()
    summary = await async_client.get(f"{API}/public/timetables/{PUBLIC_TOKEN}")
    assert summary.status_code == 200, summary.text
    timeslots = [
        (row["day_of_week"], row["start_time"], row["end_time"])
        for row in summary.json()["timeslots"]
    ]
    assert (0, "08:30", "09:30") in timeslots
    assert (0, "09:00", "10:00") in timeslots
    assert (2, "09:00", "10:00") in timeslots
    assert len(timeslots) == len(set(timeslots))
    public_week = await async_client.get(
        f"{API}/public/timetables/{PUBLIC_TOKEN}/week",
        params={"class_id": seed.class_.id, "week_start": MONDAY.isoformat()},
    )
    assert public_week.status_code == 200, public_week.text
    public_by_date = {row["date"]: row for row in public_week.json()}
    assert public_by_date[MONDAY.isoformat()]["start_time"] == "09:00"
    assert public_by_date[WEDNESDAY.isoformat()]["start_time"] == "09:00"


async def test_week_schedule_endpoint_keeps_the_lesson_building(
    async_client: AsyncClient, db_session
):
    key = "week-http"
    school = await _two_building_school(db_session, key=key)
    seed = school["seed"]
    version = await add_version(db_session, seed)
    mon_start, mon_end = _local_interval(MONDAY, time(9), time(10))
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="week-http-monday",
        school_date=MONDAY,
        start=mon_start,
        end=mon_end,
        room_id=school["sala_sede"].id,
    )
    wed_start, wed_end = _local_interval(WEDNESDAY, time(9), time(10))
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="week-http-wednesday",
        school_date=WEDNESDAY,
        start=wed_start,
        end=wed_end,
        room_id=school["sala_polo"].id,
    )
    await db_session.commit()

    response = await async_client.get(
        f"{API}/schedule/week",
        headers={"Authorization": f"Bearer test_{key}-admin"},
        params={"week_start": MONDAY.isoformat(), "class_id": seed.class_.id},
    )

    assert response.status_code == 200, response.text
    by_date = {slot["date"]: slot for slot in response.json()}
    assert by_date[MONDAY.isoformat()]["building"] == {
        "id": school["sede"].id,
        "name": school["sede"].name,
        "code": school["sede"].code,
    }
    assert by_date[WEDNESDAY.isoformat()]["building"] == {
        "id": school["polo"].id,
        "name": school["polo"].name,
        "code": school["polo"].code,
    }


async def test_readiness_requires_teacher_marks_in_a_grid_building_of_the_class(db_session):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id="readiness-s11-admin",
        clerk_org_id="readiness-s11-org",
    )
    organization_id = seed.organization.id
    today = await grid_version_service.school_today(db_session, organization_id)
    weekday = today.weekday()
    sede = await grid_version_service.read_building(db_session, organization_id, None)
    assert sede is not None
    polo = await _add_building(db_session, organization_id, name="Polo", code="P")
    seed.class_.building_id = polo.id
    seed.room.building_id = sede.id
    _sede_version, sede_slots = await _add_grid(
        db_session, organization_id, sede.id, {"mon": (weekday, time(9, 0), time(10, 0))}
    )
    _polo_version, polo_slots = await _add_grid(
        db_session, organization_id, polo.id, {"mon": (weekday, time(9, 0), time(10, 0))}
    )
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=organization_id,
            teacher_id=teacher.id,
            subject_id=seed.subject.id,
        )
    )
    teacher.availability_submitted = True
    mark = models.Availability(
        organization_id=organization_id,
        teacher_id=teacher.id,
        timeslot_id=sede_slots["mon"].id,
        week=1,
        score=2,
    )
    db_session.add(mark)
    await db_session.flush()
    service = school_readiness_service.SchoolReadinessService(db_session)

    # The class is at Polo, so a mark only in Sede's grid leaves it without possible blocks.
    wrong_building = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert wrong_building.depth == 5
    assert wrong_building.issues[0].code == "TEACHER_AVAILABILITY_REQUIRED"

    # An active ClassBuildingDay override to Sede makes Sede the class's grid on the date.
    day_rule = models.ClassBuildingDay(
        organization_id=organization_id,
        class_id=seed.class_.id,
        building_id=sede.id,
        weekday=weekday,
    )
    db_session.add(day_rule)
    await db_session.flush()
    with_override = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert with_override.depth == 6

    # Without the override, a mark in the class's own Polo grid satisfies readiness.
    await db_session.delete(day_rule)
    mark.timeslot_id = polo_slots["mon"].id
    await db_session.flush()
    own_building = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert own_building.depth == 6


async def test_readiness_ignores_expired_class_building_day_override(db_session):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id="readiness-expired-admin",
        clerk_org_id="readiness-expired-org",
    )
    organization_id = seed.organization.id
    today = await grid_version_service.school_today(db_session, organization_id)
    weekday = today.weekday()
    sede = await grid_version_service.read_building(db_session, organization_id, None)
    assert sede is not None
    polo = await _add_building(db_session, organization_id, name="Polo", code="P")
    seed.class_.building_id = sede.id
    seed.room.building_id = sede.id
    _sede_version, _sede_slots = await _add_grid(
        db_session, organization_id, sede.id, {"day": (weekday, time(9, 0), time(10, 0))}
    )
    _polo_version, polo_slots = await _add_grid(
        db_session, organization_id, polo.id, {"day": (weekday, time(9, 0), time(10, 0))}
    )
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=organization_id,
            teacher_id=teacher.id,
            subject_id=seed.subject.id,
        )
    )
    teacher.availability_submitted = True
    mark = models.Availability(
        organization_id=organization_id,
        teacher_id=teacher.id,
        timeslot_id=polo_slots["day"].id,
        week=1,
        score=2,
    )
    day_rule = models.ClassBuildingDay(
        organization_id=organization_id,
        class_id=seed.class_.id,
        building_id=polo.id,
        weekday=weekday,
        valid_until=today - timedelta(days=1),
    )
    db_session.add_all([mark, day_rule])
    await db_session.flush()
    service = school_readiness_service.SchoolReadinessService(db_session)

    expired = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert expired.depth == 5
    assert expired.issues[0].code == "TEACHER_AVAILABILITY_REQUIRED"

    # The same override ending today is still active and makes Polo the class's grid.
    day_rule.valid_until = today
    await db_session.flush()
    active = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert active.depth == 6


async def test_readiness_ignores_pending_grid_version_and_legacy_slots_under_active_blocks(
    db_session,
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id="readiness-version-admin",
        clerk_org_id="readiness-version-org",
    )
    organization_id = seed.organization.id
    today = await grid_version_service.school_today(db_session, organization_id)
    weekday = today.weekday()
    sede = await grid_version_service.read_building(db_session, organization_id, None)
    assert sede is not None
    seed.class_.building_id = sede.id
    seed.room.building_id = sede.id
    _active_version, active_slots = await _add_grid(
        db_session, organization_id, sede.id, {"active": (weekday, time(9, 0), time(10, 0))}
    )
    pending = models.GridVersion(
        organization_id=organization_id,
        building_id=sede.id,
        effective_date=date(2030, 1, 1),
        state=models.GridVersionState.PENDING,
    )
    db_session.add(pending)
    await db_session.flush()
    pending_slot = models.Timeslot(
        organization_id=organization_id,
        grid_version_id=pending.id,
        day_of_week=weekday,
        start_time=time(10, 0),
        end_time=time(11, 0),
    )
    legacy_slot = models.Timeslot(
        organization_id=organization_id,
        grid_version_id=None,
        day_of_week=weekday,
        start_time=time(11, 0),
        end_time=time(12, 0),
    )
    db_session.add_all([pending_slot, legacy_slot])
    await db_session.flush()
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=organization_id,
            teacher_id=teacher.id,
            subject_id=seed.subject.id,
        )
    )
    teacher.availability_submitted = True
    mark = models.Availability(
        organization_id=organization_id,
        teacher_id=teacher.id,
        timeslot_id=pending_slot.id,
        week=1,
        score=2,
    )
    db_session.add(mark)
    await db_session.flush()
    service = school_readiness_service.SchoolReadinessService(db_session)

    pending_only = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert pending_only.depth == 5
    assert pending_only.issues[0].code == "TEACHER_AVAILABILITY_REQUIRED"

    mark.timeslot_id = active_slots["active"].id
    await db_session.flush()
    active_mark = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert active_mark.depth == 6

    # The active version has blocks, so legacy unversioned slots do not apply.
    mark.timeslot_id = legacy_slot.id
    await db_session.flush()
    legacy_mark = await service.evaluate_bases(organization_id, resolve_fingerprint=False)
    assert legacy_mark.depth == 5
    assert legacy_mark.issues[0].code == "TEACHER_AVAILABILITY_REQUIRED"


# ============================================================
# F3-D19 / F3-R17 - AVAILABILITY PER BUILDING AND ISOLATION
# ============================================================


def _grid_json(start: str, end: str, days: list[int]) -> dict:
    return {
        "grid_settings": {},
        "timeslots": {
            "start_time": start,
            "end_time": end,
            "slot_duration_minutes": 50,
            "break_duration_minutes": 10,
            "days_of_week": days,
        },
    }


async def _prepare_admin_school_settings(client: AsyncClient, headers: dict) -> None:
    response = await client.post(
        f"{API}/school/settings/",
        json={"school_start_date": "2025-09-01", "school_hard_end_date": "2026-07-31"},
        headers=headers,
    )
    assert response.status_code == 200, response.text


async def _prepare_two_building_grids(client: AsyncClient, headers: dict) -> dict:
    await _prepare_admin_school_settings(client, headers)
    sede = await client.post(
        f"{API}/school/grid-settings/regenerate",
        json=_grid_json("08:00", "10:00", [0]),
        headers=headers,
    )
    assert sede.status_code == 200, sede.text
    polo = await client.post(
        f"{API}/buildings/",
        json={"name": "Polo", "code": "P", "sort_order": 1},
        headers=headers,
    )
    assert polo.status_code == 201, polo.text
    polo_id = polo.json()["id"]
    segundo = await client.post(
        f"{API}/school/grid-settings/regenerate",
        params={"building_id": polo_id},
        json=_grid_json("14:00", "16:00", [1]),
        headers=headers,
    )
    assert segundo.status_code == 200, segundo.text
    sede_blocks = (await client.get(f"{API}/timeslots/", headers=headers)).json()
    polo_blocks = (
        await client.get(f"{API}/timeslots/", params={"building_id": polo_id}, headers=headers)
    ).json()
    assert sede_blocks and polo_blocks
    return {"polo_id": polo_id, "sede_blocks": sede_blocks, "polo_blocks": polo_blocks}


async def _admin_org(db_session) -> models.Organization:
    return await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )


async def _seed_admin_class(
    db_session, organization_id: int, *, building_id: int, name: str = "Turma Edifícios"
) -> models.Class:
    course = models.Course(
        name=f"Curso {name} {uuid4().hex[:4]}",
        abbreviation="TGEI",
        organization_id=organization_id,
    )
    db_session.add(course)
    await db_session.flush()
    klass = models.Class(
        name=name,
        size=20,
        start_year=2025,
        end_year=2028,
        grade_level=10,
        course_id=course.id,
        organization_id=organization_id,
        building_id=building_id,
    )
    db_session.add(klass)
    await db_session.flush()
    return klass


async def test_availability_is_saved_per_building_and_foreign_building_is_404(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    grids = await _prepare_two_building_grids(async_client, clerk_admin_headers)
    org = await _admin_org(db_session)
    sede = await grid_version_service.read_building(db_session, org.id, None)
    assert sede is not None
    polo_id = grids["polo_id"]
    klass = await _seed_admin_class(db_session, org.id, building_id=sede.id)
    teacher = await create_teacher_profile(db_session, organization_id=org.id, name="Prof. S11")
    await db_session.commit()

    sede_slot = sorted(grids["sede_blocks"], key=lambda row: row["id"])[0]["id"]
    polo_slot = sorted(grids["polo_blocks"], key=lambda row: row["id"])[0]["id"]

    # Class availability: saving Building B keeps Building A's marks untouched.
    first = await async_client.put(
        f"{API}/classes/{klass.id}/availability",
        params={"building_id": sede.id},
        json={"slots": [{"timeslot_id": sede_slot, "score": 2}]},
        headers=clerk_admin_headers,
    )
    assert first.status_code == 200, first.text
    second = await async_client.put(
        f"{API}/classes/{klass.id}/availability",
        params={"building_id": polo_id},
        json={"slots": [{"timeslot_id": polo_slot, "score": 0}]},
        headers=clerk_admin_headers,
    )
    assert second.status_code == 200, second.text
    rows = (
        await db_session.execute(
            select(models.ClassAvailability.timeslot_id, models.ClassAvailability.score).where(
                models.ClassAvailability.class_id == klass.id
            )
        )
    ).all()
    assert {int(slot_id): int(score) for slot_id, score in rows} == {
        sede_slot: 2,
        polo_slot: 0,
    }
    read_sede = await async_client.get(
        f"{API}/classes/{klass.id}/availability",
        params={"building_id": sede.id},
        headers=clerk_admin_headers,
    )
    assert read_sede.status_code == 200
    assert read_sede.json()["slots"] == [{"timeslot_id": sede_slot, "score": 2}]
    read_polo = await async_client.get(
        f"{API}/classes/{klass.id}/availability",
        params={"building_id": polo_id},
        headers=clerk_admin_headers,
    )
    assert read_polo.status_code == 200
    assert read_polo.json()["slots"] == [{"timeslot_id": polo_slot, "score": 0}]

    # Teacher availability follows the same rule: Building B never wipes Building A.
    def teacher_payload(slot_id: int, score: int) -> dict:
        return {
            "alternation_start": None,
            "slots": [{"timeslot_id": slot_id, "week": 1, "score": score}],
            "lunch": [],
        }

    first = await async_client.put(
        f"{API}/teachers/{teacher.id}/availability",
        params={"building_id": sede.id},
        json=teacher_payload(sede_slot, 2),
        headers=clerk_admin_headers,
    )
    assert first.status_code == 200, first.text
    second = await async_client.put(
        f"{API}/teachers/{teacher.id}/availability",
        params={"building_id": polo_id},
        json=teacher_payload(polo_slot, 0),
        headers=clerk_admin_headers,
    )
    assert second.status_code == 200, second.text
    teacher_rows = (
        await db_session.execute(
            select(
                models.Availability.timeslot_id, models.Availability.week, models.Availability.score
            ).where(models.Availability.teacher_id == teacher.id)
        )
    ).all()
    assert {(int(slot_id), int(week)): int(score) for slot_id, week, score in teacher_rows} == {
        (sede_slot, 1): 2,
        (polo_slot, 1): 0,
    }
    read_sede_teacher = await async_client.get(
        f"{API}/teachers/{teacher.id}/availability",
        params={"building_id": sede.id},
        headers=clerk_admin_headers,
    )
    assert read_sede_teacher.status_code == 200
    assert read_sede_teacher.json()["slots"] == [{"timeslot_id": sede_slot, "week": 1, "score": 2}]
    read_polo_teacher = await async_client.get(
        f"{API}/teachers/{teacher.id}/availability",
        params={"building_id": polo_id},
        headers=clerk_admin_headers,
    )
    assert read_polo_teacher.status_code == 200
    assert read_polo_teacher.json()["slots"] == [{"timeslot_id": polo_slot, "week": 1, "score": 0}]

    # A foreign building is a 404 in every availability read, write and matrix reader.
    foreign_org = models.Organization(name="Outra Escola S11", plan_status="active")
    db_session.add(foreign_org)
    await db_session.flush()
    foreign = models.SchoolBuilding(
        organization_id=foreign_org.id,
        name="Fora",
        code="F",
        has_own_grid=True,
        sort_order=0,
    )
    db_session.add(foreign)
    await db_session.commit()
    foreign_id = foreign.id
    requests = (
        (
            "get",
            f"{API}/classes/{klass.id}/availability",
            {"params": {"building_id": foreign_id}},
        ),
        (
            "put",
            f"{API}/classes/{klass.id}/availability",
            {"params": {"building_id": foreign_id}, "json": {"slots": []}},
        ),
        (
            "get",
            f"{API}/teachers/{teacher.id}/availability",
            {"params": {"building_id": foreign_id}},
        ),
        (
            "put",
            f"{API}/teachers/{teacher.id}/availability",
            {
                "params": {"building_id": foreign_id},
                "json": teacher_payload(polo_slot, 2),
            },
        ),
    )
    for method, url, kwargs in requests:
        response = await async_client.request(method, url, headers=clerk_admin_headers, **kwargs)
        assert response.status_code == 404, response.text
        assert response.json()["detail"]["code"] == "resource_not_found"
    with pytest.raises(AppError) as error:
        await availability_matrix_service.AvailabilityMatrixInspector.fully_impossible_teacher_ids(
            db_session, organization_id=org.id, building_id=foreign_id
        )
    assert error.value.kind == "not_found"


async def test_availability_rejects_external_venue_building(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    await _prepare_admin_school_settings(async_client, clerk_admin_headers)
    sede = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json=_grid_json("08:00", "10:00", [0]),
        headers=clerk_admin_headers,
    )
    assert sede.status_code == 200, sede.text
    venue = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Piscina", "code": "PISC", "has_own_grid": False, "sort_order": 2},
        headers=clerk_admin_headers,
    )
    assert venue.status_code == 201, venue.text
    venue_id = venue.json()["id"]
    org = await _admin_org(db_session)
    building_sede = await grid_version_service.read_building(db_session, org.id, None)
    klass = await _seed_admin_class(db_session, org.id, building_id=building_sede.id)
    teacher = await create_teacher_profile(db_session, organization_id=org.id, name="Prof. Piscina")
    await db_session.commit()

    requests = (
        (
            "get",
            f"{API}/classes/{klass.id}/availability",
            {"params": {"building_id": venue_id}},
        ),
        (
            "put",
            f"{API}/classes/{klass.id}/availability",
            {"params": {"building_id": venue_id}, "json": {"slots": []}},
        ),
        (
            "get",
            f"{API}/teachers/{teacher.id}/availability",
            {"params": {"building_id": venue_id}},
        ),
        (
            "put",
            f"{API}/teachers/{teacher.id}/availability",
            {
                "params": {"building_id": venue_id},
                "json": {"alternation_start": None, "slots": [], "lunch": []},
            },
        ),
    )
    for method, url, kwargs in requests:
        response = await async_client.request(method, url, headers=clerk_admin_headers, **kwargs)
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "building_has_no_grid"
    with pytest.raises(AppError) as error:
        await availability_matrix_service.AvailabilityMatrixInspector.fully_impossible_teacher_ids(
            db_session, organization_id=org.id, building_id=venue_id
        )
    assert error.value.code == "building_has_no_grid"


async def test_saving_building_b_keeps_week_two_marks_in_building_a(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    grids = await _prepare_two_building_grids(async_client, clerk_admin_headers)
    org = await _admin_org(db_session)
    sede = await grid_version_service.read_building(db_session, org.id, None)
    assert sede is not None
    polo_id = grids["polo_id"]
    sede_slot = sorted(grids["sede_blocks"], key=lambda row: row["id"])[0]["id"]
    polo_slot = sorted(grids["polo_blocks"], key=lambda row: row["id"])[0]["id"]
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, name="Prof. Semana 2"
    )
    teacher_id = teacher.id
    teacher.availability_submitted = True
    teacher.availability_alternation_start = date(2026, 9, 1)
    db_session.add_all(
        [
            models.Availability(
                organization_id=org.id,
                teacher_id=teacher_id,
                timeslot_id=sede_slot,
                week=2,
                score=2,
            ),
            models.Availability(
                organization_id=org.id,
                teacher_id=teacher_id,
                timeslot_id=sede_slot,
                week=1,
                score=2,
            ),
        ]
    )
    await db_session.commit()

    response = await async_client.put(
        f"{API}/teachers/{teacher_id}/availability",
        params={"building_id": polo_id},
        json={
            "alternation_start": None,
            "slots": [{"timeslot_id": polo_slot, "week": 1, "score": 0}],
            "lunch": [],
        },
        headers=clerk_admin_headers,
    )
    assert response.status_code == 200, response.text
    db_session.expire_all()
    rows = (
        await db_session.execute(
            select(
                models.Availability.timeslot_id,
                models.Availability.week,
                models.Availability.score,
            ).where(models.Availability.teacher_id == teacher_id)
        )
    ).all()
    assert {(int(slot_id), int(week)): int(score) for slot_id, week, score in rows} == {
        (sede_slot, 1): 2,
        (sede_slot, 2): 2,
        (polo_slot, 1): 0,
    }


async def test_copy_class_availability_uses_source_building_when_building_is_omitted(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    grids = await _prepare_two_building_grids(async_client, clerk_admin_headers)
    org = await _admin_org(db_session)
    sede = await grid_version_service.read_building(db_session, org.id, None)
    assert sede is not None
    polo_id = grids["polo_id"]
    sede_slot = sorted(grids["sede_blocks"], key=lambda row: row["id"])[0]["id"]
    source = await _seed_admin_class(db_session, org.id, building_id=sede.id, name="Turma Origem")
    target = models.Class(
        name="Turma Destino",
        size=20,
        start_year=2025,
        end_year=2028,
        grade_level=10,
        course_id=source.course_id,
        organization_id=org.id,
        building_id=polo_id,
    )
    db_session.add(target)
    await db_session.flush()
    target_id = target.id
    source_id = source.id
    await db_session.commit()
    first = await async_client.put(
        f"{API}/classes/{source_id}/availability",
        params={"building_id": sede.id},
        json={"slots": [{"timeslot_id": sede_slot, "score": 2}]},
        headers=clerk_admin_headers,
    )
    assert first.status_code == 200, first.text

    response = await async_client.post(
        f"{API}/classes/{source_id}/availability/copy",
        json={"target_class_ids": [target_id]},
        headers=clerk_admin_headers,
    )

    assert response.status_code == 200, response.text
    db_session.expire_all()
    rows = (
        await db_session.execute(
            select(models.ClassAvailability.timeslot_id, models.ClassAvailability.score).where(
                models.ClassAvailability.class_id == target_id
            )
        )
    ).all()
    assert {int(slot_id): int(score) for slot_id, score in rows} == {sede_slot: 2}
    refreshed = await db_session.get(models.Class, target_id)
    assert refreshed.availability_submitted is True


# ============================================================
# W10 - CSV EDIFICIO COLUMN
# ============================================================


def _csv_payload(filename: str, content: str) -> dict[str, str]:
    return {
        "filename": filename,
        "content_base64": base64.b64encode(("\ufeff" + content).encode("utf-8")).decode("ascii"),
    }


def _hours(blocks: list[dict]) -> list[str]:
    return sorted({block["start_time"][:5] for block in blocks})


async def _teacher_email(db_session, teacher: models.Teacher) -> str:
    membership = await db_session.get(
        models.OrganizationMembership, teacher.organization_membership_id
    )
    account = await db_session.get(models.User, membership.account_id)
    return account.email


async def test_csv_availability_requires_and_uses_the_edificio_column_with_two_buildings(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    await _prepare_admin_school_settings(async_client, clerk_admin_headers)
    sede = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json=_grid_json("08:00", "10:00", [0]),
        headers=clerk_admin_headers,
    )
    assert sede.status_code == 200, sede.text
    polo = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Polo", "code": "P", "sort_order": 1},
        headers=clerk_admin_headers,
    )
    assert polo.status_code == 201, polo.text
    polo_id = polo.json()["id"]
    segundo = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        params={"building_id": polo_id},
        json=_grid_json("08:00", "10:00", [0]),
        headers=clerk_admin_headers,
    )
    assert segundo.status_code == 200, segundo.text
    org = await _admin_org(db_session)
    building_sede = await grid_version_service.read_building(db_session, org.id, None)
    sede_blocks = (await async_client.get(f"{API}/timeslots/", headers=clerk_admin_headers)).json()
    polo_blocks = (
        await async_client.get(
            f"{API}/timeslots/",
            params={"building_id": polo_id},
            headers=clerk_admin_headers,
        )
    ).json()
    hours = _hours(sede_blocks)
    assert hours == _hours(polo_blocks)
    sede_first = next(
        block
        for block in sede_blocks
        if block["day_of_week"] == 0 and block["start_time"].startswith("08:00")
    )
    polo_first = next(
        block
        for block in polo_blocks
        if block["day_of_week"] == 0 and block["start_time"].startswith("08:00")
    )
    klass = await _seed_admin_class(db_session, org.id, building_id=building_sede.id)
    teacher = await create_teacher_profile(db_session, organization_id=org.id, name="Prof. CSV")
    klass.availability_submitted = True
    db_session.add_all(
        [
            models.ClassAvailability(
                organization_id=org.id,
                class_id=klass.id,
                timeslot_id=sede_first["id"],
                score=2,
            ),
            models.Availability(
                organization_id=org.id,
                teacher_id=teacher.id,
                timeslot_id=sede_first["id"],
                week=1,
                score=2,
            ),
        ]
    )
    teacher.availability_submitted = True
    await db_session.commit()

    # Templates with two grid buildings carry the Edifício column.
    class_template = await async_client.get(
        f"{API}/imports/templates/class_availability", headers=clerk_admin_headers
    )
    assert class_template.status_code == 200, class_template.text
    class_header = class_template.content.decode("utf-8-sig").splitlines()[0]
    assert class_header.startswith("Sigla do curso;Nome da turma;Dia;Edifício;")
    teacher_template = await async_client.get(
        f"{API}/imports/templates/teacher_availability", headers=clerk_admin_headers
    )
    assert teacher_template.status_code == 200, teacher_template.text
    teacher_header = teacher_template.content.decode("utf-8-sig").splitlines()[0]
    assert teacher_header.startswith("Nome do professor;Email do professor;Dia;Edifício;")

    # Missing Edifício column fails validation and writes nothing.
    legacy_header = "Sigla do curso;Nome da turma;Dia;" + ";".join(hours)
    legacy_content = (
        legacy_header
        + "\r\n"
        + "TGEI;Turma Edifícios;Segunda;"
        + ";".join(["Adicionais"] + [""] * (len(hours) - 1))
        + "\r\n"
    )
    missing = await async_client.post(
        f"{API}/imports/validate",
        json={
            "files": {
                "class_availability": _csv_payload(
                    "Cronos_DisponibilidadeTurmas_Template.csv", legacy_content
                )
            }
        },
        headers=clerk_admin_headers,
    )
    assert missing.status_code == 200
    assert missing.json()["can_commit"] is False
    commit_missing = await async_client.post(
        f"{API}/imports/commit",
        json={
            "files": {
                "class_availability": _csv_payload(
                    "Cronos_DisponibilidadeTurmas_Template.csv", legacy_content
                )
            }
        },
        headers=clerk_admin_headers,
    )
    assert commit_missing.status_code == 422
    rows = (
        await db_session.execute(
            select(models.ClassAvailability.timeslot_id, models.ClassAvailability.score).where(
                models.ClassAvailability.class_id == klass.id
            )
        )
    ).all()
    assert {int(slot_id): int(score) for slot_id, score in rows} == {sede_first["id"]: 2}

    # Empty or unknown building codes fail validation.
    def class_csv(building_code: str) -> str:
        content = (
            class_header
            + "\r\n"
            + f"TGEI;Turma Edifícios;Segunda;{building_code};"
            + ";".join(["Adicionais"] + [""] * (len(hours) - 1))
        )
        return content + "\r\n"

    for bad_code in ("", "ZZ"):
        response = await async_client.post(
            f"{API}/imports/validate",
            json={
                "files": {
                    "class_availability": _csv_payload(
                        "Cronos_DisponibilidadeTurmas_Template.csv", class_csv(bad_code)
                    )
                }
            },
            headers=clerk_admin_headers,
        )
        assert response.status_code == 200
        assert response.json()["can_commit"] is False

    # A valid P row writes into Polo's timeslot and preserves the Sede mark.
    valid_class = await async_client.post(
        f"{API}/imports/commit",
        json={
            "files": {
                "class_availability": _csv_payload(
                    "Cronos_DisponibilidadeTurmas_Template.csv", class_csv("P")
                )
            }
        },
        headers=clerk_admin_headers,
    )
    assert valid_class.status_code == 201, valid_class.text
    rows = (
        await db_session.execute(
            select(models.ClassAvailability.timeslot_id, models.ClassAvailability.score).where(
                models.ClassAvailability.class_id == klass.id
            )
        )
    ).all()
    assert {int(slot_id): int(score) for slot_id, score in rows} == {
        sede_first["id"]: 2,
        polo_first["id"]: 0,
    }

    # Teacher CSV with Edifício also writes only into Polo's timeslot.
    email = await _teacher_email(db_session, teacher)
    teacher_content = (
        teacher_header
        + "\r\n"
        + f"Prof. CSV;{email};Segunda;P;"
        + ";".join(["Adicionais"] + [""] * (len(hours) - 1))
        + "\r\n"
    )
    valid_teacher = await async_client.post(
        f"{API}/imports/commit",
        json={
            "files": {
                "teacher_availability": _csv_payload(
                    "Cronos_DisponibilidadeProfessores_Template.csv", teacher_content
                )
            }
        },
        headers=clerk_admin_headers,
    )
    assert valid_teacher.status_code == 201, valid_teacher.text
    teacher_rows = (
        await db_session.execute(
            select(models.Availability.timeslot_id, models.Availability.score).where(
                models.Availability.teacher_id == teacher.id
            )
        )
    ).all()
    assert {int(slot_id): int(score) for slot_id, score in teacher_rows} == {
        sede_first["id"]: 2,
        polo_first["id"]: 0,
    }


async def test_csv_availability_without_edificio_still_works_with_one_building(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    await _prepare_admin_school_settings(async_client, clerk_admin_headers)
    grid = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json=_grid_json("08:00", "10:00", [0]),
        headers=clerk_admin_headers,
    )
    assert grid.status_code == 200, grid.text
    org = await _admin_org(db_session)
    sede = await grid_version_service.read_building(db_session, org.id, None)
    blocks = (await async_client.get(f"{API}/timeslots/", headers=clerk_admin_headers)).json()
    hours = _hours(blocks)
    klass = await _seed_admin_class(db_session, org.id, building_id=sede.id)
    await db_session.commit()

    template = await async_client.get(
        f"{API}/imports/templates/class_availability", headers=clerk_admin_headers
    )
    assert template.status_code == 200, template.text
    header = template.content.decode("utf-8-sig").splitlines()[0]
    assert header == "Sigla do curso;Nome da turma;Dia;" + ";".join(hours)
    content = (
        header
        + "\r\n"
        + "TGEI;Turma Edifícios;Segunda;"
        + ";".join(["Adicionais"] + [""] * (len(hours) - 1))
        + "\r\n"
    )
    commit = await async_client.post(
        f"{API}/imports/commit",
        json={
            "files": {
                "class_availability": _csv_payload(
                    "Cronos_DisponibilidadeTurmas_Template.csv", content
                )
            }
        },
        headers=clerk_admin_headers,
    )
    assert commit.status_code == 201, commit.text
    rows = (
        await db_session.execute(
            select(models.ClassAvailability.timeslot_id, models.ClassAvailability.score).where(
                models.ClassAvailability.class_id == klass.id
            )
        )
    ).all()
    first = next(
        block
        for block in blocks
        if block["day_of_week"] == 0 and block["start_time"].startswith(hours[0])
    )
    assert {int(slot_id): int(score) for slot_id, score in rows} == {first["id"]: 0}


async def test_csv_import_resolves_blocks_when_external_venue_is_first_building(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    org = await _admin_org(db_session)
    first = await grid_version_service.read_building(db_session, org.id, None)
    assert first is not None
    first.has_own_grid = False
    first.sort_order = 0
    first.name = "Piscina"
    first.code = "PISC"
    await db_session.flush()
    grid_building = models.SchoolBuilding(
        organization_id=org.id,
        name="Sede",
        code="E1",
        has_own_grid=True,
        sort_order=1,
    )
    db_session.add(grid_building)
    await db_session.commit()
    await _prepare_admin_school_settings(async_client, clerk_admin_headers)
    regenerate = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        params={"building_id": grid_building.id},
        json=_grid_json("08:00", "10:00", [0]),
        headers=clerk_admin_headers,
    )
    assert regenerate.status_code == 200, regenerate.text
    template = await async_client.get(
        f"{API}/imports/templates/class_availability", headers=clerk_admin_headers
    )
    assert template.status_code == 200, template.text
    header = template.content.decode("utf-8-sig").splitlines()[0]
    assert header.startswith("Sigla do curso;Nome da turma;Dia;")
    hours = header.split(";")[3:]
    assert "08:00" in hours
    klass = await _seed_admin_class(db_session, org.id, building_id=grid_building.id)
    await db_session.commit()
    content = (
        header
        + "\r\n"
        + "TGEI;Turma Edifícios;Segunda;"
        + ";".join(["Adicionais"] + [""] * (len(hours) - 1))
        + "\r\n"
    )
    commit = await async_client.post(
        f"{API}/imports/commit",
        json={
            "files": {
                "class_availability": _csv_payload(
                    "Cronos_DisponibilidadeTurmas_Template.csv", content
                )
            }
        },
        headers=clerk_admin_headers,
    )
    assert commit.status_code == 201, commit.text
    blocks = (
        await async_client.get(
            f"{API}/timeslots/",
            params={"building_id": grid_building.id},
            headers=clerk_admin_headers,
        )
    ).json()
    first_block = next(
        block
        for block in blocks
        if block["day_of_week"] == 0 and block["start_time"].startswith("08:00")
    )
    rows = (
        await db_session.execute(
            select(models.ClassAvailability.timeslot_id, models.ClassAvailability.score).where(
                models.ClassAvailability.class_id == klass.id
            )
        )
    ).all()
    assert {int(slot_id): int(score) for slot_id, score in rows} == {first_block["id"]: 0}


async def test_csv_validation_does_not_warn_all_blank_when_another_building_has_marks(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    grids = await _prepare_two_building_grids(async_client, clerk_admin_headers)
    org = await _admin_org(db_session)
    teacher = await create_teacher_profile(db_session, organization_id=org.id, name="Prof. CSV")
    teacher.availability_submitted = True
    sede_first = sorted(grids["sede_blocks"], key=lambda row: row["id"])[0]
    db_session.add(
        models.Availability(
            organization_id=org.id,
            teacher_id=teacher.id,
            timeslot_id=sede_first["id"],
            week=1,
            score=2,
        )
    )
    await db_session.commit()

    template = await async_client.get(
        f"{API}/imports/templates/teacher_availability", headers=clerk_admin_headers
    )
    assert template.status_code == 200, template.text
    lines = template.content.decode("utf-8-sig").splitlines()
    header = lines[0]
    assert "Edifício" in header
    polo_line = next(line for line in lines[1:] if line.split(";")[3] == "P")
    cells = polo_line.split(";")
    blank_row = ";".join([*cells[:4], *([""] * (len(cells) - 4))])
    content = header + "\r\n" + blank_row + "\r\n"

    validation = await async_client.post(
        f"{API}/imports/validate",
        json={
            "files": {
                "teacher_availability": _csv_payload(
                    "Cronos_DisponibilidadeProfessores_Template.csv", content
                )
            }
        },
        headers=clerk_admin_headers,
    )

    assert validation.status_code == 200, validation.text
    payload = validation.json()
    assert payload["can_commit"] is True
    assert payload["preview"]["counts"]["teacher_availability"] == 1
    assert "all_blocks_blank" not in {issue["code"] for issue in payload["issues"]}


# ============================================================
# W18 / F3-R20 - SUBSTITUTE TRAVEL EXCLUSION
# ============================================================


async def _travel_school(
    db_session,
    *,
    key: str,
    travel_minutes: int = 30,
    lunch_window: tuple[time, time, int] | None = None,
) -> dict:
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"{key}-admin",
        clerk_org_id=f"{key}-org",
    )
    organization_id = seed.organization.id
    sede = await grid_version_service.read_building(db_session, organization_id, None)
    assert sede is not None
    polo = await _add_building(db_session, organization_id, name="Polo", code="P")
    seed.class_.building_id = polo.id
    seed.room.building_id = polo.id
    room_sede = models.Room(
        name="Sala Sede",
        capacity=25,
        organization_id=organization_id,
        room_type_id=seed.room.room_type_id,
        building_id=sede.id,
    )
    db_session.add(room_sede)
    await db_session.flush()
    class_sede = models.Class(
        name="Turma Sede",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=organization_id,
        building_id=sede.id,
    )
    db_session.add(class_sede)
    await db_session.flush()
    candidate = await create_teacher_profile(
        db_session, organization_id=organization_id, name="Prof. Candidato"
    )
    subject_substitute = models.Subject(
        name="Substituto S11",
        organization_id=organization_id,
        room_type_id=seed.subject.room_type_id,
    )
    subject_own = models.Subject(
        name="Própria S11",
        organization_id=organization_id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add_all([subject_substitute, subject_own])
    await db_session.flush()
    module_substitute = models.Module(
        organization_id=organization_id,
        subject_id=subject_substitute.id,
        name="Mod Substituto",
        required_minutes=300,
        order=1,
    )
    module_own = models.Module(
        organization_id=organization_id,
        subject_id=subject_own.id,
        name="Mod Própria",
        required_minutes=300,
        order=1,
    )
    db_session.add_all([module_substitute, module_own])
    await db_session.flush()
    assignment_substitute = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject_substitute.id,
        teacher_id=candidate.id,
    )
    assignment_own = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=class_sede.id,
        subject_id=subject_own.id,
        teacher_id=candidate.id,
    )
    db_session.add_all([assignment_substitute, assignment_own])
    await db_session.flush()
    db_session.add_all(
        [
            CurricularRequirement(
                organization_id=organization_id,
                assignment_id=assignment_substitute.id,
                module_id=module_substitute.id,
                sequence=1,
                required_minutes=300,
            ),
            CurricularRequirement(
                organization_id=organization_id,
                assignment_id=assignment_own.id,
                module_id=module_own.id,
                sequence=1,
                required_minutes=300,
            ),
        ]
    )
    settings_row = models.OrganizationGridSettings(
        organization_id=organization_id,
        travel_minutes=travel_minutes,
        lunch_window_start=lunch_window[0] if lunch_window else None,
        lunch_window_end=lunch_window[1] if lunch_window else None,
        lunch_min_duration_minutes=lunch_window[2] if lunch_window else None,
    )
    db_session.add(settings_row)
    version = await add_version(db_session, seed)
    await db_session.flush()
    return {
        "seed": seed,
        "org_id": organization_id,
        "sede": sede,
        "polo": polo,
        "version": version,
        "room_sede": room_sede,
        "room_polo": seed.room,
        "class_sede": class_sede,
        "subject_own": subject_own,
        "candidate": candidate,
        "assignment_substitute": assignment_substitute,
        "assignment_own": assignment_own,
    }


async def _create_occurrence(school: dict) -> tuple:
    seed = school["seed"]
    occurrence_start, occurrence_end = school["occurrence"]
    occurrence_lesson = await add_lesson(
        db_session=school["db"],
        seed=seed,
        version=school["version"],
        stable_key="occ",
        school_date=school["date"],
        start=occurrence_start,
        end=occurrence_end,
        room_id=school.get("occurrence_room_id", school["room_polo"].id),
    )
    own_lessons = []
    for index, (start, end) in enumerate(school["own_lessons"]):
        own_lessons.append(
            await add_lesson(
                db_session=school["db"],
                seed=seed,
                version=school["version"],
                stable_key=f"own-{index}",
                school_date=school["date"],
                start=start,
                end=end,
                room_id=school.get("own_room_id", school["room_sede"].id),
                assignment_id=school["assignment_own"].id,
            )
        )
    await record_lesson_log(
        school["db"],
        school["org_id"],
        membership_id=seed.membership.id,
        lesson_id=occurrence_lesson.id,
        status="OCCURRENCE",
        summary="Falta para substituição.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    return occurrence_lesson, own_lessons


async def _diagnose_occurrence(school: dict, occurrence_lesson) -> tuple:
    seed = school["seed"]
    page = await occurrences_v1.list_occurrences(
        school["db"], school["org_id"], class_id=seed.class_.id
    )
    item = next(row for row in page["items"] if row["lesson_db_id"] == occurrence_lesson.id)
    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        school["db"], school["org_id"], item["id"]
    )
    candidate = next(
        row for row in diagnostics["candidates"] if row["teacher_id"] == school["candidate"].id
    )
    return item, candidate


async def _diagnose_candidate(school: dict) -> dict:
    occurrence_lesson, _own_lessons = await _create_occurrence(school)
    _item, candidate = await _diagnose_occurrence(school, occurrence_lesson)
    return candidate


async def _lesson_log_id(db_session, lesson_id: int) -> int:
    return await db_session.scalar(
        select(SchedulerLessonLogV1.id).where(SchedulerLessonLogV1.lesson_id == lesson_id)
    )


async def _other_teacher_assignment(db_session, school: dict) -> tuple:
    other = await create_teacher_profile(
        db_session, organization_id=school["org_id"], name="Prof. Outro"
    )
    assignment = CurricularAssignment(
        organization_id=school["org_id"],
        school_year_id=school["seed"].year.id,
        class_id=school["class_sede"].id,
        subject_id=school["subject_own"].id,
        teacher_id=other.id,
    )
    db_session.add(assignment)
    await db_session.flush()
    return other, assignment


async def test_substitute_candidate_without_travel_time_is_excluded(db_session):
    school = await _travel_school(db_session, key="travel-short")
    school["db"] = db_session
    school["date"] = MONDAY
    school["own_lessons"] = [_local_interval(MONDAY, time(11, 25), time(12, 25))]
    school["occurrence"] = _local_interval(MONDAY, time(12, 30), time(13, 30))
    await db_session.commit()

    candidate = await _diagnose_candidate(school)

    assert candidate["eligible"] is False
    assert "travel" in {row["code"] for row in candidate["exclusions"]}


async def test_substitute_candidate_with_travel_and_lunch_time_is_eligible(db_session):
    school = await _travel_school(
        db_session,
        key="travel-ok",
        lunch_window=(time(12, 0), time(14, 0), 60),
    )
    school["db"] = db_session
    school["date"] = MONDAY
    school["own_lessons"] = [_local_interval(MONDAY, time(11, 25), time(12, 25))]
    school["occurrence"] = _local_interval(MONDAY, time(13, 55), time(14, 55))
    await db_session.commit()

    candidate = await _diagnose_candidate(school)

    assert candidate["eligible"] is True
    assert candidate["exclusions"] == []


async def test_substitute_candidate_whose_lunch_and_travel_do_not_fit_is_excluded(db_session):
    school = await _travel_school(
        db_session,
        key="travel-lunch-short",
        lunch_window=(time(12, 0), time(14, 0), 60),
    )
    school["db"] = db_session
    school["date"] = MONDAY
    school["own_lessons"] = [_local_interval(MONDAY, time(11, 25), time(12, 25))]
    school["occurrence"] = _local_interval(MONDAY, time(13, 25), time(14, 25))
    await db_session.commit()

    candidate = await _diagnose_candidate(school)

    assert candidate["eligible"] is False
    assert "travel" in {row["code"] for row in candidate["exclusions"]}


async def test_substitute_candidate_with_two_building_switches_is_excluded(db_session):
    school = await _travel_school(db_session, key="travel-return")
    school["db"] = db_session
    school["date"] = MONDAY
    school["own_lessons"] = [
        _local_interval(MONDAY, time(9, 0), time(10, 0)),
        _local_interval(MONDAY, time(13, 0), time(14, 0)),
    ]
    school["occurrence"] = _local_interval(MONDAY, time(11, 0), time(12, 0))
    await db_session.commit()

    candidate = await _diagnose_candidate(school)

    assert candidate["eligible"] is False
    assert "travel" in {row["code"] for row in candidate["exclusions"]}


async def test_substitute_candidate_overlapping_active_substitution_in_other_building_is_excluded(
    db_session,
):
    school = await _travel_school(db_session, key="travel-active-overlap")
    school["db"] = db_session
    school["date"] = MONDAY
    school["own_lessons"] = []
    school["occurrence"] = _local_interval(MONDAY, time(11, 30), time(12, 30))
    school["seed"].class_.building_id = school["sede"].id
    school["occurrence_room_id"] = school["room_sede"].id
    await db_session.flush()
    _sede_version, _sede_slots = await _add_grid(
        db_session,
        school["org_id"],
        school["sede"].id,
        {"proposed": (0, time(11, 30), time(12, 30))},
    )
    _polo_version, polo_slots = await _add_grid(
        db_session,
        school["org_id"],
        school["polo"].id,
        {"block": (0, time(11, 0), time(12, 0))},
    )
    _other, assignment_other = await _other_teacher_assignment(db_session, school)
    source_start, source_end = _local_interval(MONDAY, time(14, 0), time(15, 0))
    source_lesson = await add_lesson(
        db_session,
        school["seed"],
        school["version"],
        stable_key="source",
        school_date=MONDAY,
        start=source_start,
        end=source_end,
        room_id=school["room_sede"].id,
        assignment_id=assignment_other.id,
    )
    await record_lesson_log(
        db_session,
        school["org_id"],
        membership_id=school["seed"].membership.id,
        lesson_id=source_lesson.id,
        status="OCCURRENCE",
        summary="Aula substituída.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    source_log_id = await _lesson_log_id(db_session, source_lesson.id)
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=school["org_id"],
            origin_kind=models.OperationalBlockOrigin.V1,
            source_occurrence_revision=1,
            source_v1_lesson_log_id=source_log_id,
            substitute_curricular_assignment_id=school["assignment_own"].id,
            date=MONDAY,
            timeslot_id=polo_slots["block"].id,
            room_id=school["room_polo"].id,
            class_id=school["class_sede"].id,
            teacher_id=school["candidate"].id,
            subject_id=school["subject_own"].id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.flush()
    occurrence_lesson, _own_lessons = await _create_occurrence(school)

    _item, candidate = await _diagnose_occurrence(school, occurrence_lesson)

    assert candidate["eligible"] is False
    assert {row["code"] for row in candidate["exclusions"]} == {"operational_conflict"}


async def test_substitute_candidate_ignores_replaced_planned_lesson_in_other_building(db_session):
    school = await _travel_school(db_session, key="travel-replaced")
    school["db"] = db_session
    school["date"] = MONDAY
    school["own_lessons"] = [_local_interval(MONDAY, time(9, 0), time(10, 0))]
    school["occurrence"] = _local_interval(MONDAY, time(10, 15), time(11, 15))
    _sede_version, sede_slots = await _add_grid(
        db_session,
        school["org_id"],
        school["sede"].id,
        {"own": (0, time(9, 0), time(10, 0))},
    )
    occurrence_lesson, own_lessons = await _create_occurrence(school)
    await record_lesson_log(
        db_session,
        school["org_id"],
        membership_id=school["seed"].membership.id,
        lesson_id=own_lessons[0].id,
        status="OCCURRENCE",
        summary="Substituída por outro docente.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    own_log_id = await _lesson_log_id(db_session, own_lessons[0].id)
    other, assignment_other = await _other_teacher_assignment(db_session, school)
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=school["org_id"],
            origin_kind=models.OperationalBlockOrigin.V1,
            source_occurrence_revision=1,
            source_v1_lesson_log_id=own_log_id,
            substitute_curricular_assignment_id=assignment_other.id,
            date=MONDAY,
            timeslot_id=sede_slots["own"].id,
            room_id=school["room_sede"].id,
            class_id=school["class_sede"].id,
            teacher_id=other.id,
            subject_id=school["subject_own"].id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.flush()

    _item, candidate = await _diagnose_occurrence(school, occurrence_lesson)

    assert candidate["eligible"] is True
    assert candidate["exclusions"] == []
