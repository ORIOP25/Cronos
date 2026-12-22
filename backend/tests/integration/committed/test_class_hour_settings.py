"""Phase 4 S5: class hour limits, lunch turns and the paths S6 fills."""

from __future__ import annotations

from functools import partial

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import models
from app.api import deps
from app.config import settings
from app.main import app
from app.scheduler.infrastructure import constructive
from app.scheduler.infrastructure.models import SchedulerProposalV1, SchedulerVersionUnplacedV1
from app.scheduler.infrastructure.proposals import approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.db_fixtures import create_org_and_user
from tests._support.scheduler_v1 import seed_generatable_school
from tests.contracts.test_foundation_endpoints import (
    _create_org_and_admin,
    override_auth_actor,  # noqa: F401 - pytest fixture
)
from tests.integration.committed.test_partial_proposal_lifecycle import (
    MOMENT,
    _enqueue,
    _run_worker,
    _seed_partial_school,
)
from tests.integration.committed.test_scheduler_buildings_snapshot import (
    _add_building,
    _first_building,
)

pytestmark = pytest.mark.postgresql

API = f"{settings.API_V1_STR}/school/settings/class-hours"
DEFAULTS = {
    "class_max_day_minutes": None,
    "class_max_week_minutes": None,
    "short_day_enabled": False,
    "short_day_single_minutes": 180,
    "short_day_each_minutes": 120,
    "short_day_with_group_minutes": 180,
    "lunch_turns": [],
}


async def _school(db_session, suffix: str):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"p4s5_{suffix}",
        clerk_org_id=f"p4s5_org_{suffix}",
        module_minutes=300,
    )
    await db_session.commit()
    return seed, {"Authorization": f"Bearer test_p4s5_{suffix}"}


def _turn(start: str, end: str) -> dict:
    return {"start_time": f"{start}:00", "end_time": f"{end}:00"}


def _body(building_id: int | None = None, *turns: dict, **fields) -> dict:
    lunch = [] if building_id is None else [{"building_id": building_id, "turns": list(turns)}]
    return {**DEFAULTS, "lunch_turns": lunch, **fields}


async def _changes(db_session, organization_id: int) -> int:
    rows = await db_session.scalars(
        select(models.SchedulerStateVersionEvent.id).where(
            models.SchedulerStateVersionEvent.organization_id == organization_id,
            models.SchedulerStateVersionEvent.entity_type == "CLASS_HOUR_SETTINGS",
            # Only these events make a pending proposal stale.
            models.SchedulerStateVersionEvent.change_scope
            == models.SchedulerStateChangeScope.FUTURE_IMPACTING,
        )
    )
    return len(rows.all())


async def test_an_existing_school_has_no_limits_and_the_values_round_trip(async_client, db_session):
    seed, headers = await _school(db_session, "trip")
    first = await _first_building(db_session, seed.organization.id)
    second = await _add_building(db_session, seed.organization.id, name="Anexo", code="AN")
    await db_session.commit()
    assert (await async_client.get(API, headers=headers)).json() == DEFAULTS

    body = {
        "class_max_day_minutes": 420,
        "class_max_week_minutes": 2100,
        "short_day_enabled": True,
        "short_day_single_minutes": 150,
        "short_day_each_minutes": 100,
        "short_day_with_group_minutes": 160,
        "lunch_turns": [
            # Touching turns are valid.
            {
                "building_id": first.id,
                "turns": [_turn("12:30", "13:30"), _turn("13:30", "14:30")],
            },
            {"building_id": second.id, "turns": [_turn("12:00", "13:00")]},
        ],
    }
    saved = await async_client.put(API, headers=headers, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json() == body
    assert (await async_client.get(API, headers=headers)).json() == body
    assert await _changes(db_session, seed.organization.id) == 1

    # An identical PUT records nothing; a replacing PUT removes what it leaves out.
    assert (await async_client.put(API, headers=headers, json=body)).status_code == 200
    assert await _changes(db_session, seed.organization.id) == 1
    assert (await async_client.put(API, headers=headers, json=DEFAULTS)).json() == DEFAULTS
    assert await _changes(db_session, seed.organization.id) == 2


@pytest.mark.parametrize(
    "turns",
    [
        [_turn("12:30", "13:30"), _turn("13:00", "14:00")],
        [_turn("11:00", "12:00"), _turn("12:00", "13:00"), _turn("13:00", "14:00")],
        [_turn("13:00", "13:00")],
        [_turn("14:00", "13:00")],
        [{"start_time": "12:00:00Z", "end_time": "13:00:00"}],
        [{"start_time": "12:00:00Z", "end_time": "13:00:00Z"}],
    ],
    ids=["overlap", "third_turn", "empty", "backwards", "mixed_zones", "with_zone"],
)
async def test_invalid_lunch_turns_are_refused(async_client, db_session, turns):
    seed, headers = await _school(db_session, "turns")
    building = await _first_building(db_session, seed.organization.id)
    await db_session.commit()

    response = await async_client.put(API, headers=headers, json=_body(building.id, *turns))

    assert response.status_code == 422, response.text
    assert (await async_client.get(API, headers=headers)).json() == DEFAULTS


@pytest.mark.parametrize(
    "field",
    [
        "class_max_day_minutes",
        "class_max_week_minutes",
        "short_day_single_minutes",
        "short_day_each_minutes",
        "short_day_with_group_minutes",
    ],
)
async def test_non_positive_minutes_are_refused(async_client, db_session, field):
    _seed, headers = await _school(db_session, "minutes")

    response = await async_client.put(API, headers=headers, json=_body(**{field: 0}))

    assert response.status_code == 422, response.text


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"short_day_single_minutes": 241}, 422),
        ({"short_day_each_minutes": 121}, 422),
        ({"short_day_with_group_minutes": 241}, 422),
        ({}, 200),
        ({"short_day_single_minutes": 241, "short_day_enabled": False}, 200),
    ],
)
async def test_a_short_day_above_the_day_limit_is_refused(async_client, db_session, fields, status):
    _seed, headers = await _school(db_session, "short")
    body = _body(**{"class_max_day_minutes": 240, "short_day_enabled": True, **fields})

    response = await async_client.put(API, headers=headers, json=body)

    assert response.status_code == status, response.text


async def test_another_schools_building_is_not_found(async_client, db_session):
    seed, headers = await _school(db_session, "mine")
    other, _ = await _school(db_session, "theirs")
    theirs = await _first_building(db_session, other.organization.id)
    await db_session.commit()

    response = await async_client.put(
        API, headers=headers, json=_body(theirs.id, _turn("12:00", "13:00"))
    )

    assert response.status_code == 404, response.text
    assert (await async_client.get(API, headers=headers)).json() == DEFAULTS
    assert await _changes(db_session, seed.organization.id) == 0


async def test_a_teacher_without_the_direction_capability_gets_403(async_client, db_session):
    await _school(db_session, "perm")
    await create_org_and_user(
        db_session,
        clerk_user_id="p4s5_plain",
        email="p4s5_plain@test.pt",
        role="teacher",
        clerk_org_id="p4s5_org_perm",
    )
    await db_session.commit()
    headers = {"Authorization": "Bearer test_p4s5_plain"}

    responses = [
        await async_client.get(API, headers=headers),
        await async_client.put(API, headers=headers, json=DEFAULTS),
    ]

    assert [response.status_code for response in responses] == [403] * 2


async def test_the_fingerprint_only_changes_while_a_limit_or_a_turn_is_set(
    async_client, db_session
):
    seed, headers = await _school(db_session, "print")
    building = await _first_building(db_session, seed.organization.id)
    await db_session.commit()
    organization_id, year_id = seed.organization.id, seed.year.id

    async def inputs() -> dict:
        db_session.expire_all()
        snapshot = await SchedulerFingerprintService(db_session).generation_input_snapshot(
            organization_id, year_id, "COMPLETE_GENERATION"
        )
        keys = ("class_hour_limits", "short_day", "lunch_turns")
        # The state counter moves on every recorded change, limits or not.
        return {key: snapshot[key] for key in keys if key in snapshot}

    assert await inputs() == {}
    await async_client.put(API, headers=headers, json=_body(class_max_day_minutes=420))
    assert await inputs() == {"class_hour_limits": {"class_max_day_minutes": 420}}
    await async_client.put(API, headers=headers, json=_body(building.id, _turn("12:00", "13:00")))
    assert list(await inputs()) == ["lunch_turns"]
    await async_client.put(API, headers=headers, json=_body(short_day_enabled=True))
    assert await inputs() == {
        "short_day": {
            "short_day_single_minutes": 180,
            "short_day_each_minutes": 120,
            "short_day_with_group_minutes": 180,
        }
    }
    await async_client.put(API, headers=headers, json=DEFAULTS)
    assert await inputs() == {}


async def test_the_cause_detail_survives_publication_and_the_new_lists_are_empty(
    db_session, monkeypatch
):
    monkeypatch.setattr(
        constructive,
        "UnplacedModule",
        partial(constructive.UnplacedModule, cause_detail="Sala Oficina"),
    )
    seed = await _seed_partial_school(db_session, clerk_user_id="p4s5_d", clerk_org_id="p4s5_od")
    await db_session.commit()
    await _enqueue(db_session, seed, key="p4s5-detail")
    await db_session.commit()
    await _run_worker(monkeypatch)

    pending = await current_proposal(db_session, seed.organization.id)

    assert [item["cause_detail"] for item in pending["unplaced_modules"]] == ["Sala Oficina"]
    assert pending["rule_shortfalls"] == []
    assert pending["exceptions"] == []
    row = await db_session.scalar(select(SchedulerProposalV1))
    assert row.metrics_json["rule_shortfalls"] == row.metrics_json["exceptions"] == []
    await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=row.id,
        decided_by_membership_id=seed.membership.id,
        now_utc=MOMENT,
    )
    assert (await db_session.scalars(select(SchedulerVersionUnplacedV1.cause_detail))).all() == [
        "Sala Oficina"
    ]


async def test_a_new_school_is_born_with_the_recommended_limits(db_session, override_auth_actor):  # noqa: F811
    org, user, membership = await _create_org_and_admin(
        db_session, "New Hours", "p4s8_new", models.OrganizationFoundationStatus.NOT_STARTED
    )
    await db_session.commit()
    override_auth_actor(
        deps.Actor(
            account_id=user.id,
            clerk_user_id=user.clerk_user_id,
            organization_id=org.id,
            membership_id=membership.id,
            can_admin=True,
            can_teach=False,
            teacher_id=None,
        )
    )
    draft = {
        "school_start_date": "2025-09-15",
        "school_hard_end_date": "2026-07-31",
        "repair_stability_window_days": 14,
        "days_of_week": [0, 1, 2, 3, 4],
        "opening_time": "08:30:00",
        "closing_time": "17:30:00",
        "slot_duration_minutes": 50,
        "break_duration_minutes": 10,
        "lunch_window_start": "12:30:00",
        "lunch_window_end": "14:00:00",
        "lunch_min_duration_minutes": 60,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put(
            "/api/v1/foundation/draft",
            json={"expected_version": 0, "current_step": 2, "data": draft},
        )
        completed = await client.post(
            "/api/v1/foundation/complete", json={"expected_version": 1, "confirmed": True}
        )
        read = await client.get(API)

    assert (saved.status_code, completed.status_code) == (200, 200), completed.text
    assert read.json() == {**DEFAULTS, "class_max_day_minutes": 420, "class_max_week_minutes": 2100}
