"""Publication by periods (Phase 6, feature 3a): store, option and direction API.

Covers W03 to W06, W11 and W23 with the risks F6-R05, R23, R24, R34,
R43 to R46, R56, R60, R61, R63 and R64.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import inspect, select, text

from alembic import command
from app import models, schemas
from app.api.v1.endpoints import scheduler as scheduler_endpoint
from app.scheduler.infrastructure import publication
from app.scheduler.infrastructure.models import (
    SchedulerJobV1,
    SchedulerLessonLogV1,
    SchedulerProposalV1,
    SchedulerVersionUnplacedV1,
)
from app.services import settings_service
from app.services.school_year_reset_service import SchoolYearResetService
from scripts import audit_database_integrity, audit_triggers
from tests._support.db_fixtures import (
    _alembic_config,
    sync_test_engine,
    test_engine,
)
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_v1_assignment,
)

pytestmark = pytest.mark.postgresql

API = "/api/v1"
DAY = datetime(2027, 2, 10, 12, tzinfo=UTC)


def _freeze(monkeypatch, moment: datetime = DAY) -> None:
    monkeypatch.setattr(scheduler_endpoint, "_now", lambda: moment)


def _headers(tag: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_pub_{tag}|pub_{tag}_org"}


async def _seed(
    db_session,
    *,
    tag: str,
    start: date = date(2026, 9, 1),
    hard_end: date = date(2027, 7, 31),
    enabled: bool = False,
    published_until: date | None = None,
    with_version: bool = True,
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"pub_{tag}",
        clerk_org_id=f"pub_{tag}_org",
    )
    seed.year.start_date = start
    seed.year.hard_end_date = hard_end
    settings = models.OrganizationSettings(
        organization_id=seed.organization.id,
        school_start_date=start,
        school_hard_end_date=hard_end,
        publish_by_periods_enabled=enabled,
    )
    db_session.add(settings)
    version = None
    if with_version:
        version = await add_version(db_session, seed, status="ACTIVE", digest="a" * 64)
        seed.state.active_schedule_version_id = str(version.id)
        seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    seed.state.published_until = published_until
    await db_session.commit()
    return seed, settings, version


async def _add_absence(
    db_session,
    seed,
    version,
    *,
    stable_key: str,
    day: date,
    status: str = "OCCURRENCE",
    decision: str | None = None,
):
    start, end = lesson_interval(day, 10, 60)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=stable_key,
        school_date=day,
        start=start,
        end=end,
    )
    moment = datetime.combine(day, datetime.min.time(), tzinfo=UTC).replace(hour=12)
    log = SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=lesson.id,
        status=status,
        decision=decision,
        decided_at=moment if decision is not None else None,
        logged_by_membership_id=seed.membership.id,
        logged_at=moment,
        revision=1,
        created_at=moment,
        updated_at=moment,
    )
    db_session.add(log)
    await db_session.flush()
    return lesson


async def _add_unplaced(db_session, seed, version, *, key: str, minutes: int) -> None:
    db_session.add(
        SchedulerVersionUnplacedV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            version_id=version.id,
            assignment_id=seed.assignment.id,
            teaching_unit_key=f"unit:{key}",
            module_id=seed.module.id,
            unplaced_minutes=minutes,
            cause_code="NO_ELIGIBLE_ROOM",
        )
    )
    await db_session.flush()


async def _add_job(
    db_session,
    seed,
    version,
    *,
    status: str,
    origin: str,
    moment: datetime,
):
    terminal = status in ("SUCCEEDED", "CANCELLED", "STALE", "FAILED", "INFEASIBLE", "INCONCLUSIVE")
    job = SchedulerJobV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        strategy="COMPLETE_GENERATION",
        status=status,
        origin=origin,
        revision=1,
        attempt_token=1,
        requested_by_membership_id=seed.membership.id,
        base_version_id=version.id if version is not None else None,
        input_revision_used=seed.state.input_revision,
        planning_revision_used=seed.state.planning_revision,
        snapshot_digest="b" * 64,
        queued_at=moment,
        started_at=moment if status in ("RUNNING", "VALIDATING") or terminal else None,
        finished_at=moment if terminal else None,
    )
    db_session.add(job)
    await db_session.flush()
    return job


async def _add_pending_proposal(db_session, seed, version, *, moment: datetime):
    job = await _add_job(
        db_session,
        seed,
        version,
        status="SUCCEEDED",
        origin=f"publication-proposal:{seed.organization.id}",
        moment=moment,
    )
    proposal = SchedulerProposalV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        job_id=job.id,
        base_version_id=version.id if version is not None else None,
        status="PENDING",
        snapshot_digest="b" * 64,
        policy_version="test",
        input_revision_used=seed.state.input_revision,
        planning_revision_used=seed.state.planning_revision,
        created_at=moment,
    )
    db_session.add(proposal)
    await db_session.flush()
    return job, proposal


# ==========================================
#  W03 — migration, checks and audits
# ==========================================


def test_migration_0030_adds_publication_columns_defaulting_to_off(clean_database):
    config = _alembic_config()
    try:
        command.downgrade(config, "0029_bootstrap_display_name")
        with sync_test_engine.connect() as connection:
            inspector = inspect(connection)
            settings_columns = {
                column["name"] for column in inspector.get_columns("organization_settings")
            }
            state_columns = {
                column["name"] for column in inspector.get_columns("scheduler_school_year_state")
            }
        assert "publish_by_periods_enabled" not in settings_columns
        assert "published_until" not in state_columns

        command.upgrade(config, "head")

        with sync_test_engine.connect() as connection:
            inspector = inspect(connection)
            settings = {
                column["name"]: column for column in inspector.get_columns("organization_settings")
            }
            state = {
                column["name"]: column
                for column in inspector.get_columns("scheduler_school_year_state")
            }
        assert settings["publish_by_periods_enabled"]["nullable"] is False
        assert state["published_until"]["nullable"] is True

        with sync_test_engine.begin() as connection:
            organization_id = connection.scalar(
                text(
                    "INSERT INTO public.organization"
                    " (name, clerk_org_id, plan_status, foundation_status)"
                    " VALUES ('Escola', 'pub_migration_default', 'active', 'NOT_STARTED')"
                    " RETURNING id"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO public.organization_settings (organization_id)"
                    " VALUES (:organization_id)"
                ),
                {"organization_id": organization_id},
            )
            enabled = connection.scalar(
                text(
                    "SELECT publish_by_periods_enabled FROM public.organization_settings"
                    " WHERE organization_id = :organization_id"
                ),
                {"organization_id": organization_id},
            )
        assert enabled is False
        command.check(config)
    finally:
        command.upgrade(config, "head")


def test_models_match_the_migrated_schema(clean_database):
    config = _alembic_config()
    command.upgrade(config, "head")
    command.check(config)


def test_integrity_audit_accepts_the_migrated_test_database(clean_database):
    with sync_test_engine.connect() as connection:
        assert audit_database_integrity._audit_connection(connection) == []


async def test_trigger_audit_accepts_the_migrated_test_database(clean_database, monkeypatch):
    monkeypatch.setattr(audit_triggers, "engine_async", test_engine)
    assert await audit_triggers._check_triggers() == []


# ==========================================
#  W08 (part 3a) — visible_until
# ==========================================


async def test_visible_until_distinguishes_disabled_nothing_and_a_date(db_session):
    seed, settings, _version = await _seed(
        db_session,
        tag="visible",
        enabled=False,
        published_until=None,
    )

    view = await publication.visible_until(db_session, seed.organization.id)
    assert (view.enabled, view.published_until) == (False, None)
    assert view.includes(date(2030, 1, 1)) is True

    settings.publish_by_periods_enabled = True
    seed.state.published_until = date(2027, 3, 7)
    await db_session.flush()

    view = await publication.visible_until(db_session, seed.organization.id)
    assert (view.enabled, view.published_until) == (True, date(2027, 3, 7))
    assert view.includes(date(2027, 3, 7)) is True
    assert view.includes(date(2027, 3, 8)) is False

    seed.state.published_until = None
    await db_session.flush()

    view = await publication.visible_until(db_session, seed.organization.id)
    assert (view.enabled, view.published_until) == (True, None)
    assert view.includes(date(2027, 3, 7)) is False


# ==========================================
#  Defaults and option (W05, F6-D04, settings read)
# ==========================================


async def test_publication_status_defaults_off_and_settings_expose_the_flag(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    await _seed(
        db_session,
        tag="defaults",
        enabled=False,
        with_version=False,
    )
    headers = _headers("defaults")

    response = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["enabled"] is False
    assert state["published_until"] is None
    assert state["proposed_until"] == "2027-03-07"
    assert state["can_publish"] is False
    assert state["limit_reason"] is None
    assert state["pending_absences_in_period"] == 0
    assert state["unplaced_minutes_in_year"] == 0

    settings_response = await async_client.get(f"{API}/school/settings/", headers=headers)
    assert settings_response.status_code == 200, settings_response.text
    assert settings_response.json()["publish_by_periods_enabled"] is False

    enable = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": True},
        headers=headers,
    )
    assert enable.status_code == 200, enable.text
    assert enable.json()["enabled"] is True
    assert enable.json()["published_until"] is None
    assert enable.json()["can_publish"] is False
    assert enable.json()["limit_reason"] == "Aprove primeiro um horário."

    settings_response = await async_client.get(f"{API}/school/settings/", headers=headers)
    assert settings_response.json()["publish_by_periods_enabled"] is True


# ==========================================
#  R23 (W04) — publish only raises input_revision
# ==========================================


async def test_r23_publish_only_raises_input_revision_and_records_an_event(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, _settings, _version = await _seed(
        db_session,
        tag="r23",
        enabled=True,
        published_until=date(2027, 2, 7),
    )
    headers = _headers("r23")
    before_status = await async_client.get(f"{API}/scheduler/status", headers=headers)
    assert before_status.status_code == 200, before_status.text
    before_payload = before_status.json()

    response = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["published_until"] == "2027-03-07"

    after_status = await async_client.get(f"{API}/scheduler/status", headers=headers)
    assert after_status.status_code == 200, after_status.text
    after_payload = after_status.json()
    assert after_payload["revisions"]["planning"] == before_payload["revisions"]["planning"]
    assert after_payload["revisions"]["input"] == before_payload["revisions"]["input"] + 1
    assert (
        after_payload["revisions"]["last_completed_planning"]
        == (before_payload["revisions"]["last_completed_planning"])
    )
    assert after_payload["eligibility"] == before_payload["eligibility"]

    await db_session.refresh(seed.state)
    state = seed.state
    assert state.planning_revision == 0
    assert state.input_revision == 1
    assert state.scheduler_state_version == 0
    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent).where(
                models.SchedulerStateVersionEvent.organization_id == seed.organization.id,
                models.SchedulerStateVersionEvent.entity_type == "SCHEDULE_PUBLICATION",
            )
        )
    ).all()
    assert len(events) == 1
    event = events[0]
    assert event.change_scope == models.SchedulerStateChangeScope.PAST_ONLY
    assert event.version_before == event.version_after == 0
    assert event.before_metadata_json == {"published_until": "2027-02-07"}
    assert event.after_metadata_json == {"published_until": "2027-03-07"}
    assert event.changed_by_membership_id == seed.membership.id


# ==========================================
#  R05 / R24 — expected date and concurrent publication
# ==========================================


async def test_r05_stale_expected_published_until_returns_409_with_current_date(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, _settings, _version = await _seed(
        db_session,
        tag="r05",
        enabled=True,
        published_until=date(2027, 3, 7),
    )
    headers = _headers("r05")

    stale = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-04-04", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "publication_conflict"
    assert detail["context"]["published_until"] == "2027-03-07"

    missing_expected = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-04-04", "expected_published_until": None},
        headers=headers,
    )
    assert missing_expected.status_code == 409, missing_expected.text
    assert missing_expected.json()["detail"]["context"]["published_until"] == "2027-03-07"

    await db_session.refresh(seed.state)
    assert seed.state.published_until == date(2027, 3, 7)
    assert seed.state.input_revision == 0
    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent).where(
                models.SchedulerStateVersionEvent.organization_id == seed.organization.id
            )
        )
    ).all()
    assert events == []


async def test_r24_two_people_publish_at_once_one_wins_and_other_gets_409(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, _settings, _version = await _seed(
        db_session,
        tag="r24",
        enabled=True,
        published_until=date(2027, 2, 7),
    )
    headers = _headers("r24")
    body = {"published_until": "2027-03-07", "expected_published_until": "2027-02-07"}

    first, second = await asyncio.gather(
        async_client.post(f"{API}/scheduler/publication", json=body, headers=headers),
        async_client.post(f"{API}/scheduler/publication", json=body, headers=headers),
    )

    assert sorted([first.status_code, second.status_code]) == [200, 409]
    loser = first if first.status_code == 409 else second
    assert loser.json()["detail"]["code"] == "publication_conflict"
    assert loser.json()["detail"]["context"]["published_until"] == "2027-03-07"

    await db_session.refresh(seed.state)
    assert seed.state.published_until == date(2027, 3, 7)
    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent).where(
                models.SchedulerStateVersionEvent.organization_id == seed.organization.id,
                models.SchedulerStateVersionEvent.entity_type == "SCHEDULE_PUBLICATION",
            )
        )
    ).all()
    assert len(events) == 1


# ==========================================
#  R34 / R56 / R60 / R61 — proposed date
# ==========================================


async def test_r34_end_of_year_proposes_hard_end_and_rejects_the_next_day(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 6, 30, 12, tzinfo=UTC))
    _seed_row, _settings, _version = await _seed(
        db_session,
        tag="r34",
        hard_end=date(2027, 7, 2),
        enabled=True,
        published_until=date(2027, 6, 27),
    )
    headers = _headers("r34")

    status = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    assert status.status_code == 200, status.text
    payload = status.json()
    assert payload["proposed_until"] == "2027-07-02"
    assert payload["max_publish_date"] == "2027-07-02"
    assert payload["can_publish"] is True
    assert payload["limit_reason"] is None

    refused = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-07-03", "expected_published_until": "2027-06-27"},
        headers=headers,
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "publication_date_out_of_range"

    accepted = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-07-02", "expected_published_until": "2027-06-27"},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["published_until"] == "2027-07-02"
    assert accepted.json()["can_publish"] is False
    assert accepted.json()["limit_reason"] == "Publicado até ao fim do ano"


async def test_w06_twelve_week_cap_limits_publication_and_explains_why(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    _seed_row, _settings, _version = await _seed(
        db_session,
        tag="cap12",
        enabled=True,
        published_until=date(2027, 5, 2),
    )
    headers = _headers("cap12")

    status = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    assert status.status_code == 200, status.text
    payload = status.json()
    assert payload["max_publish_date"] == "2027-05-02"
    assert payload["proposed_until"] == "2027-05-02"
    assert payload["can_publish"] is False
    assert payload["limit_reason"] == "Já tem 12 semanas publicadas"

    refused = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-05-03", "expected_published_until": "2027-05-02"},
        headers=headers,
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "publication_date_out_of_range"


async def test_r56_forgotten_period_proposes_four_weeks_from_this_monday(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 2, 25, 12, tzinfo=UTC))
    _seed_row, _settings, _version = await _seed(
        db_session,
        tag="r56",
        enabled=True,
        published_until=date(2027, 2, 7),
    )
    headers = _headers("r56")

    status = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    assert status.status_code == 200, status.text
    payload = status.json()
    assert payload["proposed_until"] == "2027-03-21"
    assert payload["min_withdraw_date"] == "2027-02-28"
    assert payload["can_publish"] is True

    published = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-21", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    assert published.json()["published_until"] == "2027-03-21"


async def test_r60_before_the_year_nothing_is_published_and_proposal_starts_at_school(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 8, 20, 12, tzinfo=UTC))
    _seed_row, _settings, _version = await _seed(
        db_session,
        tag="r60",
        start=date(2027, 9, 13),
        hard_end=date(2028, 7, 31),
        enabled=False,
        published_until=None,
    )
    headers = _headers("r60")

    enable = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": True},
        headers=headers,
    )
    assert enable.status_code == 200, enable.text
    assert enable.json()["enabled"] is True
    assert enable.json()["published_until"] is None

    status = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    payload = status.json()
    assert payload["published_until"] is None
    assert payload["proposed_until"] == "2027-10-10"
    assert payload["min_withdraw_date"] == "2027-08-22"
    assert payload["can_publish"] is True

    too_early = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-08-25", "expected_published_until": None},
        headers=headers,
    )
    assert too_early.status_code == 422, too_early.text
    assert too_early.json()["detail"]["code"] == "publication_date_out_of_range"

    published = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-10-10", "expected_published_until": None},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    assert published.json()["published_until"] == "2027-10-10"


async def test_r61_reset_clears_publication_and_new_schedule_proposes_from_this_monday(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, settings, version = await _seed(
        db_session,
        tag="r61",
        enabled=True,
        published_until=date(2027, 2, 7),
    )
    result = await SchoolYearResetService(db_session).reset_year(
        seed.organization.id,
        reset_by_membership_id=seed.membership.id,
    )
    await db_session.commit()
    assert result.previous_school_year_id == seed.year.id
    await db_session.refresh(seed.state)
    await db_session.refresh(settings)
    await db_session.refresh(version)
    state = seed.state
    assert state.published_until is None
    assert state.active_schedule_version_id is None
    assert settings.publish_by_periods_enabled is True
    assert version.status == "SUPERSEDED"

    new_version = await add_version(db_session, seed, status="ACTIVE", digest="c" * 64)
    state.active_schedule_version_id = str(new_version.id)
    state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.commit()
    headers = _headers("r61")

    status = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    assert status.status_code == 200, status.text
    payload = status.json()
    assert payload["published_until"] is None
    assert payload["proposed_until"] == "2027-03-07"
    assert payload["can_publish"] is True

    published = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": None},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    assert published.json()["published_until"] == "2027-03-07"


# ==========================================
#  W11 — generation, proposals, schedule required
# ==========================================


async def test_r43_publish_without_approved_schedule_is_refused(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, _settings, _version = await _seed(
        db_session,
        tag="r43",
        enabled=False,
        with_version=False,
    )
    headers = _headers("r43")

    enable = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": True},
        headers=headers,
    )
    assert enable.status_code == 200, enable.text
    assert enable.json()["published_until"] is None

    refused = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": None},
        headers=headers,
    )
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "publication_no_schedule"
    assert detail["message"] == "Aprove primeiro um horário."

    status = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    assert status.json()["published_until"] is None
    assert status.json()["can_publish"] is False
    assert status.json()["limit_reason"] == "Aprove primeiro um horário."

    version = await add_version(db_session, seed, status="ACTIVE", digest="d" * 64)
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.commit()

    accepted = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": None},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["published_until"] == "2027-03-07"


async def test_r44_pending_proposal_blocks_publish_and_remains_pending(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, _settings, version = await _seed(
        db_session,
        tag="r44",
        enabled=True,
        published_until=date(2027, 2, 7),
    )
    _job, proposal = await _add_pending_proposal(db_session, seed, version, moment=DAY)
    await db_session.commit()
    headers = _headers("r44")

    refused = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "publication_proposal_pending"
    assert detail["message"] == "Aprove ou rejeite primeiro a proposta."

    await db_session.refresh(seed.state)
    await db_session.refresh(proposal)
    state = seed.state
    stored_proposal = proposal
    assert state.published_until == date(2027, 2, 7)
    assert stored_proposal.status == "PENDING"
    assert stored_proposal.decided_at is None

    stored_proposal.status = "REJECTED"
    stored_proposal.decided_at = DAY
    stored_proposal.decided_by_membership_id = seed.membership.id
    await db_session.commit()

    accepted = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["published_until"] == "2027-03-07"


@pytest.mark.parametrize("job_status", ["QUEUED", "RUNNING"])
async def test_r45_active_generation_blocks_publish_withdraw_and_switches(
    async_client,
    db_session,
    monkeypatch,
    job_status,
):
    _freeze(monkeypatch)
    tag = f"r45_{job_status.lower()}"
    seed, _settings, version = await _seed(
        db_session,
        tag=tag,
        enabled=True,
        published_until=date(2027, 2, 7),
    )
    job = await _add_job(
        db_session,
        seed,
        version,
        status=job_status,
        origin=f"publication-job:{tag}",
        moment=DAY,
    )
    await db_session.commit()
    headers = _headers(tag)

    publish = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert publish.status_code == 409, publish.text
    assert publish.json()["detail"]["code"] == "publication_generation_active"
    assert publish.json()["detail"]["message"] == "Aguarde que a geração termine."

    withdraw = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-02-01", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert withdraw.status_code == 409, withdraw.text
    assert withdraw.json()["detail"]["code"] == "publication_generation_active"

    disable = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": False},
        headers=headers,
    )
    assert disable.status_code == 409, disable.text
    assert disable.json()["detail"]["code"] == "publication_generation_active"

    await db_session.refresh(seed.state)
    await db_session.refresh(job)
    stored_settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    await db_session.refresh(stored_settings)
    state = seed.state
    stored_job = job
    assert state.published_until == date(2027, 2, 7)
    assert stored_job.status == job_status
    assert stored_settings.publish_by_periods_enabled is True

    stored_job.status = "CANCELLED"
    stored_job.result_code = "CANCELLED"
    stored_job.stop_reason = "CANCELLED"
    stored_job.finished_at = DAY
    await db_session.commit()

    accepted = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["published_until"] == "2027-03-07"


async def test_w11_enabling_is_refused_while_a_generation_is_queued(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, _settings, version = await _seed(
        db_session,
        tag="w11enable",
        enabled=False,
        published_until=None,
    )
    await _add_job(
        db_session,
        seed,
        version,
        status="QUEUED",
        origin="publication-job:w11enable",
        moment=DAY,
    )
    await db_session.commit()

    refused = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": True},
        headers=_headers("w11enable"),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "publication_generation_active"
    assert refused.json()["detail"]["message"] == "Aguarde que a geração termine."

    await db_session.refresh(seed.state)
    settings_row = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    await db_session.refresh(settings_row)
    assert seed.state.published_until is None
    assert settings_row.publish_by_periods_enabled is False


# ==========================================
#  R46 — counts in the dialog
# ==========================================


async def test_r46_counts_pending_absences_in_period_and_unplaced_minutes_in_year(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch)
    seed, _settings, version = await _seed(
        db_session,
        tag="r46",
        enabled=True,
        published_until=date(2027, 2, 7),
    )
    for index, day in enumerate(
        (date(2027, 2, 9), date(2027, 2, 15), date(2027, 3, 5)),
        start=1,
    ):
        await _add_absence(
            db_session,
            seed,
            version,
            stable_key=f"inside:{index}",
            day=day,
        )
    await _add_absence(
        db_session,
        seed,
        version,
        stable_key="before",
        day=date(2027, 1, 20),
    )
    await _add_absence(
        db_session,
        seed,
        version,
        stable_key="after",
        day=date(2027, 3, 10),
    )
    await _add_absence(
        db_session,
        seed,
        version,
        stable_key="decided",
        day=date(2027, 2, 16),
        decision="GAP",
    )
    await _add_unplaced(db_session, seed, version, key="a", minutes=400)
    await _add_unplaced(db_session, seed, version, key="b", minutes=320)
    candidate = await add_version(db_session, seed, status="CANDIDATE", digest="e" * 64)
    await _add_unplaced(db_session, seed, candidate, key="c", minutes=600)
    await db_session.commit()
    headers = _headers("r46")

    status = await async_client.get(f"{API}/scheduler/publication", headers=headers)
    assert status.status_code == 200, status.text
    payload = status.json()
    assert payload["pending_absences_in_period"] == 3
    assert payload["unplaced_minutes_in_year"] == 720
    assert payload["can_publish"] is True

    published = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-03-07", "expected_published_until": "2027-02-07"},
        headers=headers,
    )
    assert published.status_code == 200, published.text


# ==========================================
#  R63 — C01, C04, C05, C09 through the API
# ==========================================


async def test_r63_c01_enable_publishes_until_sunday_and_c09_disable_clears(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 2, 24, 12, tzinfo=UTC))
    seed, _settings, _version = await _seed(
        db_session,
        tag="r63a",
        enabled=False,
        published_until=None,
    )
    headers = _headers("r63a")

    enabled = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": True},
        headers=headers,
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True
    assert enabled.json()["published_until"] == "2027-02-28"

    settings_response = await async_client.get(f"{API}/school/settings/", headers=headers)
    assert settings_response.json()["publish_by_periods_enabled"] is True

    disabled = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": False},
        headers=headers,
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False
    assert disabled.json()["published_until"] is None
    assert disabled.json()["can_publish"] is False

    await db_session.refresh(seed.state)
    settings_row = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    await db_session.refresh(settings_row)
    state = seed.state
    assert state.published_until is None
    assert settings_row.publish_by_periods_enabled is False
    assert state.input_revision == 2
    assert state.planning_revision == 0
    events = (
        await db_session.scalars(
            select(models.SchedulerStateVersionEvent)
            .where(
                models.SchedulerStateVersionEvent.organization_id == seed.organization.id,
                models.SchedulerStateVersionEvent.entity_type == "SCHEDULE_PUBLICATION",
            )
            .order_by(models.SchedulerStateVersionEvent.id)
        )
    ).all()
    assert len(events) == 2
    assert [event.change_scope for event in events] == [
        models.SchedulerStateChangeScope.PAST_ONLY,
        models.SchedulerStateChangeScope.PAST_ONLY,
    ]
    assert events[0].after_metadata_json == {
        "enabled": True,
        "published_until": "2027-02-28",
    }
    assert events[1].after_metadata_json == {
        "enabled": False,
        "published_until": None,
    }
    view = await publication.visible_until(db_session, seed.organization.id)
    assert (view.enabled, view.published_until) == (False, None)


async def test_r63_c04_withdraw_to_an_earlier_allowed_week_is_accepted(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 2, 15, 12, tzinfo=UTC))
    _seed_row, _settings, _version = await _seed(
        db_session,
        tag="r63b",
        enabled=True,
        published_until=date(2027, 3, 7),
    )
    headers = _headers("r63b")

    withdrawn = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-02-21", "expected_published_until": "2027-03-07"},
        headers=headers,
    )
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["published_until"] == "2027-02-21"
    assert withdrawn.json()["min_withdraw_date"] == "2027-02-21"


async def test_r63_c05_withdraw_before_sunday_of_this_week_is_refused(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 2, 24, 12, tzinfo=UTC))
    seed, _settings, _version = await _seed(
        db_session,
        tag="r63c",
        enabled=True,
        published_until=date(2027, 3, 7),
    )
    headers = _headers("r63c")

    refused = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-02-26", "expected_published_until": "2027-03-07"},
        headers=headers,
    )
    assert refused.status_code in (409, 422), refused.text
    assert refused.json()["detail"]["code"] == "publication_week_started"
    assert refused.json()["detail"]["message"] == "Esta semana já começou."

    await db_session.refresh(seed.state)
    assert seed.state.published_until == date(2027, 3, 7)

    accepted = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-02-28", "expected_published_until": "2027-03-07"},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["published_until"] == "2027-02-28"


async def test_r63_pending_proposal_blocks_withdraw_enable_and_disable(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 2, 24, 12, tzinfo=UTC))
    published_seed, _settings, version = await _seed(
        db_session,
        tag="r63d",
        enabled=True,
        published_until=date(2027, 3, 7),
    )
    await _add_pending_proposal(db_session, published_seed, version, moment=DAY)

    off_seed, _off_settings, off_version = await _seed(
        db_session,
        tag="r63e",
        enabled=False,
        published_until=None,
    )
    await _add_pending_proposal(db_session, off_seed, off_version, moment=DAY)
    await db_session.commit()

    withdraw = await async_client.post(
        f"{API}/scheduler/publication",
        json={"published_until": "2027-02-28", "expected_published_until": "2027-03-07"},
        headers=_headers("r63d"),
    )
    assert withdraw.status_code == 409, withdraw.text
    assert withdraw.json()["detail"]["code"] == "publication_proposal_pending"
    assert withdraw.json()["detail"]["message"] == "Aprove ou rejeite primeiro a proposta."

    disable = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": False},
        headers=_headers("r63d"),
    )
    assert disable.status_code == 409, disable.text
    assert disable.json()["detail"]["code"] == "publication_proposal_pending"

    enable = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": True},
        headers=_headers("r63e"),
    )
    assert enable.status_code == 409, enable.text
    assert enable.json()["detail"]["code"] == "publication_proposal_pending"

    await db_session.refresh(published_seed.state)
    first_settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == published_seed.organization.id
        )
    )
    second_settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == off_seed.organization.id
        )
    )
    await db_session.refresh(first_settings)
    await db_session.refresh(second_settings)
    first_state = published_seed.state
    assert first_state.published_until == date(2027, 3, 7)
    assert first_settings.publish_by_periods_enabled is True
    assert second_settings.publish_by_periods_enabled is False


# ==========================================
#  W05 — initial publication never passes hard_end_date
# ==========================================


async def test_w05_enabling_caps_initial_publication_at_hard_end_date(
    async_client,
    db_session,
    monkeypatch,
):
    _freeze(monkeypatch, datetime(2027, 7, 1, 12, tzinfo=UTC))
    _seed_row, _settings, _version = await _seed(
        db_session,
        tag="w05cap",
        hard_end=date(2027, 7, 2),
        enabled=False,
        published_until=None,
    )

    enabled = await async_client.put(
        f"{API}/scheduler/publication/settings",
        json={"enabled": True},
        headers=_headers("w05cap"),
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["published_until"] == "2027-07-02"


# ==========================================
#  R64 (W23) — shortening the year trims only when past the new end
# ==========================================


async def test_r64_shortening_the_year_trims_published_until_only_when_past_new_end(
    db_session,
):
    cases = (
        ("r64a", date(2027, 3, 7), date(2027, 3, 7)),
        ("r64b", date(2027, 7, 2), date(2027, 6, 25)),
        ("r64c", None, None),
    )
    for tag, published, expected in cases:
        seed, _settings, _version = await _seed(
            db_session,
            tag=tag,
            hard_end=date(2027, 7, 2),
            enabled=True,
            published_until=published,
        )
        await settings_service.upsert_settings(
            db_session,
            seed.organization.id,
            schemas.OrganizationSettingsUpsert(school_hard_end_date=date(2027, 6, 25)),
            changed_by_membership_id=seed.membership.id,
        )
        await db_session.commit()
        await db_session.refresh(seed.state)
        await db_session.refresh(seed.year)
        assert seed.state.published_until == expected, tag
        assert seed.year.hard_end_date == date(2027, 6, 25), tag
