"""Contracts for per-building grids and new-grid availability marks (S9: W14, W25).

Covers building scoping of grid versions/timeslots (F3-R16), building tenant
isolation (F3-R17), buildings without their own grid (F3-D05), the optional
building default (W14), travel minutes change recording (W19) and the W25 marks
on blocks that a new grid does not copy (F3-R35, F3-D19, F3-R25).
"""

from datetime import date, time

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app import models, schemas
from app.config import settings
from app.core.exceptions import AppError
from app.scheduler.infrastructure import operations
from app.services import (
    grid_change_service,
    grid_version_service,
    settings_service,
    timeslot_service,
)
from tests._support.db_fixtures import create_org_and_user, create_teacher_profile
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
)

API = settings.API_V1_STR


def _bulk(**changes) -> schemas.TimeslotBulkCreate:
    payload = {
        "start_time": "09:00",
        "end_time": "10:50",
        "slot_duration_minutes": 50,
        "break_duration_minutes": 10,
        "break_overrides": [],
        "days_of_week": [0],
    }
    payload.update(changes)
    return schemas.TimeslotBulkCreate(**payload)


def _bulk_json(**changes) -> dict:
    return _bulk(**changes).model_dump(mode="json")


def _command(timeslots: schemas.TimeslotBulkCreate) -> schemas.GridConfigurationCommand:
    return schemas.GridConfigurationCommand(
        grid_settings=schemas.OrganizationGridSettingsUpsert(),
        timeslots=timeslots,
    )


async def _grid_school(db_session, *, key: str):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"{key}-admin",
        clerk_org_id=f"{key}-org",
    )
    await settings_service.upsert_settings(
        db_session,
        seed.organization.id,
        schemas.OrganizationSettingsUpsert(
            school_start_date=date(2026, 9, 1),
            school_hard_end_date=date(2027, 7, 31),
            preferred_end_date=date(2027, 6, 30),
            repair_stability_window_days=0,
        ),
    )
    await settings_service.save_and_regenerate_grid(
        db_session,
        seed.organization.id,
        _command(_bulk()),
    )
    schedule_version = await add_version(db_session, seed, status="ACTIVE")
    await db_session.flush()
    return seed, schedule_version


async def _add_building(
    db_session,
    organization_id: int,
    *,
    name: str,
    code: str,
    sort_order: int = 1,
    has_own_grid: bool = True,
) -> models.SchoolBuilding:
    building = models.SchoolBuilding(
        organization_id=organization_id,
        name=name,
        code=code,
        has_own_grid=has_own_grid,
        sort_order=sort_order,
    )
    db_session.add(building)
    await db_session.flush()
    return building


async def _submitted_teacher(
    db_session,
    organization_id: int,
    *,
    name: str,
    submitted: bool = True,
    alternation_start: date | None = None,
) -> models.Teacher:
    teacher = await create_teacher_profile(db_session, organization_id=organization_id, name=name)
    teacher.availability_submitted = submitted
    teacher.availability_alternation_start = alternation_start
    await db_session.flush()
    return teacher


async def _extra_class(
    db_session,
    *,
    organization_id: int,
    building_id: int,
    course_id: int,
    name: str,
    submitted: bool = True,
) -> models.Class:
    school_class = models.Class(
        name=name,
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=course_id,
        organization_id=organization_id,
        building_id=building_id,
        availability_submitted=submitted,
    )
    db_session.add(school_class)
    await db_session.flush()
    return school_class


async def _active_blocks(db_session, organization_id: int, building_id: int):
    version = await grid_version_service.get_active_grid_version(
        db_session, organization_id, building_id=building_id
    )
    assert version is not None
    blocks = await grid_version_service.get_version_blocks(db_session, organization_id, version.id)
    return version, blocks


async def _teacher_marks(db_session, organization_id: int, teacher_id: int, slot_ids):
    rows = (
        await db_session.scalars(
            select(models.Availability).where(
                models.Availability.organization_id == organization_id,
                models.Availability.teacher_id == teacher_id,
                models.Availability.timeslot_id.in_(slot_ids),
            )
        )
    ).all()
    return {(row.timeslot_id, row.week): row.score for row in rows}


async def _class_marks(db_session, organization_id: int, class_id: int, slot_ids):
    rows = (
        await db_session.scalars(
            select(models.ClassAvailability).where(
                models.ClassAvailability.organization_id == organization_id,
                models.ClassAvailability.class_id == class_id,
                models.ClassAvailability.timeslot_id.in_(slot_ids),
            )
        )
    ).all()
    return {row.timeslot_id: row.score for row in rows}


# ============================================================
# W14 - DEFAULT BUILDING AND PER-BUILDING ENDPOINTS
# ============================================================
async def test_grid_endpoints_default_to_the_first_building_and_keep_buildings_separate(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    first = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json={
            "grid_settings": {},
            "timeslots": _bulk_json(start_time="09:00", end_time="09:50", break_duration_minutes=0),
        },
        headers=clerk_admin_headers,
    )
    assert first.status_code == 200, first.text

    polo = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Polo", "code": "P", "sort_order": 1},
        headers=clerk_admin_headers,
    )
    assert polo.status_code == 201, polo.text
    polo_id = polo.json()["id"]

    second = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        params={"building_id": polo_id},
        json={
            "grid_settings": {},
            "timeslots": _bulk_json(
                start_time="14:00",
                end_time="14:50",
                break_duration_minutes=0,
                days_of_week=[1],
            ),
        },
        headers=clerk_admin_headers,
    )
    assert second.status_code == 200, second.text

    default_blocks = (
        await async_client.get(f"{API}/timeslots/", headers=clerk_admin_headers)
    ).json()
    assert [(row["day_of_week"], row["start_time"][:5]) for row in default_blocks] == [(0, "09:00")]
    polo_blocks = (
        await async_client.get(
            f"{API}/timeslots/", params={"building_id": polo_id}, headers=clerk_admin_headers
        )
    ).json()
    assert [(row["day_of_week"], row["start_time"][:5]) for row in polo_blocks] == [(1, "14:00")]

    default_range = (
        await async_client.get(
            f"{API}/timeslots/range",
            params={"from_date": "2026-09-21", "to_date": "2026-09-27"},
            headers=clerk_admin_headers,
        )
    ).json()
    assert [row["start_time"][:5] for row in default_range["days"][0]["blocks"]] == ["09:00"]
    polo_range = (
        await async_client.get(
            f"{API}/timeslots/range",
            params={
                "from_date": "2026-09-21",
                "to_date": "2026-09-27",
                "building_id": polo_id,
            },
            headers=clerk_admin_headers,
        )
    ).json()
    assert [row["start_time"][:5] for row in polo_range["days"][1]["blocks"]] == ["14:00"]
    organization_id = polo.json()["organization_id"]
    course = models.Course(name="Curso", abbreviation="C", organization_id=organization_id)
    db_session.add(course)
    await db_session.flush()
    class_ = models.Class(
        name="A",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=course.id,
        building_id=polo_id,
        organization_id=organization_id,
    )
    db_session.add(class_)
    await db_session.commit()
    class_range = (
        await async_client.get(
            f"{API}/timeslots/range",
            params={"from_date": "2026-09-21", "to_date": "2026-09-27", "class_id": class_.id},
            headers=clerk_admin_headers,
        )
    ).json()
    assert class_range == polo_range

    default_config = (
        await async_client.get(f"{API}/school/grid-configuration/", headers=clerk_admin_headers)
    ).json()
    polo_config = (
        await async_client.get(
            f"{API}/school/grid-configuration/",
            params={"building_id": polo_id},
            headers=clerk_admin_headers,
        )
    ).json()
    assert default_config["source"] == "VERSION"
    assert polo_config["source"] == "VERSION"
    assert default_config["configuration"]["opening_time"] == "09:00"
    assert polo_config["configuration"]["opening_time"] == "14:00"
    assert default_config["version_id"] != polo_config["version_id"]

    # Regenerating without a building keeps the first building and leaves Polo untouched.
    updated = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json={
            "grid_settings": {},
            "timeslots": _bulk_json(start_time="08:00", end_time="08:50", break_duration_minutes=0),
        },
        headers=clerk_admin_headers,
    )
    assert updated.status_code == 200, updated.text
    default_after = (
        await async_client.get(f"{API}/timeslots/", headers=clerk_admin_headers)
    ).json()
    polo_after = (
        await async_client.get(
            f"{API}/timeslots/", params={"building_id": polo_id}, headers=clerk_admin_headers
        )
    ).json()
    assert [row["start_time"][:5] for row in default_after] == ["08:00"]
    assert [row["start_time"][:5] for row in polo_after] == ["14:00"]

    org_id = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )
    default_version = await grid_version_service.get_active_grid_version(db_session, org_id)
    polo_version = await grid_version_service.get_active_grid_version(
        db_session, org_id, building_id=polo_id
    )
    assert default_version is not None and polo_version is not None
    assert default_version.configuration_json["opening_time"] == "08:00"
    assert polo_version.configuration_json["opening_time"] == "14:00"


# ============================================================
# F3-R16 - GRID CHANGE IN POLO LEAVES SEDE UNTOUCHED
# ============================================================
async def test_f3_r16_polo_grid_mutations_leave_sede_grid_marks_and_lessons_untouched(db_session):
    seed, schedule_version = await _grid_school(db_session, key="r16")
    org_id = seed.organization.id
    sede = await grid_version_service.read_building(db_session, org_id, None)
    assert sede is not None
    polo = await _add_building(db_session, org_id, name="Polo", code="P")

    await settings_service.save_and_regenerate_grid(
        db_session,
        org_id,
        _command(
            _bulk(
                start_time="14:00",
                end_time="14:50",
                break_duration_minutes=0,
                days_of_week=[1],
            )
        ),
        building_id=polo.id,
    )

    sede_version, sede_blocks = await _active_blocks(db_session, org_id, sede.id)
    polo_version, polo_blocks = await _active_blocks(db_session, org_id, polo.id)
    assert sede_version.building_id == sede.id
    assert polo_version.building_id == polo.id

    sede_pending = models.GridVersion(
        organization_id=org_id,
        building_id=sede.id,
        effective_date=date(2027, 1, 4),
        state=models.GridVersionState.PENDING,
        configuration_json={"source": "sede-proposal"},
    )
    db_session.add(sede_pending)
    await db_session.flush()
    db_session.add(
        models.Timeslot(
            organization_id=org_id,
            grid_version_id=sede_pending.id,
            day_of_week=0,
            start_time=time(8, 0),
            end_time=time(8, 50),
        )
    )
    await db_session.flush()
    sede_pending_blocks = await grid_version_service.get_version_blocks(
        db_session, org_id, sede_pending.id
    )

    teacher = await _submitted_teacher(db_session, org_id, name="Sede Teacher")
    seed.class_.availability_submitted = True
    db_session.add_all(
        [
            models.Availability(
                organization_id=org_id,
                teacher_id=teacher.id,
                timeslot_id=sede_blocks[0].id,
                week=1,
                score=2,
            ),
            models.ClassAvailability(
                organization_id=org_id,
                class_id=seed.class_.id,
                timeslot_id=sede_blocks[0].id,
                score=2,
            ),
        ]
    )
    lesson_date = date(2027, 5, 3)
    start, end = lesson_interval(lesson_date, 9)
    lesson = await add_lesson(
        db_session,
        seed,
        schedule_version,
        stable_key="1",
        school_date=lesson_date,
        start=start,
        end=end,
    )
    await db_session.flush()

    def grid_snapshot(version, blocks):
        return (
            version.id,
            version.building_id,
            version.state,
            version.effective_date,
            version.configuration_json,
            sorted(
                (block.id, block.day_of_week, block.start_time, block.end_time) for block in blocks
            ),
        )

    def mark_snapshot(rows):
        return sorted(
            (
                (row.teacher_id, row.timeslot_id, row.week, row.score)
                if isinstance(row, models.Availability)
                else (row.class_id, row.timeslot_id, 1, row.score)
            )
            for row in rows
        )

    async def sede_state():
        version = await db_session.get(models.GridVersion, sede_version.id)
        await db_session.refresh(version)
        blocks = await grid_version_service.get_version_blocks(db_session, org_id, version.id)
        pending = await db_session.get(models.GridVersion, sede_pending.id)
        await db_session.refresh(pending)
        pending_blocks = await grid_version_service.get_version_blocks(
            db_session, org_id, pending.id
        )
        availabilities = (
            await db_session.scalars(
                select(models.Availability).where(
                    models.Availability.organization_id == org_id,
                    models.Availability.timeslot_id.in_({block.id for block in blocks}),
                )
            )
        ).all()
        class_availabilities = (
            await db_session.scalars(
                select(models.ClassAvailability).where(
                    models.ClassAvailability.organization_id == org_id,
                    models.ClassAvailability.timeslot_id.in_({block.id for block in blocks}),
                )
            )
        ).all()
        stored_lesson = await db_session.get(type(lesson), lesson.id)
        await db_session.refresh(stored_lesson)
        return {
            "version": grid_snapshot(version, blocks),
            "pending": grid_snapshot(pending, pending_blocks),
            "availability": mark_snapshot(availabilities),
            "class_availability": mark_snapshot(class_availabilities),
            "lesson": (
                stored_lesson.id,
                stored_lesson.version_id,
                stored_lesson.school_date,
                stored_lesson.starts_at,
                stored_lesson.ends_at,
                stored_lesson.room_id,
                stored_lesson.teacher_id,
            ),
        }

    before = await sede_state()
    assert before["version"] == grid_snapshot(sede_version, sede_blocks)
    assert before["pending"] == grid_snapshot(sede_pending, sede_pending_blocks)
    assert len(before["availability"]) == 1
    assert len(before["class_availability"]) == 1

    # Regenerate Polo while Sede has a pending version, active grid and marks.
    await settings_service.save_and_regenerate_grid(
        db_session,
        org_id,
        _command(
            _bulk(
                start_time="10:00",
                end_time="10:50",
                break_duration_minutes=0,
                days_of_week=[2],
            )
        ),
        building_id=polo.id,
    )
    assert await sede_state() == before

    # Propose a grid change in Polo with a new day; Sede pending/grid marks survive.
    proposed = _bulk(
        start_time="10:00",
        end_time="10:50",
        break_duration_minutes=0,
        days_of_week=[2, 3],
    )
    preview = await grid_change_service.preview_grid_change(
        db_session,
        org_id,
        schemas.GridChangePreviewRequest(timeslots=proposed),
        building_id=polo.id,
    )
    assert preview.can_propose is True
    assert preview.pending_grid_version_id is None
    assert preview.blockers == []
    response = await grid_change_service.propose_grid_change(
        db_session,
        org_id,
        schemas.GridChangeProposeRequest(timeslots=proposed, fingerprint=preview.fingerprint),
        membership_id=seed.membership.id,
        building_id=polo.id,
    )

    assert await sede_state() == before
    polo_pending = await grid_change_service.pending_grid_change(
        db_session, org_id, building_id=polo.id
    )
    assert polo_pending is not None
    assert polo_pending.grid_version_id == response.grid_version_id
    polo_pending_version = await grid_version_service.get_grid_version(
        db_session, org_id, response.grid_version_id
    )
    assert polo_pending_version is not None
    assert polo_pending_version.building_id == polo.id
    assert polo_pending_version.state == models.GridVersionState.PENDING

    sede_pending_view = await grid_change_service.pending_grid_change(
        db_session, org_id, building_id=sede.id
    )
    assert sede_pending_view is not None
    assert sede_pending_view.grid_version_id == sede_pending.id
    resolved_sede = await grid_version_service.resolve_grid(
        db_session, org_id, date(2027, 5, 3), building_id=sede.id
    )
    assert resolved_sede.version is not None
    assert resolved_sede.version.id == sede_version.id
    assert [block.id for block in resolved_sede.blocks] == [block.id for block in sede_blocks]
    assert polo_blocks != sede_blocks


# ============================================================
# F3-R17 - FOREIGN BUILDING IS NOT FOUND
# ============================================================
async def test_f3_r17_foreign_building_is_not_found_across_grid_endpoints(
    async_client: AsyncClient, db_session
):
    org_a, _ = await create_org_and_user(
        db_session,
        clerk_user_id="grid_iso_a",
        email="grid_iso_a@test.pt",
        role="admin",
        org_name="Escola A",
        clerk_org_id="org_grid_iso_a",
    )
    org_b, _ = await create_org_and_user(
        db_session,
        clerk_user_id="grid_iso_b",
        email="grid_iso_b@test.pt",
        role="admin",
        org_name="Escola B",
        clerk_org_id="org_grid_iso_b",
    )
    await db_session.commit()
    headers_a = {"Authorization": "Bearer test_grid_iso_a"}
    building_a = (await async_client.get(f"{API}/buildings/", headers=headers_a)).json()[0]
    building_b = (
        await async_client.get(
            f"{API}/buildings/", headers={"Authorization": "Bearer test_grid_iso_b"}
        )
    ).json()[0]
    assert building_a["organization_id"] != building_b["organization_id"]
    foreign_id = building_b["id"]

    requests = [
        ("get", f"{API}/timeslots/", {"params": {"building_id": foreign_id}}),
        (
            "get",
            f"{API}/timeslots/range",
            {
                "params": {
                    "from_date": "2026-09-21",
                    "to_date": "2026-09-27",
                    "building_id": foreign_id,
                }
            },
        ),
        ("get", f"{API}/school/grid-configuration/", {"params": {"building_id": foreign_id}}),
        ("get", f"{API}/school/grid-settings/", {"params": {"building_id": foreign_id}}),
        (
            "post",
            f"{API}/school/grid-settings/",
            {"params": {"building_id": foreign_id}, "json": {"travel_minutes": 25}},
        ),
        (
            "post",
            f"{API}/school/grid-settings/regenerate",
            {
                "params": {"building_id": foreign_id},
                "json": {"grid_settings": {}, "timeslots": _bulk_json()},
            },
        ),
        (
            "post",
            f"{API}/school/grid-changes/preview",
            {"params": {"building_id": foreign_id}, "json": {"timeslots": _bulk_json()}},
        ),
        (
            "post",
            f"{API}/school/grid-changes",
            {
                "params": {"building_id": foreign_id},
                "json": {
                    "timeslots": _bulk_json(),
                    "fingerprint": "0" * 64,
                    "decisions": [],
                },
            },
        ),
        ("get", f"{API}/school/grid-changes/pending", {"params": {"building_id": foreign_id}}),
    ]
    for method, url, kwargs in requests:
        response = await getattr(async_client, method)(url, headers=headers_a, **kwargs)
        assert response.status_code == 404, (url, response.status_code, response.text)
        assert response.json()["detail"]["code"] == "resource_not_found", url

    # No state from org A or B was created through the crossed requests.
    assert (
        await db_session.scalar(
            select(models.OrganizationGridSettings.id).where(
                models.OrganizationGridSettings.organization_id == org_a.id
            )
        )
        is None
    )
    for organization_id in (org_a.id, org_b.id):
        assert (
            await db_session.scalar(
                select(models.GridVersion.id).where(
                    models.GridVersion.organization_id == organization_id
                )
            )
            is None
        )

    with pytest.raises(AppError) as excinfo:
        await grid_version_service.resolve_grid(
            db_session, org_a.id, date(2026, 10, 5), building_id=foreign_id
        )
    assert excinfo.value.kind == "not_found"
    assert excinfo.value.code == "resource_not_found"
    with pytest.raises(AppError) as excinfo:
        await grid_version_service.ensure_active_grid_version(
            db_session, org_a.id, building_id=foreign_id
        )
    assert excinfo.value.kind == "not_found"


# ============================================================
# F3-D05 - BUILDING WITHOUT ITS OWN GRID
# ============================================================
async def test_f3_d05_building_without_own_grid_rejects_grid_mutations(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    base = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        json={
            "grid_settings": {},
            "timeslots": _bulk_json(start_time="09:00", end_time="09:50", break_duration_minutes=0),
        },
        headers=clerk_admin_headers,
    )
    assert base.status_code == 200, base.text
    external = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Piscina", "code": "PISC", "has_own_grid": False, "sort_order": 2},
        headers=clerk_admin_headers,
    )
    assert external.status_code == 201, external.text
    external_id = external.json()["id"]

    # Reading the external venue grid returns no blocks, never the first building's grid.
    external_timeslots = await async_client.get(
        f"{API}/timeslots/",
        params={"building_id": external_id},
        headers=clerk_admin_headers,
    )
    assert external_timeslots.status_code == 200
    assert external_timeslots.json() == []

    regenerate = await async_client.post(
        f"{API}/school/grid-settings/regenerate",
        params={"building_id": external_id},
        json={"grid_settings": {}, "timeslots": _bulk_json(days_of_week=[2])},
        headers=clerk_admin_headers,
    )
    assert regenerate.status_code == 422, regenerate.text
    assert regenerate.json()["detail"]["code"] == "building_has_no_grid"

    preview = await async_client.post(
        f"{API}/school/grid-changes/preview",
        params={"building_id": external_id},
        json={"timeslots": _bulk_json()},
        headers=clerk_admin_headers,
    )
    assert preview.status_code == 422, preview.text
    assert preview.json()["detail"]["code"] == "building_has_no_grid"

    org_id = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )
    with pytest.raises(AppError) as excinfo:
        await grid_version_service.ensure_active_grid_version(
            db_session, org_id, building_id=external_id
        )
    assert excinfo.value.kind == "validation"
    assert excinfo.value.code == "building_has_no_grid"
    with pytest.raises(AppError) as excinfo:
        await timeslot_service.preflight_grid_regeneration(
            db_session, _bulk(), org_id, building_id=external_id
        )
    assert excinfo.value.code == "building_has_no_grid"
    with pytest.raises(AppError) as excinfo:
        await settings_service.save_and_regenerate_grid(
            db_session,
            org_id,
            _command(_bulk(days_of_week=[2])),
            building_id=external_id,
        )
    assert excinfo.value.code == "building_has_no_grid"
    with pytest.raises(AppError) as excinfo:
        await timeslot_service.create_timeslot(
            db_session,
            schemas.TimeslotCreate(day_of_week=3, start_time=time(9, 0), end_time=time(9, 50)),
            org_id,
            building_id=external_id,
        )
    assert excinfo.value.code == "building_has_no_grid"
    with pytest.raises(AppError) as excinfo:
        await grid_change_service.propose_grid_change(
            db_session,
            org_id,
            schemas.GridChangeProposeRequest(timeslots=_bulk(), fingerprint="0" * 64),
            membership_id=1,
            building_id=external_id,
        )
    assert excinfo.value.code == "building_has_no_grid"

    resolved = await grid_version_service.resolve_grid(
        db_session, org_id, date(2026, 10, 5), building_id=external_id
    )
    assert resolved.version is None
    assert resolved.blocks == ()
    assert (
        await db_session.scalar(
            select(models.GridVersion.id).where(
                models.GridVersion.organization_id == org_id,
                models.GridVersion.building_id == external_id,
            )
        )
        is None
    )
    assert (
        await db_session.scalar(
            select(models.Timeslot.id)
            .join(
                models.GridVersion,
                (models.GridVersion.organization_id == models.Timeslot.organization_id)
                & (models.GridVersion.id == models.Timeslot.grid_version_id),
            )
            .where(
                models.GridVersion.organization_id == org_id,
                models.GridVersion.building_id == external_id,
            )
        )
        is None
    )


# ============================================================
# W19 - TRAVEL MINUTES SETTING
# ============================================================
async def test_w19_travel_minutes_persists_and_records_future_impacting_change(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    org_id = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )
    db_session.add(
        models.SchedulerSchoolYear(
            organization_id=org_id,
            label="2026/2027",
            start_date=date(2026, 9, 1),
            hard_end_date=date(2027, 7, 15),
            timezone="Europe/Lisbon",
        )
    )
    await db_session.commit()

    created = await async_client.post(
        f"{API}/school/grid-settings/",
        json={"travel_minutes": 40},
        headers=clerk_admin_headers,
    )
    assert created.status_code == 200, created.text
    assert created.json()["travel_minutes"] == 40
    read = await async_client.get(f"{API}/school/grid-settings/", headers=clerk_admin_headers)
    assert read.status_code == 200
    assert read.json()["travel_minutes"] == 40

    updated = await async_client.post(
        f"{API}/school/grid-settings/",
        json={"travel_minutes": 55},
        headers=clerk_admin_headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["travel_minutes"] == 55
    reread = await async_client.get(f"{API}/school/grid-settings/", headers=clerk_admin_headers)
    assert reread.json()["travel_minutes"] == 55

    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent)
            .where(
                models.SchedulerStateVersionEvent.organization_id == org_id,
                models.SchedulerStateVersionEvent.entity_type == "TRAVEL_SETTINGS",
            )
            .order_by(models.SchedulerStateVersionEvent.id)
        )
    ).all()
    assert len(events) == 2
    assert [event.change_scope for event in events] == [
        models.SchedulerStateChangeScope.FUTURE_IMPACTING,
        models.SchedulerStateChangeScope.FUTURE_IMPACTING,
    ]
    assert [event.after_metadata_json for event in events] == [
        {"travel_minutes": 40},
        {"travel_minutes": 55},
    ]
    assert events[1].before_metadata_json == {"travel_minutes": 40}


# ============================================================
# W25 / F3-R35 - MARKS ON BLOCKS THE NEW GRID DOES NOT COPY
# ============================================================
async def test_w25_new_grid_marks_follow_the_building_and_keep_zero_mark_resources_blank(
    db_session,
):
    seed, _schedule_version = await _grid_school(db_session, key="w25")
    org_id = seed.organization.id
    sede = await grid_version_service.read_building(db_session, org_id, None)
    assert sede is not None
    polo = await _add_building(db_session, org_id, name="Polo", code="P")

    await settings_service.save_and_regenerate_grid(
        db_session,
        org_id,
        _command(
            _bulk(
                start_time="14:00",
                end_time="14:50",
                break_duration_minutes=0,
                days_of_week=[1],
            )
        ),
        building_id=polo.id,
    )
    _sede_version, sede_blocks = await _active_blocks(db_session, org_id, sede.id)
    _polo_version, polo_blocks = await _active_blocks(db_session, org_id, polo.id)
    first_sede_block = sede_blocks[0]

    with_aulas = await _submitted_teacher(db_session, org_id, name="W25 Aulas")
    only_additional = await _submitted_teacher(db_session, org_id, name="W25 Adicionais")
    only_roles = await _submitted_teacher(db_session, org_id, name="W25 Cargos")
    blank = await _submitted_teacher(db_session, org_id, name="W25 Blank")
    unsubmitted = await _submitted_teacher(
        db_session, org_id, name="W25 Unsubmitted", submitted=False
    )
    alternating = await _submitted_teacher(
        db_session,
        org_id,
        name="W25 Alternating",
        alternation_start=date(2026, 9, 1),
    )
    other_building = await _submitted_teacher(db_session, org_id, name="W25 Polo Only")

    db_session.add_all(
        [
            models.Availability(
                organization_id=org_id,
                teacher_id=with_aulas.id,
                timeslot_id=first_sede_block.id,
                week=1,
                score=2,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=only_additional.id,
                timeslot_id=first_sede_block.id,
                week=1,
                score=0,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=only_roles.id,
                timeslot_id=first_sede_block.id,
                week=1,
                score=3,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=alternating.id,
                timeslot_id=first_sede_block.id,
                week=1,
                score=2,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=alternating.id,
                timeslot_id=first_sede_block.id,
                week=2,
                score=0,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=other_building.id,
                timeslot_id=polo_blocks[0].id,
                week=1,
                score=2,
            ),
        ]
    )
    class_aulas = seed.class_
    class_aulas.availability_submitted = True
    class_additional = await _extra_class(
        db_session,
        organization_id=org_id,
        building_id=sede.id,
        course_id=seed.course.id,
        name="10B",
    )
    class_blank = await _extra_class(
        db_session,
        organization_id=org_id,
        building_id=sede.id,
        course_id=seed.course.id,
        name="10C",
    )
    db_session.add_all(
        [
            models.ClassAvailability(
                organization_id=org_id,
                class_id=class_aulas.id,
                timeslot_id=first_sede_block.id,
                score=2,
            ),
            models.ClassAvailability(
                organization_id=org_id,
                class_id=class_additional.id,
                timeslot_id=first_sede_block.id,
                score=0,
            ),
        ]
    )
    await db_session.flush()

    proposed = _bulk(days_of_week=[0, 1])
    preview = await grid_change_service.preview_grid_change(
        db_session,
        org_id,
        schemas.GridChangePreviewRequest(timeslots=proposed),
        building_id=sede.id,
    )
    assert preview.can_propose is True
    assert all(entry.match == "EXACT" for entry in preview.affected_availabilities)
    assert not any(entry.requires_decision for entry in preview.affected_availabilities)
    response = await grid_change_service.propose_grid_change(
        db_session,
        org_id,
        schemas.GridChangeProposeRequest(timeslots=proposed, fingerprint=preview.fingerprint),
        membership_id=seed.membership.id,
        building_id=sede.id,
    )

    new_version = await grid_version_service.get_grid_version(
        db_session, org_id, response.grid_version_id
    )
    assert new_version is not None
    assert new_version.building_id == sede.id
    assert new_version.state == models.GridVersionState.PENDING
    new_blocks = await grid_version_service.get_version_blocks(db_session, org_id, new_version.id)
    new_sede_slots = [block for block in new_blocks if block.day_of_week == 1]
    assert len(new_sede_slots) == 2
    new_ids = {block.id for block in new_sede_slots}

    with_aulas_marks = await _teacher_marks(db_session, org_id, with_aulas.id, new_ids)
    assert with_aulas_marks == {(slot_id, 1): 0 for slot_id in new_ids}
    only_additional_marks = await _teacher_marks(db_session, org_id, only_additional.id, new_ids)
    assert only_additional_marks == {(slot_id, 1): 2 for slot_id in new_ids}
    assert await _teacher_marks(db_session, org_id, only_roles.id, new_ids) == {
        (slot_id, 1): 2 for slot_id in new_ids
    }
    assert await _teacher_marks(db_session, org_id, blank.id, new_ids) == {}
    assert await _teacher_marks(db_session, org_id, unsubmitted.id, new_ids) == {}
    assert await _teacher_marks(db_session, org_id, other_building.id, new_ids) == {}
    alternating_marks = await _teacher_marks(db_session, org_id, alternating.id, new_ids)
    assert alternating_marks == {
        (slot_id, week): score for slot_id in new_ids for week, score in ((1, 0), (2, 2))
    }

    assert await _class_marks(db_session, org_id, class_aulas.id, new_ids) == dict.fromkeys(
        new_ids, 0
    )
    assert await _class_marks(db_session, org_id, class_additional.id, new_ids) == dict.fromkeys(
        new_ids, 2
    )
    assert await _class_marks(db_session, org_id, class_blank.id, new_ids) == {}

    # The EXACT old block keeps its mark, and the other building's marks survive.
    copied_day0 = next(
        block
        for block in new_blocks
        if block.day_of_week == 0
        and (block.start_time, block.end_time)
        == (first_sede_block.start_time, first_sede_block.end_time)
    )
    assert await _teacher_marks(db_session, org_id, with_aulas.id, {copied_day0.id}) == {
        (copied_day0.id, 1): 2
    }
    assert await _teacher_marks(db_session, org_id, other_building.id, {polo_blocks[0].id}) == {
        (polo_blocks[0].id, 1): 2
    }


async def test_w25_new_building_starts_blank_for_submitted_resources(db_session):
    seed, _schedule_version = await _grid_school(db_session, key="w25new")
    org_id = seed.organization.id
    sede = await grid_version_service.read_building(db_session, org_id, None)
    assert sede is not None
    _sede_version, sede_blocks = await _active_blocks(db_session, org_id, sede.id)

    teacher = await _submitted_teacher(db_session, org_id, name="Existing Marks")
    seed.class_.availability_submitted = True
    db_session.add_all(
        [
            models.Availability(
                organization_id=org_id,
                teacher_id=teacher.id,
                timeslot_id=sede_blocks[0].id,
                week=1,
                score=2,
            ),
            models.ClassAvailability(
                organization_id=org_id,
                class_id=seed.class_.id,
                timeslot_id=sede_blocks[0].id,
                score=2,
            ),
        ]
    )
    await db_session.flush()

    polo = await _add_building(db_session, org_id, name="Polo Novo", code="PN")
    await settings_service.save_and_regenerate_grid(
        db_session,
        org_id,
        _command(
            _bulk(
                start_time="14:00",
                end_time="14:50",
                break_duration_minutes=0,
                days_of_week=[2],
            )
        ),
        building_id=polo.id,
    )

    polo_version, polo_blocks = await _active_blocks(db_session, org_id, polo.id)
    assert polo_version.building_id == polo.id
    polo_ids = {block.id for block in polo_blocks}
    assert len(polo_ids) == 1
    assert await _teacher_marks(db_session, org_id, teacher.id, polo_ids) == {}
    assert await _class_marks(db_session, org_id, seed.class_.id, polo_ids) == {}

    # The original Sede marks are untouched.
    sede_ids = {block.id for block in sede_blocks}
    assert await _teacher_marks(db_session, org_id, teacher.id, sede_ids) == {
        (sede_blocks[0].id, 1): 2
    }
    assert await _class_marks(db_session, org_id, seed.class_.id, sede_ids) == {
        sede_blocks[0].id: 2
    }


async def test_reused_idempotency_key_across_buildings_is_a_conflict(async_client, db_session):
    seed, _schedule_version = await _grid_school(db_session, key="idem")
    org_id = seed.organization.id
    polo = await _add_building(db_session, org_id, name="Polo", code="P")
    await settings_service.save_and_regenerate_grid(
        db_session,
        org_id,
        _command(
            _bulk(
                start_time="14:00",
                end_time="14:50",
                break_duration_minutes=0,
                days_of_week=[1],
            )
        ),
        building_id=polo.id,
    )

    proposed = _bulk(days_of_week=[0, 1])
    preview = await grid_change_service.preview_grid_change(
        db_session,
        org_id,
        schemas.GridChangePreviewRequest(timeslots=proposed),
    )
    first = await grid_change_service.propose_grid_change(
        db_session,
        org_id,
        schemas.GridChangeProposeRequest(
            timeslots=proposed,
            fingerprint=preview.fingerprint,
            idempotency_key="shared-key",
        ),
        membership_id=seed.membership.id,
    )
    assert first.created is True

    response = await async_client.post(
        f"{API}/school/grid-changes",
        params={"building_id": polo.id},
        json={
            "timeslots": _bulk_json(
                start_time="14:00",
                end_time="14:50",
                break_duration_minutes=0,
                days_of_week=[1, 2],
            ),
            "fingerprint": "0" * 64,
            "decisions": [],
            "idempotency_key": "shared-key",
        },
        headers={"Authorization": "Bearer test_idem-admin"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "GRID_CHANGE_IDEMPOTENCY_CONFLICT"
    assert (
        await db_session.scalar(
            select(models.GridVersion.id).where(
                models.GridVersion.organization_id == org_id,
                models.GridVersion.building_id == polo.id,
                models.GridVersion.state == models.GridVersionState.PENDING,
            )
        )
        is None
    )


async def test_w25_alternating_teacher_without_week_two_marks_stays_blank_in_week_two(db_session):
    seed, _schedule_version = await _grid_school(db_session, key="w25alt")
    org_id = seed.organization.id
    sede = await grid_version_service.read_building(db_session, org_id, None)
    assert sede is not None
    _sede_version, sede_blocks = await _active_blocks(db_session, org_id, sede.id)
    teacher = await _submitted_teacher(
        db_session,
        org_id,
        name="Week One Only",
        alternation_start=date(2026, 9, 1),
    )
    db_session.add(
        models.Availability(
            organization_id=org_id,
            teacher_id=teacher.id,
            timeslot_id=sede_blocks[0].id,
            week=1,
            score=2,
        )
    )
    await db_session.flush()

    proposed = _bulk(days_of_week=[0, 1])
    preview = await grid_change_service.preview_grid_change(
        db_session,
        org_id,
        schemas.GridChangePreviewRequest(timeslots=proposed),
        building_id=sede.id,
    )
    response = await grid_change_service.propose_grid_change(
        db_session,
        org_id,
        schemas.GridChangeProposeRequest(timeslots=proposed, fingerprint=preview.fingerprint),
        membership_id=seed.membership.id,
        building_id=sede.id,
    )
    new_blocks = await grid_version_service.get_version_blocks(
        db_session, org_id, response.grid_version_id
    )
    new_ids = {block.id for block in new_blocks if block.day_of_week == 1}
    assert await _teacher_marks(db_session, org_id, teacher.id, new_ids) == {
        (slot_id, 1): 0 for slot_id in new_ids
    }


async def test_external_venue_reads_no_blocks_even_when_ordered_first(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="ext-admin",
        clerk_org_id="ext-org",
    )
    org_id = seed.organization.id
    external = await _add_building(
        db_session,
        org_id,
        name="Piscina",
        code="PISC",
        sort_order=-1,
        has_own_grid=False,
    )
    first = await grid_version_service.read_building(db_session, org_id, None)
    assert first is not None
    assert first.id == external.id

    resolved = await grid_version_service.resolve_grid(
        db_session, org_id, date(2026, 10, 5), building_id=external.id
    )
    assert resolved.version is None
    assert resolved.blocks == ()

    week = await grid_version_service.week_grid_versions(
        db_session,
        org_id,
        date(2026, 9, 21),
        date(2026, 9, 27),
        building_id=external.id,
    )
    assert len(week["days"]) == 7
    assert week["transition_date"] is None
    assert all(day["version_id"] is None and day["blocks"] == [] for day in week["days"])


async def test_create_timeslot_reads_sibling_marks_from_the_active_version_of_its_building(
    db_session,
):
    seed, _schedule_version = await _grid_school(db_session, key="w25create")
    org_id = seed.organization.id
    sede = await grid_version_service.read_building(db_session, org_id, None)
    assert sede is not None
    _sede_version, sede_blocks = await _active_blocks(db_session, org_id, sede.id)
    polo = await _add_building(db_session, org_id, name="Polo", code="P")
    await settings_service.save_and_regenerate_grid(
        db_session,
        org_id,
        _command(
            _bulk(
                start_time="10:00",
                end_time="10:50",
                break_duration_minutes=0,
                days_of_week=[2],
            )
        ),
        building_id=polo.id,
    )
    future = models.GridVersion(
        organization_id=org_id,
        building_id=polo.id,
        effective_date=date(2030, 1, 1),
        state=models.GridVersionState.ACTIVE,
    )
    db_session.add(future)
    await db_session.flush()
    sibling = models.Timeslot(
        organization_id=org_id,
        grid_version_id=future.id,
        day_of_week=0,
        start_time=time(14, 0),
        end_time=time(14, 50),
    )
    db_session.add(sibling)
    await db_session.flush()

    polo_aulas = await _submitted_teacher(db_session, org_id, name="Polo Aulas")
    polo_additional = await _submitted_teacher(db_session, org_id, name="Polo Adicionais")
    sede_only = await _submitted_teacher(db_session, org_id, name="Sede Only")
    db_session.add_all(
        [
            models.Availability(
                organization_id=org_id,
                teacher_id=polo_aulas.id,
                timeslot_id=sibling.id,
                week=1,
                score=2,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=polo_additional.id,
                timeslot_id=sibling.id,
                week=1,
                score=0,
            ),
            models.Availability(
                organization_id=org_id,
                teacher_id=sede_only.id,
                timeslot_id=sede_blocks[0].id,
                week=1,
                score=2,
            ),
        ]
    )
    await db_session.flush()

    created = await timeslot_service.create_timeslot(
        db_session,
        schemas.TimeslotCreate(day_of_week=4, start_time=time(9, 0), end_time=time(9, 50)),
        org_id,
        building_id=polo.id,
    )
    assert created.grid_version_id == future.id
    assert await _teacher_marks(db_session, org_id, polo_aulas.id, {created.id}) == {
        (created.id, 1): 0
    }
    assert await _teacher_marks(db_session, org_id, polo_additional.id, {created.id}) == {
        (created.id, 1): 2
    }
    assert await _teacher_marks(db_session, org_id, sede_only.id, {created.id}) == {}


async def test_the_week_of_a_class_uses_the_grid_of_its_building_each_day(db_session):
    """A class of the second building that spends Wednesday in the first one (F5-D09)."""
    key = "class-week"
    seed, _version = await _grid_school(db_session, key=key)
    organization_id = seed.organization.id
    own = await _add_building(db_session, organization_id, name="Polo", code="P")
    first = await grid_version_service.read_building(db_session, organization_id, None)
    await settings_service.save_and_regenerate_grid(
        db_session,
        organization_id,
        _command(_bulk(start_time="14:00", end_time="14:50", days_of_week=[0, 1, 2])),
        building_id=own.id,
    )
    seed.class_.building_id = own.id
    db_session.add(
        models.ClassBuildingDay(
            organization_id=organization_id,
            class_id=seed.class_.id,
            building_id=first.id,
            weekday=0,
        )
    )
    await db_session.flush()

    week = await operations.class_week_grid_versions(
        db_session, organization_id, seed.class_.id, date(2026, 9, 21), date(2026, 9, 27)
    )

    starts = [[block["start_time"].hour for block in day["blocks"]] for day in week["days"]]
    assert starts[:3] == [[9, 10], [14], [14]]
    assert not any(starts[3:])
    assert week["transition_date"] is None


async def test_a_new_grid_counts_only_where_the_class_is_from_that_day(db_session):
    """On Thursday the first building gets a new grid. A class may be there on Monday only."""
    seed, _version = await _grid_school(db_session, key="class-transition")
    organization_id = seed.organization.id
    own = await _add_building(db_session, organization_id, name="Polo", code="P")
    first = await grid_version_service.read_building(db_session, organization_id, None)
    seed.class_.building_id = own.id
    future = models.GridVersion(
        organization_id=organization_id,
        building_id=first.id,
        effective_date=date(2026, 9, 24),
        state=models.GridVersionState.ACTIVE,
    )
    db_session.add(future)
    await db_session.flush()
    db_session.add(
        models.Timeslot(
            organization_id=organization_id,
            grid_version_id=future.id,
            day_of_week=3,
            start_time=time(8, 0),
            end_time=time(8, 50),
        )
    )

    async def transition_with_a_day_in_the_first_building(weekday: int) -> date | None:
        db_session.add(
            models.ClassBuildingDay(
                organization_id=organization_id,
                class_id=seed.class_.id,
                building_id=first.id,
                weekday=weekday,
            )
        )
        await db_session.flush()
        week = await operations.class_week_grid_versions(
            db_session, organization_id, seed.class_.id, date(2026, 9, 21), date(2026, 9, 27)
        )
        return week["transition_date"]

    assert await transition_with_a_day_in_the_first_building(0) is None
    assert await transition_with_a_day_in_the_first_building(4) == date(2026, 9, 24)
