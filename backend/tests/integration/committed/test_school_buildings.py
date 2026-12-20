"""Contracts for migration 0018 and school building CRUD (S6: W12, W13, W19, W26).

Covers the default building backfill, building CRUD and removal rules,
class building-day CRUD with overlap rejection, tenant isolation (F3-R17),
the future-only class building change (F3-R18), travel_minutes and the pure
date helpers.
"""

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app import models, schemas
from app.config import settings
from app.core.error_catalog import PUBLIC_ERROR_CATALOG
from app.services import building_service, room_service
from scripts import audit_database_integrity, audit_triggers
from tests._support.db_fixtures import (
    _alembic_config,
    create_org_and_user,
    get_school_room_type_id,
    sync_test_engine,
    test_engine,
)
from tests._support.scheduler_v1 import add_lesson, add_version, seed_v1_assignment

API = settings.API_V1_STR
PREVIOUS_REVISION = "0017_availability_marks"


# ============================================================
# PURE HELPERS
# ============================================================
def test_date_ranges_overlap_treats_null_as_open_bounds():
    assert building_service.date_ranges_overlap(None, None, date(2026, 9, 1), date(2026, 10, 1))
    assert building_service.date_ranges_overlap(
        date(2026, 9, 1), date(2026, 9, 30), date(2026, 9, 30), date(2026, 10, 10)
    )
    assert not building_service.date_ranges_overlap(
        date(2026, 9, 1), date(2026, 9, 30), date(2026, 10, 1), date(2026, 10, 10)
    )


def test_resolve_class_building_id_picks_the_day_row_or_the_class_building():
    days = [
        SimpleNamespace(
            weekday=2,
            valid_from=date(2026, 9, 1),
            valid_until=date(2027, 1, 31),
            building_id=20,
        ),
        SimpleNamespace(weekday=3, valid_from=None, valid_until=None, building_id=30),
    ]
    assert building_service.resolve_class_building_id(10, days, date(2026, 10, 7)) == 20
    assert building_service.resolve_class_building_id(10, days, date(2027, 2, 3)) == 10
    assert building_service.resolve_class_building_id(10, days, date(2026, 10, 8)) == 30
    assert building_service.resolve_class_building_id(10, days, date(2026, 10, 9)) == 10


# ============================================================
# MIGRATION 0018
# ============================================================
def _seed_0017_rows(connection) -> dict:
    marker = uuid4().hex[:8]
    org_id = connection.execute(
        text(
            "INSERT INTO public.organization(name, clerk_org_id, plan_status) "
            "VALUES (:n, :c, 'active') RETURNING id"
        ),
        {"n": f"Migration {marker}", "c": f"org-mig-{marker}"},
    ).scalar_one()
    room_type_id = connection.execute(
        text(
            "INSERT INTO public.room_type(organization_id, name, is_normal, is_archived) "
            "VALUES (:o, 'Normal', true, false) RETURNING id"
        ),
        {"o": org_id},
    ).scalar_one()
    course_id = connection.execute(
        text(
            "INSERT INTO public.course(name, abbreviation, organization_id, is_archived) "
            "VALUES ('Curso', :a, :o, false) RETURNING id"
        ),
        {"a": marker.upper()[:8], "o": org_id},
    ).scalar_one()
    grid_id = connection.execute(
        text(
            "INSERT INTO public.grid_version(organization_id, effective_date, state) "
            "VALUES (:o, '2026-09-01', 'ACTIVE') RETURNING id"
        ),
        {"o": org_id},
    ).scalar_one()
    room_id = connection.execute(
        text(
            "INSERT INTO public.room(name, capacity, room_type_id, organization_id, is_archived) "
            "VALUES ('Sala', 25, :t, :o, false) RETURNING id"
        ),
        {"t": room_type_id, "o": org_id},
    ).scalar_one()
    class_id = connection.execute(
        text(
            "INSERT INTO public.class(name, size, start_year, end_year, grade_level, "
            "is_archived, course_id, organization_id) "
            "VALUES ('10A', 20, 2026, 2029, 10, false, :c, :o) RETURNING id"
        ),
        {"c": course_id, "o": org_id},
    ).scalar_one()
    connection.execute(
        text("INSERT INTO public.organization_grid_settings(organization_id) VALUES (:o)"),
        {"o": org_id},
    )
    return {
        "org_id": org_id,
        "grid_id": grid_id,
        "room_id": room_id,
        "class_id": class_id,
    }


def test_migration_0018_seeds_the_default_building_and_links_current_rows(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    try:
        with sync_test_engine.begin() as connection:
            seeded = _seed_0017_rows(connection)
        command.upgrade(config, "head")
        with sync_test_engine.connect() as connection:
            building = connection.execute(
                text(
                    "SELECT id, name, code, has_own_grid, sort_order FROM public.school_building "
                    "WHERE organization_id = :o"
                ),
                {"o": seeded["org_id"]},
            ).one()
            building_id = building.id
            linked = {
                "grid_version": connection.execute(
                    text("SELECT building_id FROM public.grid_version WHERE id = :i"),
                    {"i": seeded["grid_id"]},
                ).scalar_one(),
                "room": connection.execute(
                    text("SELECT building_id FROM public.room WHERE id = :i"),
                    {"i": seeded["room_id"]},
                ).scalar_one(),
                "class": connection.execute(
                    text("SELECT building_id FROM public.class WHERE id = :i"),
                    {"i": seeded["class_id"]},
                ).scalar_one(),
            }
            travel = connection.execute(
                text(
                    "SELECT travel_minutes FROM public.organization_grid_settings "
                    "WHERE organization_id = :o"
                ),
                {"o": seeded["org_id"]},
            ).scalar_one()
            flags = {}
            for table in ("school_building", "class_building_day"):
                flags[table] = tuple(
                    connection.execute(
                        text(
                            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                            "WHERE relnamespace = 'public'::regnamespace AND relname = :t"
                        ),
                        {"t": table},
                    ).one()
                )
            policies = [
                tuple(row)
                for row in connection.execute(
                    text(
                        "SELECT tablename, policyname FROM pg_policies "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ('school_building', 'class_building_day')"
                    )
                ).all()
            ]
            nullable = {
                table: connection.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t "
                        "AND column_name = 'building_id'"
                    ),
                    {"t": table},
                ).scalar_one()
                for table in ("grid_version", "room", "class")
            }
    finally:
        command.upgrade(config, "head")

    assert tuple(building)[1:] == ("Edifício 1", "E1", True, 0)
    assert linked == {"grid_version": building_id, "room": building_id, "class": building_id}
    assert travel == 30
    assert flags == {"school_building": (True, True), "class_building_day": (True, True)}
    assert sorted(policies) == [
        ("class_building_day", "tenant_isolation"),
        ("school_building", "tenant_isolation"),
    ]
    assert nullable == {"grid_version": "NO", "room": "NO", "class": "NO"}


def test_migration_0018_keeps_active_history_and_enforces_new_uniqueness(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    marker = uuid4().hex[:8]
    with sync_test_engine.begin() as connection:
        org_id = connection.execute(
            text(
                "INSERT INTO public.organization(name, clerk_org_id, plan_status) "
                "VALUES (:n, :c, 'active') RETURNING id"
            ),
            {"n": f"History {marker}", "c": f"org-history-{marker}"},
        ).scalar_one()

        def add_grid(effective_date: str, state: str) -> int:
            return connection.execute(
                text(
                    "INSERT INTO public.grid_version(organization_id, effective_date, state) "
                    "VALUES (:o, :d, :s) RETURNING id"
                ),
                {"o": org_id, "d": effective_date, "s": state},
            ).scalar_one()

        older_duplicate = add_grid("2026-09-01", "ACTIVE")
        next_year = add_grid("2027-09-01", "ACTIVE")
        newer_duplicate = add_grid("2026-09-01", "ACTIVE")
        older_pending = add_grid("2027-03-01", "PENDING")
        newer_pending = add_grid("2027-04-01", "PENDING")
    command.upgrade(config, "head")
    try:
        with sync_test_engine.connect() as connection:
            building_id = connection.execute(
                text("SELECT id FROM public.school_building WHERE organization_id = :o"),
                {"o": org_id},
            ).scalar_one()
            states = dict(
                connection.execute(
                    text(
                        "SELECT id, state::text FROM public.grid_version WHERE organization_id = :o"
                    ),
                    {"o": org_id},
                ).all()
            )
        assert states == {
            older_duplicate: "REJECTED",
            next_year: "ACTIVE",
            newer_duplicate: "ACTIVE",
            older_pending: "REJECTED",
            newer_pending: "PENDING",
        }

        with pytest.raises(IntegrityError), sync_test_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO public.grid_version"
                    "(organization_id, building_id, effective_date, state) "
                    "VALUES (:o, :b, '2026-09-01', 'ACTIVE')"
                ),
                {"o": org_id, "b": building_id},
            )
        with sync_test_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO public.grid_version"
                    "(organization_id, building_id, effective_date, state) "
                    "VALUES (:o, :b, '2028-09-01', 'ACTIVE')"
                ),
                {"o": org_id, "b": building_id},
            )
        with pytest.raises(IntegrityError), sync_test_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO public.grid_version"
                    "(organization_id, building_id, effective_date, state) "
                    "VALUES (:o, :b, '2028-01-01', 'PENDING')"
                ),
                {"o": org_id, "b": building_id},
            )
        with sync_test_engine.begin() as connection:
            second_building = connection.execute(
                text(
                    "INSERT INTO public.school_building(organization_id, name, code) "
                    "VALUES (:o, 'Edifício 2', 'E2') RETURNING id"
                ),
                {"o": org_id},
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO public.grid_version"
                    "(organization_id, building_id, effective_date, state) "
                    "VALUES (:o, :b, '2028-01-01', 'PENDING')"
                ),
                {"o": org_id, "b": second_building},
            )
    finally:
        command.upgrade(config, "head")


def test_migration_0018_downgrade_refuses_with_two_buildings(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    with sync_test_engine.begin() as connection:
        seeded = _seed_0017_rows(connection)
    command.upgrade(config, "head")
    with sync_test_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO public.school_building(organization_id, name, code) "
                "VALUES (:o, 'Polo', 'P1')"
            ),
            {"o": seeded["org_id"]},
        )
    try:
        with pytest.raises(RuntimeError, match="more than one building"):
            command.downgrade(config, PREVIOUS_REVISION)
    finally:
        command.upgrade(config, "head")
    with sync_test_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM public.school_building WHERE organization_id = :o"),
                {"o": seeded["org_id"]},
            ).scalar_one()
            == 2
        )


def test_migration_0018_downgrade_removes_the_new_schema_with_one_building(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    with sync_test_engine.begin() as connection:
        _seed_0017_rows(connection)
    command.upgrade(config, "head")
    try:
        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.connect() as connection:
            tables = set(inspect(connection).get_table_names(schema="public"))
            columns = {
                table: {column["name"] for column in inspect(connection).get_columns(table)}
                for table in ("grid_version", "room", "class", "organization_grid_settings")
            }
    finally:
        command.upgrade(config, "head")
    assert "school_building" not in tables
    assert "class_building_day" not in tables
    assert all(
        "building_id" not in names
        for table, names in columns.items()
        if table != "organization_grid_settings"
    )
    assert "travel_minutes" not in columns["organization_grid_settings"]


# ============================================================
# BUILDING CRUD & REMOVAL
# ============================================================
async def _create_course_and_class(
    client: AsyncClient, headers: dict, *, building_id: int | None = None
) -> tuple[int, int]:
    course = await client.post(
        f"{API}/courses/",
        json={"name": f"Curso {uuid4().hex[:5]}", "abbreviation": f"C{uuid4().hex[:5].upper()}"},
        headers=headers,
    )
    assert course.status_code == 200, course.text
    course_id = course.json()["id"]
    payload = {
        "name": f"Turma {uuid4().hex[:5]}",
        "grade_level": 10,
        "start_year": 2026,
        "end_year": 2029,
    }
    if building_id is not None:
        payload["building_id"] = building_id
    created = await client.post(f"{API}/courses/{course_id}/classes", json=payload, headers=headers)
    assert created.status_code == 200, created.text
    return course_id, created.json()["id"]


async def test_building_crud_orders_and_rejects_duplicates(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    listed = await async_client.get(f"{API}/buildings/", headers=clerk_admin_headers)
    assert listed.status_code == 200
    assert [(b["name"], b["code"], b["has_own_grid"], b["sort_order"]) for b in listed.json()] == [
        ("Edifício 1", "E1", True, 0)
    ]

    first = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Polo Norte", "code": "PN", "has_own_grid": False, "sort_order": 2},
        headers=clerk_admin_headers,
    )
    assert first.status_code == 201
    body = first.json()
    assert body["name"] == "Polo Norte"
    assert body["code"] == "PN"
    assert body["has_own_grid"] is False
    assert body["sort_order"] == 2

    second = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Polo Sul", "code": "PS", "sort_order": 1},
        headers=clerk_admin_headers,
    )
    assert second.status_code == 201

    duplicate_code = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Outro", "code": "PN"},
        headers=clerk_admin_headers,
    )
    assert duplicate_code.status_code == 409
    assert duplicate_code.json()["detail"]["code"] == "building_code_taken"
    assert (
        duplicate_code.json()["detail"]["message"]
        == PUBLIC_ERROR_CATALOG["building_code_taken"]["message"]
    )

    duplicate_name = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Polo Norte", "code": "PN2"},
        headers=clerk_admin_headers,
    )
    assert duplicate_name.status_code == 409
    assert duplicate_name.json()["detail"]["code"] == "building_name_taken"
    assert (
        duplicate_name.json()["detail"]["message"]
        == PUBLIC_ERROR_CATALOG["building_name_taken"]["message"]
    )

    ordered = await async_client.get(f"{API}/buildings/", headers=clerk_admin_headers)
    assert [b["code"] for b in ordered.json()] == ["E1", "PS", "PN"]

    renamed = await async_client.patch(
        f"{API}/buildings/{body['id']}",
        json={"name": "Polo Norte Novo", "sort_order": 0},
        headers=clerk_admin_headers,
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Polo Norte Novo"

    replaced = await async_client.put(
        f"{API}/buildings/{body['id']}",
        json={"code": "PNX"},
        headers=clerk_admin_headers,
    )
    assert replaced.status_code == 200
    assert replaced.json()["code"] == "PNX"

    removed = await async_client.delete(
        f"{API}/buildings/{body['id']}", headers=clerk_admin_headers
    )
    assert removed.status_code == 200
    assert removed.json()["remove_effect"] == "hard_delete"


async def test_building_text_is_stripped_and_whitespace_only_is_rejected(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    created = await async_client.post(
        f"{API}/buildings/",
        json={"name": "  Polo X  ", "code": "  PX  "},
        headers=clerk_admin_headers,
    )
    assert created.status_code == 201
    assert created.json()["name"] == "Polo X"
    assert created.json()["code"] == "PX"

    for payload in (
        {"name": "   ", "code": "WS1"},
        {"name": "Sem Código", "code": "   "},
    ):
        response = await async_client.post(
            f"{API}/buildings/", json=payload, headers=clerk_admin_headers
        )
        assert response.status_code == 422

    whitespace_patch = await async_client.patch(
        f"{API}/buildings/{created.json()['id']}",
        json={"name": "   "},
        headers=clerk_admin_headers,
    )
    assert whitespace_patch.status_code == 422
    trimmed_patch = await async_client.patch(
        f"{API}/buildings/{created.json()['id']}",
        json={"name": "  Novo  "},
        headers=clerk_admin_headers,
    )
    assert trimmed_patch.status_code == 200
    assert trimmed_patch.json()["name"] == "Novo"


async def test_building_cannot_be_removed_when_in_use(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    course_id, class_id = await _create_course_and_class(async_client, clerk_admin_headers)
    created = await async_client.post(
        f"{API}/buildings/", json={"name": "Polo", "code": "P"}, headers=clerk_admin_headers
    )
    building_id = created.json()["id"]

    # A room in the building blocks removal.
    room = await async_client.post(
        f"{API}/rooms/",
        json={"name": "Sala Polo", "capacity": 20, "building_id": building_id},
        headers=clerk_admin_headers,
    )
    assert room.status_code == 200, room.text
    assert room.json()["building_id"] == building_id
    blocked_room = await async_client.delete(
        f"{API}/buildings/{building_id}", headers=clerk_admin_headers
    )
    assert blocked_room.status_code == 409
    assert blocked_room.json()["detail"]["code"] == "resource_in_use"
    assert "rooms" in blocked_room.json()["detail"]["context"]["reasons"]

    # A class in the building blocks removal.
    moved = await async_client.patch(
        f"{API}/courses/{course_id}/classes/{class_id}",
        json={"building_id": building_id},
        headers=clerk_admin_headers,
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["building_id"] == building_id
    blocked_class = await async_client.delete(
        f"{API}/buildings/{building_id}", headers=clerk_admin_headers
    )
    assert blocked_class.status_code == 409
    assert "classes" in blocked_class.json()["detail"]["context"]["reasons"]

    # Once both are out, the building can be removed.
    removed_room = await async_client.delete(
        f"{API}/rooms/{room.json()['id']}", headers=clerk_admin_headers
    )
    assert removed_room.status_code == 200
    buildings = (await async_client.get(f"{API}/buildings/", headers=clerk_admin_headers)).json()
    default = next(item for item in buildings if item["code"] == "E1")
    await async_client.patch(
        f"{API}/courses/{course_id}/classes/{class_id}",
        json={"building_id": default["id"]},
        headers=clerk_admin_headers,
    )
    removed = await async_client.delete(
        f"{API}/buildings/{building_id}", headers=clerk_admin_headers
    )
    assert removed.status_code == 200


async def test_building_removal_is_blocked_by_days_grid_versions_and_future_lessons(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    org_id = await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == "org_test_001")
    )
    _, class_id = await _create_course_and_class(async_client, clerk_admin_headers)

    # A class building-day blocks removal.
    days_building = (
        await async_client.post(
            f"{API}/buildings/",
            json={"name": "Polo Dias", "code": "PD"},
            headers=clerk_admin_headers,
        )
    ).json()
    day = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={"building_id": days_building["id"], "weekday": 1},
        headers=clerk_admin_headers,
    )
    assert day.status_code == 201
    blocked_days = await async_client.delete(
        f"{API}/buildings/{days_building['id']}", headers=clerk_admin_headers
    )
    assert blocked_days.status_code == 409
    assert blocked_days.json()["detail"]["context"]["reasons"] == ["class_building_days"]

    # A grid version of the building blocks removal.
    grid_building = (
        await async_client.post(
            f"{API}/buildings/",
            json={"name": "Polo Grelha", "code": "PG"},
            headers=clerk_admin_headers,
        )
    ).json()
    db_session.add(
        models.GridVersion(
            organization_id=org_id,
            building_id=grid_building["id"],
            effective_date=date(2030, 1, 1),
            state=models.GridVersionState.REJECTED,
        )
    )
    await db_session.commit()
    blocked_grid = await async_client.delete(
        f"{API}/buildings/{grid_building['id']}", headers=clerk_admin_headers
    )
    assert blocked_grid.status_code == 409
    assert blocked_grid.json()["detail"]["context"]["reasons"] == ["grid_versions"]

    # A future lesson whose timeslot belongs to the building's grid blocks removal
    # even though the class and room are in the default building.
    lesson_building = (
        await async_client.post(
            f"{API}/buildings/",
            json={"name": "Polo Aulas", "code": "PA"},
            headers=clerk_admin_headers,
        )
    ).json()
    lesson_grid = models.GridVersion(
        organization_id=org_id,
        building_id=lesson_building["id"],
        effective_date=date(2031, 1, 1),
        state=models.GridVersionState.REJECTED,
    )
    db_session.add(lesson_grid)
    await db_session.flush()
    slot = models.Timeslot(
        organization_id=org_id,
        grid_version_id=lesson_grid.id,
        day_of_week=0,
        start_time=time(10, 0),
        end_time=time(10, 50),
    )
    db_session.add(slot)
    await db_session.flush()
    db_session.add(
        models.LessonOccurrence(
            organization_id=org_id,
            date=date.today() + timedelta(days=10),
            class_id=class_id,
            planned_timeslot_id=slot.id,
            is_active=True,
        )
    )
    await db_session.commit()
    blocked_lesson = await async_client.delete(
        f"{API}/buildings/{lesson_building['id']}", headers=clerk_admin_headers
    )
    assert blocked_lesson.status_code == 409
    assert set(blocked_lesson.json()["detail"]["context"]["reasons"]) == {
        "grid_versions",
        "future_lessons",
    }


async def test_deleting_the_only_building_is_refused(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    buildings = (await async_client.get(f"{API}/buildings/", headers=clerk_admin_headers)).json()
    only = buildings[0]
    response = await async_client.delete(
        f"{API}/buildings/{only['id']}", headers=clerk_admin_headers
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "building_last"
    assert response.json()["detail"]["message"] == PUBLIC_ERROR_CATALOG["building_last"]["message"]


# ============================================================
# CLASS BUILDING DAYS (W13, F3-D08)
# ============================================================
async def test_class_building_days_crud_and_overlap_rules(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    _, class_id = await _create_course_and_class(async_client, clerk_admin_headers)
    second = await async_client.post(
        f"{API}/buildings/", json={"name": "Polo", "code": "P"}, headers=clerk_admin_headers
    )
    building_id = second.json()["id"]

    initial = await async_client.get(
        f"{API}/classes/{class_id}/building-days/", headers=clerk_admin_headers
    )
    assert initial.status_code == 200
    assert initial.json() == []

    created = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={
            "building_id": building_id,
            "weekday": 2,
            "valid_from": "2026-09-01",
            "valid_until": "2026-10-31",
        },
        headers=clerk_admin_headers,
    )
    assert created.status_code == 201, created.text
    day = created.json()
    assert day["building_id"] == building_id
    assert day["weekday"] == 2
    assert day["valid_from"] == "2026-09-01"
    assert day["valid_until"] == "2026-10-31"
    assert day["class_id"] == class_id

    overlap = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={"building_id": building_id, "weekday": 2, "valid_from": "2026-10-15"},
        headers=clerk_admin_headers,
    )
    assert overlap.status_code == 409
    assert overlap.json()["detail"]["code"] == "building_day_overlap"
    assert (
        overlap.json()["detail"]["message"]
        == PUBLIC_ERROR_CATALOG["building_day_overlap"]["message"]
    )

    adjacent = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={
            "building_id": building_id,
            "weekday": 2,
            "valid_from": "2026-11-01",
            "valid_until": "2027-01-31",
        },
        headers=clerk_admin_headers,
    )
    assert adjacent.status_code == 201

    open_ended = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={"building_id": building_id, "weekday": 2},
        headers=clerk_admin_headers,
    )
    assert open_ended.status_code == 409

    other_weekday = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={"building_id": building_id, "weekday": 3},
        headers=clerk_admin_headers,
    )
    assert other_weekday.status_code == 201

    invalid_dates = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={
            "building_id": building_id,
            "weekday": 4,
            "valid_from": "2026-10-01",
            "valid_until": "2026-09-01",
        },
        headers=clerk_admin_headers,
    )
    assert invalid_dates.status_code == 422

    listed = await async_client.get(
        f"{API}/classes/{class_id}/building-days/", headers=clerk_admin_headers
    )
    assert len(listed.json()) == 3

    patched = await async_client.patch(
        f"{API}/classes/{class_id}/building-days/{day['id']}",
        json={"valid_until": "2026-11-01"},
        headers=clerk_admin_headers,
    )
    # Touching the adjacent range is refused as overlapping, not silently accepted.
    assert patched.status_code == 409

    cleared = await async_client.patch(
        f"{API}/classes/{class_id}/building-days/{day['id']}",
        json={"valid_until": None},
        headers=clerk_admin_headers,
    )
    assert cleared.status_code == 409

    shorter = await async_client.patch(
        f"{API}/classes/{class_id}/building-days/{day['id']}",
        json={"valid_until": "2026-10-15"},
        headers=clerk_admin_headers,
    )
    assert shorter.status_code == 200
    assert shorter.json()["valid_until"] == "2026-10-15"

    moved = await async_client.put(
        f"{API}/classes/{class_id}/building-days/{day['id']}",
        json={"weekday": 4, "valid_from": None, "valid_until": None},
        headers=clerk_admin_headers,
    )
    assert moved.status_code == 200
    assert moved.json()["weekday"] == 4
    assert moved.json()["valid_from"] is None

    deleted = await async_client.delete(
        f"{API}/classes/{class_id}/building-days/{day['id']}", headers=clerk_admin_headers
    )
    assert deleted.status_code == 200
    assert deleted.json()["remove_effect"] == "hard_delete"

    stored = await db_session.scalar(
        select(models.ClassBuildingDay.id).where(models.ClassBuildingDay.id == day["id"])
    )
    assert stored is None


async def test_building_day_schema_rejects_invalid_weekday_and_negative_travel(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    invalid_weekday = await async_client.post(
        f"{API}/classes/1/building-days/",
        json={"building_id": 1, "weekday": 7},
        headers=clerk_admin_headers,
    )
    assert invalid_weekday.status_code == 422
    negative_travel = await async_client.post(
        f"{API}/school/grid-settings/",
        json={"travel_minutes": -1},
        headers=clerk_admin_headers,
    )
    assert negative_travel.status_code == 422
    zero_room_building = await async_client.post(
        f"{API}/rooms/",
        json={"name": "Sala Zero", "building_id": 0},
        headers=clerk_admin_headers,
    )
    assert zero_room_building.status_code == 422
    course = await async_client.post(
        f"{API}/courses/",
        json={"name": "Curso Zero", "abbreviation": "CZ"},
        headers=clerk_admin_headers,
    )
    zero_class_building = await async_client.post(
        f"{API}/courses/{course.json()['id']}/classes",
        json={
            "name": "Turma Zero",
            "grade_level": 10,
            "start_year": 2026,
            "end_year": 2029,
            "building_id": 0,
        },
        headers=clerk_admin_headers,
    )
    assert zero_class_building.status_code == 422


# ============================================================
# SETTINGS: travel_minutes (F3-D13, W19)
# ============================================================
async def test_travel_minutes_defaults_to_thirty_and_records_scheduler_change(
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
        json={
            "lunch_window_start": "12:30",
            "lunch_window_end": "14:30",
            "lunch_min_duration_minutes": 60,
        },
        headers=clerk_admin_headers,
    )
    assert created.status_code == 200, created.text
    assert created.json()["travel_minutes"] == 30

    changed = await async_client.post(
        f"{API}/school/grid-settings/",
        json={"travel_minutes": 45},
        headers=clerk_admin_headers,
    )
    assert changed.status_code == 200
    assert changed.json()["travel_minutes"] == 45
    assert changed.json()["lunch_min_duration_minutes"] == 60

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
    assert [(event.operation.value, event.after_metadata_json) for event in events] == [
        ("CREATE", {"travel_minutes": 30}),
        ("UPDATE", {"travel_minutes": 45}),
    ]
    assert events[-1].before_metadata_json == {"travel_minutes": 30}


# ============================================================
# TENANT ISOLATION (F3-R17)
# ============================================================
async def test_building_of_another_school_is_not_found(
    async_client: AsyncClient, db_session, clerk_admin_headers: dict
):
    _org_a, _ = await create_org_and_user(
        db_session,
        clerk_user_id="admin_buildings_a",
        email="buildings_a@test.pt",
        role="admin",
        org_name="Escola A",
        clerk_org_id="org_buildings_a",
    )
    org_b, _ = await create_org_and_user(
        db_session,
        clerk_user_id="admin_buildings_b",
        email="buildings_b@test.pt",
        role="admin",
        org_name="Escola B",
        clerk_org_id="org_buildings_b",
    )
    await db_session.commit()
    headers_a = {"Authorization": "Bearer test_admin_buildings_a"}
    headers_b = {"Authorization": "Bearer test_admin_buildings_b"}

    building_a = (await async_client.get(f"{API}/buildings/", headers=headers_a)).json()[0]
    building_b = (await async_client.get(f"{API}/buildings/", headers=headers_b)).json()[0]
    assert building_a["organization_id"] != org_b.id

    # Building patch/delete across schools.
    patch = await async_client.patch(
        f"{API}/buildings/{building_a['id']}",
        json={"name": "Roubado"},
        headers=headers_b,
    )
    assert patch.status_code == 404
    delete = await async_client.delete(f"{API}/buildings/{building_a['id']}", headers=headers_b)
    assert delete.status_code == 404

    # Room create/update with a foreign building.
    room_type_id = await get_school_room_type_id(
        db_session, building_a["organization_id"], "Normal"
    )
    foreign_room = await async_client.post(
        f"{API}/rooms/",
        json={
            "name": "Sala B",
            "room_type_id": room_type_id,
            "capacity": 30,
            "building_id": building_a["id"],
        },
        headers=headers_b,
    )
    assert foreign_room.status_code == 404
    room = await async_client.post(
        f"{API}/rooms/",
        json={"name": "Sala A", "room_type_id": room_type_id, "capacity": 30},
        headers=headers_a,
    )
    assert room.status_code == 200
    moved_room = await async_client.patch(
        f"{API}/rooms/{room.json()['id']}",
        json={"building_id": building_a["id"]},
        headers=headers_b,
    )
    assert moved_room.status_code == 404

    # Class create/update with a foreign building.
    course_b = await async_client.post(
        f"{API}/courses/",
        json={"name": "Curso B", "abbreviation": "CB"},
        headers=headers_b,
    )
    course_id_b = course_b.json()["id"]
    class_payload = {
        "name": "Turma B",
        "grade_level": 10,
        "start_year": 2026,
        "end_year": 2029,
        "building_id": building_a["id"],
    }
    foreign_class = await async_client.post(
        f"{API}/courses/{course_id_b}/classes", json=class_payload, headers=headers_b
    )
    assert foreign_class.status_code == 404
    class_ok = await async_client.post(
        f"{API}/courses/{course_id_b}/classes",
        json={**class_payload, "building_id": None},
        headers=headers_b,
    )
    assert class_ok.status_code == 200
    class_id_b = class_ok.json()["id"]
    moved_class = await async_client.patch(
        f"{API}/courses/{course_id_b}/classes/{class_id_b}",
        json={"building_id": building_a["id"]},
        headers=headers_b,
    )
    assert moved_class.status_code == 404

    # Building-day create for a foreign class and with a foreign building.
    foreign_day = await async_client.post(
        f"{API}/classes/{class_id_b}/building-days/",
        json={"building_id": building_a["id"], "weekday": 0},
        headers=headers_b,
    )
    assert foreign_day.status_code == 404
    cross_class = await async_client.get(
        f"{API}/classes/{class_id_b}/building-days/", headers=headers_a
    )
    assert cross_class.status_code == 404
    accept = await async_client.post(
        f"{API}/classes/{class_id_b}/building-days/",
        json={"building_id": building_b["id"], "weekday": 0},
        headers=headers_b,
    )
    assert accept.status_code == 201
    day_b_id = accept.json()["id"]
    foreign_class_day = await async_client.post(
        f"{API}/classes/{class_id_b}/building-days/",
        json={"building_id": building_b["id"], "weekday": 1},
        headers=headers_a,
    )
    assert foreign_class_day.status_code == 404

    cross_patch = await async_client.patch(
        f"{API}/classes/{class_id_b}/building-days/{day_b_id}",
        json={"weekday": 1},
        headers=headers_a,
    )
    assert cross_patch.status_code == 404
    cross_delete = await async_client.delete(
        f"{API}/classes/{class_id_b}/building-days/{day_b_id}", headers=headers_a
    )
    assert cross_delete.status_code == 404
    foreign_building_patch = await async_client.patch(
        f"{API}/classes/{class_id_b}/building-days/{day_b_id}",
        json={"building_id": building_a["id"]},
        headers=headers_b,
    )
    assert foreign_building_patch.status_code == 404

    other_class = await async_client.post(
        f"{API}/courses/{course_id_b}/classes",
        json={
            "name": "Turma B2",
            "grade_level": 10,
            "start_year": 2026,
            "end_year": 2029,
        },
        headers=headers_b,
    )
    assert other_class.status_code == 200
    other_class_id = other_class.json()["id"]
    wrong_class_patch = await async_client.patch(
        f"{API}/classes/{other_class_id}/building-days/{day_b_id}",
        json={"weekday": 1},
        headers=headers_b,
    )
    assert wrong_class_patch.status_code == 404
    wrong_class_delete = await async_client.delete(
        f"{API}/classes/{other_class_id}/building-days/{day_b_id}", headers=headers_b
    )
    assert wrong_class_delete.status_code == 404


# ============================================================
# F3-R18: changing a class's building keeps past lessons
# ============================================================
async def test_changing_a_class_building_keeps_past_lessons_and_records_change(
    async_client: AsyncClient, db_session
):
    seed = await seed_v1_assignment(db_session, clerk_user_id="r18_admin", clerk_org_id="r18_org")
    version = await add_version(db_session, seed, status="ACTIVE")
    past_day = date.today() - timedelta(days=30)
    start, end = (
        datetime.combine(past_day, time(9, 0), tzinfo=UTC),
        datetime.combine(past_day, time(9, 50), tzinfo=UTC),
    )
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="r18-past",
        school_date=past_day,
        start=start,
        end=end,
    )
    await db_session.commit()
    headers = {"Authorization": "Bearer test_r18_admin"}

    new_building = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Polo", "code": "P"},
        headers=headers,
    )
    assert new_building.status_code == 201, new_building.text
    new_building_id = new_building.json()["id"]

    response = await async_client.patch(
        f"{API}/courses/{seed.course.id}/classes/{seed.class_.id}",
        json={"building_id": new_building_id},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["building_id"] == new_building_id

    await db_session.refresh(seed.class_)
    assert seed.class_.building_id == new_building_id
    saved_lesson = await db_session.scalar(
        select(models.SchedulerStateVersionEvent).where(
            models.SchedulerStateVersionEvent.organization_id == seed.organization.id,
            models.SchedulerStateVersionEvent.entity_type == "CLASS_DEMAND",
            models.SchedulerStateVersionEvent.entity_id == str(seed.class_.id),
        )
    )
    assert saved_lesson is not None
    assert saved_lesson.change_scope == models.SchedulerStateChangeScope.FUTURE_IMPACTING
    assert saved_lesson.after_metadata_json["building_id"] == new_building_id

    from app.scheduler.infrastructure.models import SchedulerLessonV1

    stored = await db_session.scalar(
        select(SchedulerLessonV1).where(SchedulerLessonV1.id == lesson.id)
    )
    assert stored is not None
    assert stored.room_id == seed.room.id
    assert stored.starts_at == start
    assert stored.ends_at == end


async def test_room_and_building_changes_record_scheduler_events(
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

    building = await async_client.post(
        f"{API}/buildings/", json={"name": "Polo", "code": "P"}, headers=clerk_admin_headers
    )
    assert building.status_code == 201
    room_type_id = await get_school_room_type_id(db_session, org_id, "Normal")
    room = await async_client.post(
        f"{API}/rooms/",
        json={"name": "Sala", "room_type_id": room_type_id, "capacity": 20},
        headers=clerk_admin_headers,
    )
    assert room.status_code == 200
    moved = await async_client.patch(
        f"{API}/rooms/{room.json()['id']}",
        json={"building_id": building.json()["id"]},
        headers=clerk_admin_headers,
    )
    assert moved.status_code == 200
    assert moved.json()["building_id"] == building.json()["id"]

    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent)
            .where(models.SchedulerStateVersionEvent.organization_id == org_id)
            .order_by(models.SchedulerStateVersionEvent.id)
        )
    ).all()
    assert any(
        event.entity_type == "SCHOOL_BUILDING"
        and event.change_scope == models.SchedulerStateChangeScope.FUTURE_IMPACTING
        for event in events
    )
    assert any(
        event.entity_type == "ROOM"
        and event.after_metadata_json.get("building_id") == building.json()["id"]
        for event in events
    )


async def test_building_and_day_changes_record_future_impacting_events(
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
        f"{API}/buildings/",
        json={"name": "Polo Eventos", "code": "PE"},
        headers=clerk_admin_headers,
    )
    assert created.status_code == 201
    building_id = created.json()["id"]
    updated = await async_client.patch(
        f"{API}/buildings/{building_id}",
        json={"name": "Polo Eventos Novo"},
        headers=clerk_admin_headers,
    )
    assert updated.status_code == 200

    _, class_id = await _create_course_and_class(async_client, clerk_admin_headers)
    day = await async_client.post(
        f"{API}/classes/{class_id}/building-days/",
        json={"building_id": building_id, "weekday": 0},
        headers=clerk_admin_headers,
    )
    assert day.status_code == 201
    day_id = day.json()["id"]
    day_update = await async_client.patch(
        f"{API}/classes/{class_id}/building-days/{day_id}",
        json={"weekday": 1},
        headers=clerk_admin_headers,
    )
    assert day_update.status_code == 200
    day_delete = await async_client.delete(
        f"{API}/classes/{class_id}/building-days/{day_id}", headers=clerk_admin_headers
    )
    assert day_delete.status_code == 200

    temporary = await async_client.post(
        f"{API}/buildings/",
        json={"name": "Temporário", "code": "TMP"},
        headers=clerk_admin_headers,
    )
    assert temporary.status_code == 201
    temporary_id = temporary.json()["id"]
    deleted = await async_client.delete(
        f"{API}/buildings/{temporary_id}", headers=clerk_admin_headers
    )
    assert deleted.status_code == 200

    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent)
            .where(models.SchedulerStateVersionEvent.organization_id == org_id)
            .order_by(models.SchedulerStateVersionEvent.id)
        )
    ).all()

    def scopes(entity_type: str, entity_id: int, operation) -> list:
        return [
            event.change_scope
            for event in events
            if event.entity_type == entity_type
            and event.entity_id == str(entity_id)
            and event.operation == operation
        ]

    future = models.SchedulerStateChangeScope.FUTURE_IMPACTING
    assert scopes("SCHOOL_BUILDING", building_id, models.SchedulerStateChangeOperation.CREATE)
    assert scopes("SCHOOL_BUILDING", building_id, models.SchedulerStateChangeOperation.UPDATE)
    assert scopes("SCHOOL_BUILDING", temporary_id, models.SchedulerStateChangeOperation.DELETE)
    assert scopes("CLASS_BUILDING_DAY", day_id, models.SchedulerStateChangeOperation.CREATE)
    assert scopes("CLASS_BUILDING_DAY", day_id, models.SchedulerStateChangeOperation.UPDATE)
    assert scopes("CLASS_BUILDING_DAY", day_id, models.SchedulerStateChangeOperation.DELETE)
    for entity_type, entity_id in (
        ("SCHOOL_BUILDING", building_id),
        ("SCHOOL_BUILDING", temporary_id),
        ("CLASS_BUILDING_DAY", day_id),
    ):
        assert all(
            event.change_scope == future
            for event in events
            if event.entity_type == entity_type and event.entity_id == str(entity_id)
        )


async def test_school_buildings_schema_passes_trigger_and_integrity_audits(
    clean_database, monkeypatch
):
    monkeypatch.setattr(audit_triggers, "engine_async", test_engine)
    assert await audit_triggers._check_triggers() == []
    with sync_test_engine.connect() as connection:
        assert audit_database_integrity._audit_connection(connection) == []


async def test_room_service_update_rejects_a_foreign_building(
    db_session, clerk_admin_headers: dict
):
    org_a, _ = await create_org_and_user(
        db_session,
        clerk_user_id="room_org_a",
        clerk_org_id="room_org_a",
        org_name="Room Org A",
    )
    org_b, _ = await create_org_and_user(
        db_session,
        clerk_user_id="room_org_b",
        clerk_org_id="room_org_b",
        org_name="Room Org B",
    )
    await db_session.commit()
    foreign_building = await db_session.scalar(
        select(models.SchoolBuilding).where(models.SchoolBuilding.organization_id == org_b.id)
    )
    room_type_id = await get_school_room_type_id(db_session, org_a.id, "Normal")
    room = await room_service.create_room(
        db_session,
        schemas.RoomCreate(name="Sala A", room_type_id=room_type_id, capacity=20),
        org_a.id,
    )
    from app.core.exceptions import AppError

    with pytest.raises(AppError) as exc:
        await room_service.update_room(
            db_session,
            room.id,
            schemas.RoomUpdate(building_id=foreign_building.id),
            org_a.id,
        )
    assert exc.value.kind == "not_found"
    assert exc.value.code == "resource_not_found"
