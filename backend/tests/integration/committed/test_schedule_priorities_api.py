from datetime import UTC, date, datetime

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import models
from app.api import deps
from app.main import app
from app.scheduler.domain.priorities import SCHOOL_DEFAULT_LEVELS
from app.scheduler.infrastructure.models import SchedulerJobV1, SchedulerProposalV1
from tests._support.db_fixtures import create_org_and_user
from tests.contracts.test_foundation_endpoints import (
    _create_org_and_admin,
    override_auth_actor,  # noqa: F401 - pytest fixture
)

ENDPOINT = "/api/v1/school/settings/schedule-priorities"


def _changed_levels() -> dict[str, int]:
    levels = dict(SCHOOL_DEFAULT_LEVELS)
    levels["class_gaps"] = 3
    return levels


async def test_schedule_priorities_are_admin_only_tenant_scoped_and_strict(
    async_client, db_session, clerk_admin_headers, clerk_teacher_headers
):
    org_a = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    settings = models.OrganizationSettings(organization_id=org_a.id)
    db_session.add(settings)
    await db_session.commit()

    defaults = {
        "levels": {**SCHOOL_DEFAULT_LEVELS, "subject_together": 0},
        "defaults": dict(SCHOOL_DEFAULT_LEVELS),
    }
    response = await async_client.get(ENDPOINT, headers=clerk_admin_headers)
    assert response.status_code == 200
    assert response.json() == defaults

    levels = _changed_levels()
    saved = await async_client.put(ENDPOINT, json={"levels": levels}, headers=clerk_admin_headers)
    assert saved.status_code == 200
    assert saved.json() == {"levels": levels, "defaults": dict(SCHOOL_DEFAULT_LEVELS)}

    malformed = [
        {"levels": {**levels, "class_gaps": 5}},
        {"levels": {key: value for key, value in levels.items() if key != "class_gaps"}},
        {"levels": {**levels, "finish_early": 0}},
        {"levels": {**levels, "unexpected": 1}},
        {"levels": {**levels, "class_gaps": True}},
        {"levels": {**levels, "class_gaps": 2.5}},
    ]
    for payload in malformed:
        invalid = await async_client.put(ENDPOINT, json=payload, headers=clerk_admin_headers)
        assert invalid.status_code == 422
        assert invalid.json()["detail"]["code"] == "schedule_priorities_invalid"
        assert invalid.json()["detail"]["message"] == "Escolha um nível de 0 a 4 em cada critério."

    teacher = await async_client.get(ENDPOINT, headers=clerk_teacher_headers)
    assert teacher.status_code == 403
    teacher_write = await async_client.put(
        ENDPOINT, json={"levels": levels}, headers=clerk_teacher_headers
    )
    assert teacher_write.status_code == 403

    org_b, _ = await create_org_and_user(
        db_session,
        clerk_user_id="priority_org_b_admin",
        email="priority-org-b@test.com",
        clerk_org_id="org_priority_b",
    )
    db_session.add(models.OrganizationSettings(organization_id=org_b.id))
    await db_session.commit()
    org_b_response = await async_client.get(
        ENDPOINT,
        headers={"Authorization": "Bearer test_priority_org_b_admin"},
    )
    assert org_b_response.status_code == 200
    assert org_b_response.json() == defaults


async def test_schedule_priorities_read_ignores_a_stored_legacy_finish_early(
    async_client, db_session, clerk_admin_headers
):
    organization = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    legacy = {**SCHOOL_DEFAULT_LEVELS, "finish_early": 0}
    db_session.add(
        models.OrganizationSettings(organization_id=organization.id, schedule_priorities=legacy)
    )
    await db_session.commit()

    response = await async_client.get(ENDPOINT, headers=clerk_admin_headers)

    assert response.status_code == 200
    assert response.json()["levels"] == dict(SCHOOL_DEFAULT_LEVELS)


async def test_schedule_priorities_missing_settings_returns_not_found(
    async_client, clerk_admin_headers
):
    response = await async_client.get(ENDPOINT, headers=clerk_admin_headers)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "settings_not_found"
    assert response.json()["detail"]["message"] == "Configurações da escola não encontradas"


async def test_schedule_priorities_change_stales_pending_proposal_and_identical_save_is_noop(
    async_client, db_session, clerk_admin_headers
):
    organization = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    settings = models.OrganizationSettings(organization_id=organization.id)
    year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
        is_active=True,
    )
    db_session.add_all([settings, year])
    await db_session.flush()
    state = models.SchedulerSchoolYearState(organization_id=organization.id, school_year_id=year.id)
    db_session.add(state)
    await db_session.flush()
    job = SchedulerJobV1(
        organization_id=organization.id,
        school_year_id=year.id,
        strategy="COMPLETE_GENERATION",
        status="SUCCEEDED",
        origin="schedule-priority-test",
        revision=1,
        queued_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
        input_revision_used=0,
        planning_revision_used=0,
        snapshot_digest="a" * 64,
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        SchedulerProposalV1(
            organization_id=organization.id,
            school_year_id=year.id,
            job_id=job.id,
            status="PENDING",
            snapshot_digest="a" * 64,
            policy_version="baseline-v1",
            input_revision_used=0,
            planning_revision_used=0,
            created_at=datetime.now(UTC),
        )
    )
    await db_session.commit()

    levels = _changed_levels()
    changed = await async_client.put(ENDPOINT, json={"levels": levels}, headers=clerk_admin_headers)
    assert changed.status_code == 200
    await db_session.refresh(state)
    assert state.input_revision == 1
    audit = await db_session.scalar(
        select(models.SchedulerStateVersionEvent)
        .where(
            models.SchedulerStateVersionEvent.organization_id == organization.id,
            models.SchedulerStateVersionEvent.entity_type == "SCHEDULE_PRIORITIES",
        )
        .order_by(models.SchedulerStateVersionEvent.id.desc())
    )
    assert audit.before_metadata_json == {**SCHOOL_DEFAULT_LEVELS, "subject_together": 0}
    assert audit.after_metadata_json == levels
    status = await async_client.get("/api/v1/scheduler/status", headers=clerk_admin_headers)
    assert status.status_code == 200
    assert status.json()["pending_proposal"]["is_stale"] is True

    unchanged = await async_client.put(
        ENDPOINT, json={"levels": levels}, headers=clerk_admin_headers
    )
    assert unchanged.status_code == 200
    await db_session.refresh(state)
    assert state.input_revision == 1
    event = await db_session.scalar(
        select(models.SchedulerStateVersionEvent)
        .where(
            models.SchedulerStateVersionEvent.organization_id == organization.id,
            models.SchedulerStateVersionEvent.entity_type == "SCHEDULE_PRIORITIES",
        )
        .order_by(models.SchedulerStateVersionEvent.id.desc())
    )
    assert event.change_scope == models.SchedulerStateChangeScope.NO_OP


async def test_schedule_priorities_survive_school_year_soft_reset(
    async_client, db_session, clerk_admin_headers
):
    organization = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    db_session.add(models.OrganizationSettings(organization_id=organization.id))
    await db_session.commit()
    levels = _changed_levels()
    saved = await async_client.put(ENDPOINT, json={"levels": levels}, headers=clerk_admin_headers)
    assert saved.status_code == 200

    reset = await async_client.post(
        "/api/v1/school/settings/soft-reset",
        json={"confirm_phrase": "Confirmo"},
        headers=clerk_admin_headers,
    )
    assert reset.status_code == 200
    after_reset = await async_client.get(ENDPOINT, headers=clerk_admin_headers)
    assert after_reset.status_code == 200
    assert after_reset.json()["levels"] == levels


async def test_new_school_starts_at_importante_and_an_old_school_at_ignorar(
    db_session,
    override_auth_actor,  # noqa: F811
):
    org, user, membership = await _create_org_and_admin(
        db_session,
        "New Priorities",
        "p4s16_new_priorities",
        models.OrganizationFoundationStatus.NOT_STARTED,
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
        new_read = await client.get(ENDPOINT)

    assert (saved.status_code, completed.status_code) == (200, 200), completed.text
    assert new_read.status_code == 200, new_read.text
    assert new_read.json()["levels"] == dict(SCHOOL_DEFAULT_LEVELS)
    assert new_read.json()["levels"]["subject_together"] == 2

    old_org, old_user, old_membership = await _create_org_and_admin(
        db_session,
        "Old Priorities",
        "p4s16_old_priorities",
        models.OrganizationFoundationStatus.NOT_STARTED,
    )
    old_org.foundation_status = models.OrganizationFoundationStatus.COMPLETED
    old_org.foundation_completed_at = datetime.now(UTC)
    db_session.add(models.OrganizationSettings(organization_id=old_org.id))
    await db_session.commit()
    override_auth_actor(
        deps.Actor(
            account_id=old_user.id,
            clerk_user_id=old_user.clerk_user_id,
            organization_id=old_org.id,
            membership_id=old_membership.id,
            can_admin=True,
            can_teach=False,
            teacher_id=None,
        )
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        old_read = await client.get(ENDPOINT)

    assert old_read.status_code == 200, old_read.text
    assert old_read.json()["levels"] == {**SCHOOL_DEFAULT_LEVELS, "subject_together": 0}
    assert old_read.json()["levels"]["subject_together"] == 0
