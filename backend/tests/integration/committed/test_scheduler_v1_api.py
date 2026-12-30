"""W09 API contracts: idempotent generation, dispatch durability and reads."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from app import models
from app.api import deps
from app.main import app
from app.scheduler.infrastructure.models import SchedulerJobV1, SchedulerProposalV1
from tests._support.scheduler_v1 import add_version, seed_generatable_school

pytestmark = pytest.mark.postgresql

ADMIN = "v1_api_admin"
ORG = "v1_api_org"
HEADERS = {"Authorization": f"Bearer {ADMIN}"}


@pytest.fixture
def dispatched_tasks():
    calls = []

    class RecordingDispatcher:
        def dispatch(self, *, organization_id, job_id, task_id):
            calls.append((organization_id, job_id, task_id))

    app.dependency_overrides[deps.get_scheduler_task_dispatcher] = RecordingDispatcher
    try:
        yield calls
    finally:
        app.dependency_overrides.pop(deps.get_scheduler_task_dispatcher, None)


async def _configured_school(db_session):
    seed = await seed_generatable_school(db_session, clerk_user_id=ADMIN, clerk_org_id=ORG)
    await db_session.commit()
    return seed


async def test_generate_returns_202_and_dispatches_once(async_client, db_session, dispatched_tasks):
    seed = await _configured_school(db_session)

    response = await async_client.post(
        "/api/v1/scheduler/generate",
        json={"idempotency_key": "click-1", "expected_input_revision": 0},
        headers=HEADERS,
    )

    assert response.status_code == 202
    payload = response.json()["job"]
    assert payload["status"] == "QUEUED"
    assert payload["strategy"] == "COMPLETE_GENERATION"
    assert payload["queue_position"] == 1
    assert dispatched_tasks == [
        (seed.organization.id, payload["id"], f"scheduler-v1-job-{payload['id']}")
    ]


async def test_generate_is_idempotent_for_the_same_click(
    async_client, db_session, dispatched_tasks
):
    await _configured_school(db_session)
    body = {"idempotency_key": "same-click", "expected_input_revision": 0}

    first = await async_client.post("/api/v1/scheduler/generate", json=body, headers=HEADERS)
    retry = await async_client.post("/api/v1/scheduler/generate", json=body, headers=HEADERS)

    assert first.status_code == retry.status_code == 202
    job_id = first.json()["job"]["id"]
    assert retry.json()["job"]["id"] == job_id
    # A duplicate delivery may wake the executor again; only one job exists.
    assert {call[1] for call in dispatched_tasks} == {job_id}
    jobs = (await db_session.scalars(select(SchedulerJobV1))).all()
    assert len(jobs) == 1


@pytest.mark.parametrize("published", [False, True])
async def test_generate_blocks_impossible_teacher_presence_before_queueing(
    async_client, db_session, dispatched_tasks, published
):
    seed = await _configured_school(db_session)
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher_name = teacher.name
    teacher.lunch_required = False
    teacher.minimum_presence_hours = 12
    teacher.maximum_presence_gap_hours = 1
    if published:
        version = await add_version(db_session, seed)
        seed.state.active_schedule_version_id = str(version.id)
        seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.commit()

    response = await async_client.post(
        "/api/v1/scheduler/generate",
        json={"idempotency_key": "presence-block", "expected_input_revision": 0},
        headers=HEADERS,
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "TEACHER_PRESENCE_IMPOSSIBLE"
    assert response.json()["detail"]["context"]["teacher_issues"] == [
        {
            "teacher_id": teacher.id,
            "teacher_name": teacher_name,
            "minimum_presence_hours": 12,
        }
    ]
    assert dispatched_tasks == []
    assert (await db_session.scalars(select(SchedulerJobV1))).all() == []


async def test_generate_commits_the_job_before_dispatching(async_client, db_session):
    await _configured_school(db_session)
    sync_url = make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg2")
    independent_engine = create_engine(sync_url.render_as_string(hide_password=False))
    observed = {}

    class IndependentSessionDispatcher:
        def dispatch(self, *, organization_id, job_id, task_id):
            with independent_engine.begin() as connection:
                connection.execute(
                    text(
                        "SELECT set_config('app.current_organization_id', :organization_id, true)"
                    ),
                    {"organization_id": str(organization_id)},
                )
                observed["job_id"] = connection.scalar(
                    text("SELECT id FROM scheduler_job_v1 WHERE id = :job_id"),
                    {"job_id": job_id},
                )
                observed["status"] = connection.scalar(
                    text("SELECT status FROM scheduler_job_v1 WHERE id = :job_id"),
                    {"job_id": job_id},
                )
                observed["task_id"] = task_id

    app.dependency_overrides[deps.get_scheduler_task_dispatcher] = IndependentSessionDispatcher
    try:
        response = await async_client.post(
            "/api/v1/scheduler/generate",
            json={"idempotency_key": "commit-first", "expected_input_revision": 0},
            headers=HEADERS,
        )
    finally:
        app.dependency_overrides.pop(deps.get_scheduler_task_dispatcher, None)
        independent_engine.dispose()

    assert response.status_code == 202
    job_id = response.json()["job"]["id"]
    assert observed == {
        "job_id": job_id,
        "status": "QUEUED",
        "task_id": f"scheduler-v1-job-{job_id}",
    }


async def test_a_dispatch_failure_keeps_the_request_recoverable(async_client, db_session):
    await _configured_school(db_session)

    class FailingDispatcher:
        def dispatch(self, **_kwargs):
            raise RuntimeError("broker unavailable")

    app.dependency_overrides[deps.get_scheduler_task_dispatcher] = FailingDispatcher
    try:
        response = await async_client.post(
            "/api/v1/scheduler/generate",
            json={"idempotency_key": "dispatch-fails", "expected_input_revision": 0},
            headers=HEADERS,
        )
    finally:
        app.dependency_overrides.pop(deps.get_scheduler_task_dispatcher, None)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "generation_dispatch_failed"
    job = await db_session.scalar(select(SchedulerJobV1).order_by(SchedulerJobV1.id.desc()))
    assert job is not None
    assert job.status == "QUEUED"


async def test_generate_conflicts_with_a_stale_revision(async_client, db_session):
    await _configured_school(db_session)
    response = await async_client.post(
        "/api/v1/scheduler/generate",
        json={"idempotency_key": "stale-revision", "expected_input_revision": 99},
        headers=HEADERS,
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "scheduler_state_changed"


async def test_generate_rejects_incompatible_room_without_dispatching(
    async_client, db_session, dispatched_tasks
):
    seed = await _configured_school(db_session)
    seed.room.capacity = 10
    await db_session.commit()

    response = await async_client.post(
        "/api/v1/scheduler/generate",
        json={"idempotency_key": "room-block", "expected_input_revision": 0},
        headers=HEADERS,
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "NO_ELIGIBLE_ROOM"
    assert detail["retryable"] is False
    assert detail["support_required"] is False
    assert detail["context"]["room_issues"] == [
        {
            "class_id": seed.class_.id,
            "class_name": "A",
            "subject_id": seed.subject.id,
            "subject_name": "Subject",
            "required_room_type_name": "Normal",
            "required_capacity": 20,
            "max_available_capacity": 10,
            "reason": "INSUFFICIENT_CAPACITY",
        }
    ]
    assert dispatched_tasks == []
    jobs = (await db_session.scalars(select(SchedulerJobV1))).all()
    assert jobs == []


async def test_generate_without_a_reason_conflicts(async_client, db_session, monkeypatch):
    seed = await _configured_school(db_session)
    state = await db_session.scalar(
        select(models.SchedulerSchoolYearState).where(
            models.SchedulerSchoolYearState.organization_id == seed.organization.id
        )
    )
    state.last_completed_planning_revision = state.planning_revision
    state.last_successful_generation_at = datetime.now(UTC)
    await db_session.commit()

    response = await async_client.post(
        "/api/v1/scheduler/generate",
        json={"idempotency_key": "no-reason", "expected_input_revision": 0},
        headers=HEADERS,
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "no_generation_reason"


async def test_cancel_is_idempotent_and_get_does_not_write(
    async_client, db_session, dispatched_tasks
):
    await _configured_school(db_session)
    created = await async_client.post(
        "/api/v1/scheduler/generate",
        json={"idempotency_key": "cancel-me", "expected_input_revision": 0},
        headers=HEADERS,
    )
    job_id = created.json()["job"]["id"]

    first = await async_client.post(f"/api/v1/scheduler/jobs/{job_id}/cancel", headers=HEADERS)
    second = await async_client.post(f"/api/v1/scheduler/jobs/{job_id}/cancel", headers=HEADERS)
    assert first.status_code == second.status_code == 200
    assert first.json()["job"]["status"] == "CANCELLED"
    assert second.json()["job"]["status"] == "CANCELLED"

    state_before = await db_session.scalar(select(models.SchedulerSchoolYearState.input_revision))
    read = await async_client.get("/api/v1/scheduler/status", headers=HEADERS)
    assert read.status_code == 200
    state_after = await db_session.scalar(select(models.SchedulerSchoolYearState.input_revision))
    assert state_before == state_after


async def test_pending_proposal_diff_and_approval_through_the_api(
    async_client, db_session, monkeypatch
):
    from tests._support.db_fixtures import TestingSessionLocal, test_engine

    seed = await _configured_school(db_session)
    from app.scheduler.infrastructure.jobs import enqueue_generation

    await enqueue_generation(
        db_session,
        seed.organization.id,
        idempotency_key="api-proposal",
        requested_by_membership_id=seed.membership.id,
        now_utc=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
    )
    from app import scheduler_v1_worker as worker

    monkeypatch.setattr(worker, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(worker, "engine_async", test_engine)
    monkeypatch.setattr(worker, "_now", lambda: datetime(2026, 9, 1, 8, 0, tzinfo=UTC))
    monkeypatch.setattr(worker, "RECOVERY_ASSESSMENT_SECONDS", 0.0)
    monkeypatch.setattr(
        "app.api.v1.endpoints.scheduler._now",
        lambda: datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
    )
    await worker.process_next_jobs()

    current = await async_client.get("/api/v1/scheduler/drafts/current", headers=HEADERS)
    assert current.status_code == 200
    proposal_id = current.json()["proposal_id"]
    assert current.json()["can_approve"] is True

    diff = await async_client.get(f"/api/v1/scheduler/drafts/{proposal_id}/diff", headers=HEADERS)
    assert diff.status_code == 200
    payload = diff.json()
    assert payload["is_first_generation"] is True
    assert payload["counts"]["added"] >= 1
    assert payload["physical"] and payload["modular"] == []
    assert len(payload["physical"]) > 1
    assert {(row["class_name"], row["subject_name"]) for row in payload["physical"]} == {
        (seed.class_.name, seed.subject.name)
    }
    assert payload["total_changes"] == len(payload["physical"]) + len(payload["groups"])

    limited = await async_client.get(
        f"/api/v1/scheduler/drafts/{proposal_id}/diff",
        params={"limit": 1},
        headers=HEADERS,
    )
    assert limited.status_code == 200
    thin = limited.json()
    assert thin["physical"] == payload["physical"][:1]
    assert len(thin["physical"]) == 1
    assert len(thin["groups"]) <= 1
    assert len(thin["modular"]) <= 1
    assert thin["counts"] == payload["counts"]
    assert thin["total_changes"] == payload["total_changes"]
    assert thin["published_changes"] == payload["published_changes"]
    assert thin["deferred_published_debt"] == payload["deferred_published_debt"]
    assert thin["is_first_generation"] == payload["is_first_generation"]

    for invalid_limit in (0, 1001):
        invalid = await async_client.get(
            f"/api/v1/scheduler/drafts/{proposal_id}/diff",
            params={"limit": invalid_limit},
            headers=HEADERS,
        )
        assert invalid.status_code == 422

    proposal = await db_session.get(SchedulerProposalV1, proposal_id)
    assert proposal.status == "PENDING"
    foreign = await seed_generatable_school(
        db_session, clerk_user_id="foreign_proposal_admin", clerk_org_id="foreign_proposal_org"
    )
    await db_session.commit()
    denied_foreign = await async_client.get(
        f"/api/v1/scheduler/drafts/{proposal_id}/diff",
        headers={"Authorization": "Bearer foreign_proposal_admin"},
    )
    assert foreign.organization.id != seed.organization.id
    assert denied_foreign.status_code == 404
    assert denied_foreign.json()["detail"]["code"] == "scheduler_draft_not_found"
    denied_foreign_limited = await async_client.get(
        f"/api/v1/scheduler/drafts/{proposal_id}/diff",
        params={"limit": 1},
        headers={"Authorization": "Bearer foreign_proposal_admin"},
    )
    assert denied_foreign_limited.status_code == 404
    assert denied_foreign_limited.json()["detail"]["code"] == "scheduler_draft_not_found"

    stale_client = await async_client.post(
        f"/api/v1/scheduler/drafts/{proposal_id}/approve",
        json={"expected_input_revision": 999},
        headers=HEADERS,
    )
    assert stale_client.status_code == 409
    assert stale_client.json()["detail"]["code"] == "scheduler_state_changed"
    still_current = await async_client.get("/api/v1/scheduler/drafts/current", headers=HEADERS)
    assert still_current.status_code == 200
    assert still_current.json()["status"] == "PENDING"

    approved = await async_client.post(
        f"/api/v1/scheduler/drafts/{proposal_id}/approve",
        json={"expected_input_revision": 0},
        headers=HEADERS,
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"

    status = await async_client.get("/api/v1/scheduler/status", headers=HEADERS)
    assert status.status_code == 200
    assert status.json()["publication_state"] == "PUBLISHED"
    assert status.json()["active_proposal_id"] == proposal_id
    assert status.json()["default_strategy"] == "ADAPTIVE_RECOVERY"


async def test_scheduler_reads_do_not_select_the_complete_diff_json(db_session):
    from app.scheduler.infrastructure.jobs import enqueue_generation
    from app.scheduler.infrastructure.queries import (
        current_proposal,
        get_job,
        proposal_diff,
        scheduler_status,
    )
    from tests.integration.committed.test_query_budgets import _statement_counter

    seed = await _configured_school(db_session)
    moment = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
    queued = await enqueue_generation(
        db_session,
        seed.organization.id,
        idempotency_key="read-columns",
        requested_by_membership_id=seed.membership.id,
        now_utc=moment,
    )
    job = queued.job
    proposal = SchedulerProposalV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        job_id=job.id,
        status="PENDING",
        snapshot_digest=job.snapshot_digest,
        policy_version="baseline-v1",
        input_revision_used=job.input_revision_used or 0,
        planning_revision_used=job.planning_revision_used or 0,
        metrics_json={"result_code": "COMPLETE"},
        diff_json={
            "is_first_generation": True,
            "counts": {"added": 0},
            "published_changes": [
                {
                    "lesson_id": 1,
                    "class_id": seed.class_.id,
                    "subject_id": seed.subject.id,
                    "change_type": "MOVED",
                    "reason_code": "DAY_SWAP",
                    "reason_label": "Troca de dia",
                }
            ],
            "deferred_published_debt": [
                {
                    "class_id": seed.class_.id,
                    "subject_id": seed.subject.id,
                    "minutes": 30,
                    "message": "Adiada.",
                }
            ],
        },
        created_at=moment,
    )
    db_session.add(proposal)
    await db_session.commit()

    with _statement_counter(db_session) as statements:
        job_read = await get_job(db_session, seed.organization.id, job.id)
        status = await scheduler_status(db_session, seed.organization.id, now_utc=moment)
        current = await current_proposal(db_session, seed.organization.id)

    assert job_read["proposal_id"] == proposal.id
    assert job_read["summary"] == {"result_code": "COMPLETE"}
    assert status["pending_proposal"]["proposal_id"] == proposal.id
    assert current["proposal_id"] == proposal.id
    assert len(current["published_changes"]) == 1
    assert current["deferred_published_debt"][0]["message"] == "Adiada."
    assert statements
    complete_column = [
        statement for statement in statements if re.search(r"diff_json(?!\s*(?:\[|->))", statement)
    ]
    assert complete_column == []

    thin = await proposal_diff(db_session, seed.organization.id, proposal.id, limit=1)
    assert thin["physical"] == []
    assert thin["groups"] == []
    assert thin["modular"] == []
    assert thin["total_changes"] == 0
    assert len(thin["published_changes"]) == 1
    assert thin["deferred_published_debt"][0]["message"] == "Adiada."

    for empty_diff in ({}, None, {"published_changes": None, "deferred_published_debt": None}):
        proposal.diff_json = empty_diff
        await db_session.commit()
        empty_current = await current_proposal(db_session, seed.organization.id)
        assert empty_current["published_changes"] == []
        assert empty_current["deferred_published_debt"] == []


async def test_job_and_proposal_reads_return_not_found_for_the_wrong_id(async_client, db_session):
    await _configured_school(db_session)
    missing_job = await async_client.get("/api/v1/scheduler/jobs/999999", headers=HEADERS)
    missing_diff = await async_client.get("/api/v1/scheduler/drafts/999999/diff", headers=HEADERS)
    assert missing_job.status_code == 404
    assert missing_diff.status_code == 404
