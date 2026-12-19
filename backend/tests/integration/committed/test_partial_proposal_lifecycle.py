"""Phase 2 S6: partial proposal persistence, worker lifecycle, approval, staleness and RLS."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app import models, schemas
from app.db.tenant import set_async_tenant_context
from app.scheduler.infrastructure.curriculum import (
    _assignment_has_history,
    sync_curricular_projection,
)
from app.scheduler.infrastructure.jobs import enqueue_generation
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebt,
    SchedulerJobV1,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerProposalV1,
    SchedulerRecoveryReservationV1,
    SchedulerVersionUnplacedV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.proposals import ProposalConflict, approve_proposal
from app.scheduler.infrastructure.queries import current_proposal, scheduler_status
from app.services.scheduler_state_service import SchedulerStateService
from tests._support.db_fixtures import (
    RuntimeTestingSessionLocal,
    TestingSessionLocal,
    test_engine,
)
from tests._support.scheduler_v1 import (
    V1Seed,
    add_version,
    seed_generatable_school,
    seed_joint_school,
    set_stability_window,
)

pytestmark = pytest.mark.postgresql

# 2026-09-01 is Tuesday; 06:00 UTC is 07:00 Europe/Lisbon, before the 09:00 first slot.
MOMENT = datetime(2026, 9, 1, 6, 0, tzinfo=UTC)


async def _run_worker(monkeypatch, *, now: datetime = MOMENT):
    from app import scheduler_v1_worker as worker

    monkeypatch.setattr(worker, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(worker, "engine_async", test_engine)
    monkeypatch.setattr(worker, "_now", lambda: now)
    monkeypatch.setattr(worker, "RECOVERY_ASSESSMENT_SECONDS", 0.0)
    return await worker.process_next_jobs()


async def _enqueue(db_session, seed: V1Seed, key: str, *, now: datetime = MOMENT):
    return await enqueue_generation(
        db_session,
        seed.organization.id,
        idempotency_key=key,
        requested_by_membership_id=seed.membership.id,
        now_utc=now,
    )


async def _seed_partial_school(
    db_session,
    *,
    clerk_user_id: str = "s6_admin",
    clerk_org_id: str = "s6_org",
    module_minutes: int = 200,
    preferred_end_date: date = date(2026, 9, 10),
    hard_end_date: date = date(2026, 9, 30),
) -> V1Seed:
    # Mon+Tue 09:00-09:50 (50 min each): between Sep 1 (Tue) and Sep 10 (Thu)
    # there are 3 grid slots (Sep 1, Sep 7, Sep 8) = 150 min available.
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=clerk_user_id,
        clerk_org_id=clerk_org_id,
        module_minutes=module_minutes,
        preferred_end_date=preferred_end_date,
    )
    seed.year.hard_end_date = hard_end_date
    await db_session.flush()
    return seed


async def test_partial_generation_persists_unplaced_allows_retry_and_approves_without_debt(
    db_session, monkeypatch
):
    """F2-R10, W08, W09: partial run succeeds, enriches unplaced, enables retry, creates 0 debt."""
    seed = await _seed_partial_school(db_session)
    await db_session.commit()

    queued = await _enqueue(db_session, seed, key="s6-partial-initial")
    await db_session.commit()

    worker_result = await _run_worker(monkeypatch)
    assert worker_result["status"] == "ok"
    assert worker_result["processed"][0]["status"] == "SUCCEEDED"

    job = await db_session.get(SchedulerJobV1, queued.job.id)
    await db_session.refresh(job)
    assert job.status == "SUCCEEDED"
    assert job.result_code == "PARTIAL"

    proposal_row = await db_session.scalar(
        select(SchedulerProposalV1).where(
            SchedulerProposalV1.organization_id == seed.organization.id,
            SchedulerProposalV1.job_id == job.id,
        )
    )
    assert proposal_row is not None
    assert proposal_row.status == "PENDING"

    unplaced_rows = (
        await db_session.scalars(
            select(SchedulerVersionUnplacedV1).where(
                SchedulerVersionUnplacedV1.organization_id == seed.organization.id,
                SchedulerVersionUnplacedV1.version_id == proposal_row.version_id,
            )
        )
    ).all()
    assert len(unplaced_rows) == 1
    assert unplaced_rows[0].assignment_id == seed.assignment.id
    assert unplaced_rows[0].module_id == seed.module.id
    assert unplaced_rows[0].unplaced_minutes == 50
    assert unplaced_rows[0].school_year_id == seed.year.id
    assert unplaced_rows[0].teaching_unit_key
    assert unplaced_rows[0].cause_code

    status = await scheduler_status(db_session, seed.organization.id, now_utc=MOMENT)
    schemas.SchedulerV1StatusRead.model_validate(status)
    assert status["eligibility"]["can_generate"] is True
    assert "RETRY_INCOMPLETE" in status["eligibility"]["reasons"]

    pending = status["pending_proposal"]
    assert pending is not None
    assert pending["result_code"] == "PARTIAL"
    assert pending["unplaced_total_minutes"] == 50
    assert pending["incomplete_class_ids"] == [seed.class_.id]
    assert pending["extra_school_days_by_class"][seed.class_.id] >= 1
    assert len(pending["unplaced_modules"]) == 1

    item = pending["unplaced_modules"][0]
    assert item["assignment_id"] == seed.assignment.id
    assert item["teaching_unit_key"] == unplaced_rows[0].teaching_unit_key
    assert item["class_id"] == seed.class_.id
    assert item["class_name"] == seed.class_.name
    assert item["course_id"] == seed.course.id
    assert item["subject_id"] == seed.subject.id
    assert item["subject_name"] == seed.subject.name
    assert item["teacher_id"] == seed.assignment.teacher_id
    assert item["teacher_name"]
    assert item["module_id"] == seed.module.id
    assert item["module_name"] == seed.module.name
    assert item["unplaced_minutes"] == 50
    assert item["cause_code"] == unplaced_rows[0].cause_code

    proposal_read = await current_proposal(db_session, seed.organization.id)
    assert proposal_read is not None
    schemas.SchedulerV1ProposalRead.model_validate(proposal_read)
    assert proposal_read["result_code"] == "PARTIAL"
    assert proposal_read["unplaced_total_minutes"] == 50
    assert proposal_read["unplaced_modules"] == pending["unplaced_modules"]

    approval = await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal_row.id,
        decided_by_membership_id=seed.membership.id,
        now_utc=MOMENT,
    )
    active_version = await db_session.get(SchedulerVersionV1, approval.active_version_id)
    assert active_version.status == "ACTIVE"

    # F2-D07 / F2-R10: approving a partial proposal never creates CurricularDebt.
    debts = (
        await db_session.scalars(
            select(CurricularDebt).where(CurricularDebt.organization_id == seed.organization.id)
        )
    ).all()
    assert debts == []

    # Unplaced rows remain persisted on the active version.
    kept_unplaced = (
        await db_session.scalars(
            select(SchedulerVersionUnplacedV1).where(
                SchedulerVersionUnplacedV1.organization_id == seed.organization.id,
                SchedulerVersionUnplacedV1.version_id == approval.active_version_id,
            )
        )
    ).all()
    assert len(kept_unplaced) == 1
    assert kept_unplaced[0].unplaced_minutes == 50

    # W08: RETRY_INCOMPLETE allows enqueueing a new attempt without changing config/revisions.
    retry = await _enqueue(db_session, seed, key="s6-retry-after-partial")
    await db_session.commit()
    assert retry.created is True


async def test_recovery_with_open_debt_produces_partial_without_crashing(db_session, monkeypatch):
    """F2-R08: recovery with open debt and tight deadline yields PARTIAL without crashing."""
    # Exactly 150 min available in Sep 1..Sep 10 (Sep 1, Sep 7, Sep 8) and 150 min required.
    seed = await _seed_partial_school(
        db_session,
        clerk_user_id="s6_rec_admin",
        clerk_org_id="s6_rec_org",
        module_minutes=150,
        preferred_end_date=date(2026, 9, 10),
        hard_end_date=date(2026, 9, 10),
    )
    await set_stability_window(db_session, seed, 0)
    await db_session.commit()

    # Publish an initial complete schedule covering all 3 slots.
    await _enqueue(db_session, seed, key="s6-rec-initial")
    await db_session.commit()
    await _run_worker(monkeypatch, now=MOMENT)
    initial_proposal = await current_proposal(db_session, seed.organization.id)
    assert initial_proposal is not None
    assert initial_proposal["result_code"] == "COMPLETE"
    approval = await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=initial_proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=MOMENT,
    )

    # First lesson (Sep 1) is missed -> 50 min open debt, only 100 min left before Sep 10.
    first_lesson = await db_session.scalar(
        select(SchedulerLessonV1)
        .where(
            SchedulerLessonV1.organization_id == seed.organization.id,
            SchedulerLessonV1.version_id == approval.active_version_id,
        )
        .order_by(SchedulerLessonV1.starts_at)
    )
    assert first_lesson is not None
    after_first = first_lesson.ends_at + timedelta(minutes=15)
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=first_lesson.id,
            status="OCCURRENCE",
            decision="GAP",
            decided_at=after_first,
            decided_by_membership_id=seed.membership.id,
            revision=1,
            logged_by_membership_id=seed.membership.id,
            logged_at=after_first,
            created_at=after_first,
            updated_at=after_first,
        )
    )
    db_session.add(
        CurricularDebt(
            organization_id=seed.organization.id,
            assignment_id=seed.assignment.id,
            origin="s6-occurrence-gap",
            origin_revision=1,
            origin_date=first_lesson.school_date,
            created_minutes=50,
            author_membership_id=seed.membership.id,
            reason="Falta do professor",
            recorded_at=after_first,
        )
    )
    state = await SchedulerStateService(db_session).get_state(seed.organization.id, seed.year.id)
    state.input_revision += 1
    state.planning_revision += 1
    await db_session.commit()

    queued = await _enqueue(db_session, seed, key="s6-rec-partial", now=after_first)
    await db_session.commit()

    worker_result = await _run_worker(monkeypatch, now=after_first)
    assert worker_result["status"] == "ok"
    assert worker_result["processed"][0]["status"] == "SUCCEEDED"

    job = await db_session.get(SchedulerJobV1, queued.job.id)
    await db_session.refresh(job)
    assert job.strategy == "ADAPTIVE_RECOVERY"
    assert job.status == "SUCCEEDED"
    assert job.result_code == "PARTIAL"

    recovery_proposal = await current_proposal(db_session, seed.organization.id)
    assert recovery_proposal is not None
    assert recovery_proposal["result_code"] == "PARTIAL"
    assert recovery_proposal["unplaced_total_minutes"] == 50
    assert len(recovery_proposal["unplaced_modules"]) == 1

    # Reservations for placed lessons persisted cleanly without crashing in plan_recovery_allocations.
    proposal_row = await db_session.get(SchedulerProposalV1, recovery_proposal["proposal_id"])
    reservations = (
        await db_session.scalars(
            select(SchedulerRecoveryReservationV1).where(
                SchedulerRecoveryReservationV1.organization_id == seed.organization.id,
                SchedulerRecoveryReservationV1.version_id == proposal_row.version_id,
            )
        )
    ).all()
    assert sum(row.minutes for row in reservations) <= 50

    rec_approval = await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=recovery_proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=after_first,
    )
    assert rec_approval.active_version_id == proposal_row.version_id


async def test_partial_proposal_becomes_stale_on_data_change_or_tampered_unplaced(
    db_session, monkeypatch
):
    """F2-R14, W09: data change, invalid unit key, or disagreeing joint siblings mark STALE."""
    # Subcase A: data mutation after partial generation.
    seed = await _seed_partial_school(
        db_session, clerk_user_id="s6_stale_a", clerk_org_id="s6_stale_org_a"
    )
    await db_session.commit()
    await _enqueue(db_session, seed, key="s6-stale-a")
    await db_session.commit()
    await _run_worker(monkeypatch)
    proposal_a = await current_proposal(db_session, seed.organization.id)
    assert proposal_a is not None
    assert proposal_a["result_code"] == "PARTIAL"

    state = await SchedulerStateService(db_session).get_state(seed.organization.id, seed.year.id)
    state.input_revision += 1
    state.planning_revision += 1
    await db_session.commit()

    with pytest.raises(ProposalConflict) as conflict_a:
        await approve_proposal(
            db_session,
            organization_id=seed.organization.id,
            proposal_id=proposal_a["proposal_id"],
            decided_by_membership_id=seed.membership.id,
            now_utc=MOMENT,
        )
    assert conflict_a.value.code == "proposal_stale"
    row_a = await db_session.get(SchedulerProposalV1, proposal_a["proposal_id"])
    await db_session.refresh(row_a)
    assert row_a.status == "STALE"

    # Subcase B: invalid teaching_unit_key on SchedulerVersionUnplacedV1.
    await _enqueue(db_session, seed, key="s6-stale-b")
    await db_session.commit()
    await _run_worker(monkeypatch)
    proposal_b = await current_proposal(db_session, seed.organization.id)
    assert proposal_b is not None
    row_b = await db_session.get(SchedulerProposalV1, proposal_b["proposal_id"])
    unplaced_b = await db_session.scalar(
        select(SchedulerVersionUnplacedV1).where(
            SchedulerVersionUnplacedV1.organization_id == seed.organization.id,
            SchedulerVersionUnplacedV1.version_id == row_b.version_id,
        )
    )
    assert unplaced_b is not None
    unplaced_b.teaching_unit_key = "A:999999"
    await db_session.commit()

    with pytest.raises(ProposalConflict) as conflict_b:
        await approve_proposal(
            db_session,
            organization_id=seed.organization.id,
            proposal_id=proposal_b["proposal_id"],
            decided_by_membership_id=seed.membership.id,
            now_utc=MOMENT,
        )
    assert conflict_b.value.code == "proposal_stale"
    await db_session.refresh(row_b)
    assert row_b.status == "STALE"

    # Subcase C: disagreeing sibling unplaced_minutes in a joint unit.
    joint = await seed_joint_school(
        db_session,
        module_minutes=200,
        preferred_end_date=date(2026, 9, 10),
    )
    joint.base.year.hard_end_date = date(2026, 9, 30)
    await db_session.commit()

    await _enqueue(db_session, joint.base, key="s6-stale-joint")
    await db_session.commit()
    await _run_worker(monkeypatch)
    proposal_c = await current_proposal(db_session, joint.base.organization.id)
    assert proposal_c is not None
    row_c = await db_session.get(SchedulerProposalV1, proposal_c["proposal_id"])
    joint_unplaced = (
        await db_session.scalars(
            select(SchedulerVersionUnplacedV1)
            .where(
                SchedulerVersionUnplacedV1.organization_id == joint.base.organization.id,
                SchedulerVersionUnplacedV1.version_id == row_c.version_id,
            )
            .order_by(SchedulerVersionUnplacedV1.id)
        )
    ).all()
    assert len(joint_unplaced) == 2
    joint_unplaced[1].unplaced_minutes = joint_unplaced[0].unplaced_minutes - 10
    await db_session.commit()

    with pytest.raises(ProposalConflict) as conflict_c:
        await approve_proposal(
            db_session,
            organization_id=joint.base.organization.id,
            proposal_id=proposal_c["proposal_id"],
            decided_by_membership_id=joint.base.membership.id,
            now_utc=MOMENT,
        )
    assert conflict_c.value.code == "proposal_stale"
    await db_session.refresh(row_c)
    assert row_c.status == "STALE"


async def test_assignment_has_history_protects_unplaced_only_assignment(db_session):
    """W09: _assignment_has_history returns True when only SchedulerVersionUnplacedV1 points to it."""
    seed = await _seed_partial_school(
        db_session, clerk_user_id="s6_hist_admin", clerk_org_id="s6_hist_org"
    )
    assert await _assignment_has_history(db_session, seed.organization.id, seed.assignment.id) is (
        False
    )

    version = await add_version(db_session, seed, status="CANDIDATE")
    db_session.add(
        SchedulerVersionUnplacedV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            version_id=version.id,
            assignment_id=seed.assignment.id,
            teaching_unit_key=f"A:{seed.assignment.id}",
            module_id=seed.module.id,
            unplaced_minutes=50,
            cause_code="INSUFFICIENT_CLASS_TIME",
            created_at=MOMENT,
        )
    )
    await db_session.flush()

    assert await _assignment_has_history(db_session, seed.organization.id, seed.assignment.id) is (
        True
    )

    # Removing the live link and syncing projection must not crash with FK IntegrityError.
    await db_session.execute(
        delete(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    still_there = await db_session.get(CurricularAssignment, seed.assignment.id)
    assert still_there is not None


async def test_joint_unplaced_expands_member_assignments_and_approves_cleanly(
    db_session, monkeypatch
):
    """W09: joint unit unplaced writes 1 row per member assignment and approves cleanly."""
    joint = await seed_joint_school(
        db_session,
        module_minutes=200,
        preferred_end_date=date(2026, 9, 10),
    )
    joint.base.year.hard_end_date = date(2026, 9, 30)
    await db_session.commit()

    await _enqueue(db_session, joint.base, key="s6-joint-partial")
    await db_session.commit()
    worker_result = await _run_worker(monkeypatch)
    assert worker_result["processed"][0]["status"] == "SUCCEEDED"

    proposal = await current_proposal(db_session, joint.base.organization.id)
    assert proposal is not None
    schemas.SchedulerV1ProposalRead.model_validate(proposal)
    assert proposal["result_code"] == "PARTIAL"
    assert proposal["unplaced_total_minutes"] == 50
    assert proposal["incomplete_class_ids"] == sorted([joint.base.class_.id, joint.second_class.id])
    assert len(proposal["unplaced_modules"]) == 2

    proposal_row = await db_session.get(SchedulerProposalV1, proposal["proposal_id"])
    rows = (
        await db_session.scalars(
            select(SchedulerVersionUnplacedV1)
            .where(
                SchedulerVersionUnplacedV1.organization_id == joint.base.organization.id,
                SchedulerVersionUnplacedV1.version_id == proposal_row.version_id,
            )
            .order_by(SchedulerVersionUnplacedV1.assignment_id)
        )
    ).all()
    assert [row.assignment_id for row in rows] == sorted(joint.assignment_ids)
    assert rows[0].teaching_unit_key == rows[1].teaching_unit_key
    assert rows[0].teaching_unit_key.startswith("J:")
    assert rows[0].module_id == joint.base.module.id
    assert rows[1].module_id == joint.base.module.id
    assert rows[0].unplaced_minutes == 50
    assert rows[1].unplaced_minutes == 50

    approval = await approve_proposal(
        db_session,
        organization_id=joint.base.organization.id,
        proposal_id=proposal["proposal_id"],
        decided_by_membership_id=joint.base.membership.id,
        now_utc=MOMENT,
    )
    active = await db_session.get(SchedulerVersionV1, approval.active_version_id)
    assert active.status == "ACTIVE"
    debts = (
        await db_session.scalars(
            select(CurricularDebt).where(
                CurricularDebt.organization_id == joint.base.organization.id
            )
        )
    ).all()
    assert debts == []


async def test_partial_proposal_unplaced_respects_tenant_isolation_and_rls(db_session, monkeypatch):
    """F2-R20: School B sees 0 unplaced rows or enriched names from School A."""
    school_a = await _seed_partial_school(
        db_session, clerk_user_id="s6_iso_a", clerk_org_id="s6_iso_org_a"
    )
    school_b = await _seed_partial_school(
        db_session, clerk_user_id="s6_iso_b", clerk_org_id="s6_iso_org_b"
    )
    await db_session.commit()

    await _enqueue(db_session, school_a, key="s6-iso-a")
    await db_session.commit()
    await _run_worker(monkeypatch)

    proposal_a = await current_proposal(db_session, school_a.organization.id)
    assert proposal_a is not None
    assert len(proposal_a["unplaced_modules"]) == 1

    status_b = await scheduler_status(db_session, school_b.organization.id, now_utc=MOMENT)
    assert status_b["pending_proposal"] is None
    assert await current_proposal(db_session, school_b.organization.id) is None

    # Under School B's tenant context as cronos_app, forced RLS hides School A's rows.
    async with RuntimeTestingSessionLocal() as runtime_db:
        await set_async_tenant_context(runtime_db, school_b.organization.id)
        visible_for_b = (await runtime_db.scalars(select(SchedulerVersionUnplacedV1))).all()
        assert visible_for_b == []

    async with RuntimeTestingSessionLocal() as runtime_db:
        await set_async_tenant_context(runtime_db, school_a.organization.id)
        visible_for_a = (await runtime_db.scalars(select(SchedulerVersionUnplacedV1))).all()
        assert len(visible_for_a) == 1
        assert visible_for_a[0].organization_id == school_a.organization.id

    # Cross-tenant fallback enrichment never resolves names belonging to School A.
    version_b = await add_version(db_session, school_b, status="CANDIDATE")
    job_b = SchedulerJobV1(
        organization_id=school_b.organization.id,
        school_year_id=school_b.year.id,
        strategy="COMPLETE_GENERATION",
        status="SUCCEEDED",
        origin="s6-iso-fallback",
        revision=1,
        attempt_token=1,
        input_revision_used=0,
        planning_revision_used=0,
        result_code="PARTIAL",
        queued_at=MOMENT,
        finished_at=MOMENT,
    )
    db_session.add(job_b)
    await db_session.flush()
    db_session.add(
        SchedulerProposalV1(
            organization_id=school_b.organization.id,
            school_year_id=school_b.year.id,
            job_id=job_b.id,
            version_id=version_b.id,
            status="PENDING",
            snapshot_digest="b" * 64,
            policy_version="baseline-v1",
            input_revision_used=0,
            planning_revision_used=0,
            metrics_json={
                "result_code": "PARTIAL",
                "unplaced_total_minutes": 50,
                "incomplete_class_ids": [school_a.class_.id],
                "unplaced": [
                    {"assignment_id": school_a.assignment.id},
                    {
                        "assignment_id": school_a.assignment.id,
                        "class_ids": [school_a.class_.id],
                        "subject_id": school_a.subject.id,
                        "teacher_id": school_a.assignment.teacher_id,
                        "module_id": school_a.module.id,
                        "minutes": 50,
                        "cause_code": "INSUFFICIENT_CLASS_TIME",
                    },
                ],
            },
            diff_json={},
            created_at=MOMENT,
        )
    )
    await db_session.commit()

    proposal_b = await current_proposal(db_session, school_b.organization.id)
    assert proposal_b is not None
    assert len(proposal_b["unplaced_modules"]) == 1
    leaked = proposal_b["unplaced_modules"][0]
    assert leaked["class_name"] is None
    assert leaked["course_id"] is None
    assert leaked["subject_name"] is None
    assert leaked["teacher_name"] is None
    assert leaked["module_name"] is None
