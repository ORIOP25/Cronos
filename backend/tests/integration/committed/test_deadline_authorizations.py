"""Integration tests for Phase 2 S7: per-class deadline authorizations (W06, W10)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.application.generation import generate_complete
from app.scheduler.application.recovery import repair_schedule
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.domain.results import OUTCOME_COMPLETE, OUTCOME_PARTIAL
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerJobV1,
    SchedulerLessonSliceV1,
    SchedulerProposalV1,
)
from app.scheduler.infrastructure.progress import record_execution
from app.scheduler.infrastructure.search import search_adaptive_schedule, search_complete_schedule
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from app.services.school_year_reset_service import SchoolYearResetService
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_joint_school,
    seed_v1_assignment,
)

pytestmark = pytest.mark.postgresql

BASE_URL = "/api/v1/scheduler/deadline-authorizations"


def _auth_headers(clerk_user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {clerk_user_id}"}


async def _seed_school_with_monday_grid(
    db_session,
    *,
    clerk_user_id: str,
    clerk_org_id: str,
    start_date: date = date(2026, 9, 7),
    preferred_end_date: date = date(2026, 9, 14),
    hard_end_date: date = date(2026, 9, 28),
    module_minutes: int = 180,
):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=clerk_user_id,
        clerk_org_id=clerk_org_id,
        module_minutes=module_minutes,
    )
    seed.year.start_date = start_date
    seed.year.preferred_end_date = preferred_end_date
    seed.year.hard_end_date = hard_end_date
    db_session.add_all(
        [
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            ),
            models.OrganizationSettings(
                organization_id=seed.organization.id,
                repair_stability_window_days=0,
            ),
        ]
    )
    await db_session.flush()
    return seed


async def _add_independent_class(
    db_session,
    seed,
    *,
    name: str,
    module_minutes: int,
):
    class_b = models.Class(
        name=name,
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    room_b = models.Room(
        name=f"Sala {name}",
        capacity=25,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    teacher_b = await create_teacher_profile(
        db_session,
        name=f"Docente {name}",
        organization_id=seed.organization.id,
    )
    db_session.add_all([class_b, room_b])
    await db_session.flush()
    assignment_b = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_b.id,
        subject_id=seed.subject.id,
        teacher_id=teacher_b.id,
    )
    link_b = models.ClassSubjectLink(
        organization_id=seed.organization.id,
        class_id=class_b.id,
        subject_id=seed.subject.id,
        grade_level=class_b.grade_level,
        teacher_id=teacher_b.id,
    )
    db_session.add_all([assignment_b, link_b])
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment_b.id,
            module_id=seed.module.id,
            sequence=1,
            required_minutes=module_minutes,
        )
    )
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link_b.id,
            module_id=seed.module.id,
            required_minutes=module_minutes,
        )
    )
    await db_session.flush()
    return class_b, assignment_b


class TestDeadlineAuthorizationCrudAndIsolation:
    async def test_crud_idempotency_validation_and_permissions(
        self,
        async_client,
        db_session,
        clerk_teacher_headers,
    ):
        seed = await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_crud_admin",
            clerk_org_id="s7_crud_org",
        )
        class_b, _ = await _add_independent_class(db_session, seed, name="10B", module_minutes=60)
        archived_class = models.Class(
            name="10Z",
            size=15,
            start_year=2026,
            end_year=2029,
            grade_level=10,
            course_id=seed.course.id,
            organization_id=seed.organization.id,
            is_archived=True,
        )
        db_session.add(archived_class)
        # Rename class A so ordering by class_name is deterministic ("10A" before "10B")
        seed.class_.name = "10A"
        seed.membership.organization_display_name = "Direção Teste"
        await db_session.commit()

        headers = _auth_headers("s7_crud_admin")

        # Initial empty list (admin & active teacher)
        initial = await async_client.get(BASE_URL, headers=headers)
        assert initial.status_code == 200
        assert initial.json() == {"items": []}

        teacher_read = await async_client.get(BASE_URL, headers=clerk_teacher_headers)
        assert teacher_read.status_code == 200

        # Non-admin forbidden on POST / DELETE
        forbidden_post = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed.class_.id]},
            headers=clerk_teacher_headers,
        )
        assert forbidden_post.status_code == 403

        forbidden_delete = await async_client.delete(
            f"{BASE_URL}/{seed.class_.id}",
            headers=clerk_teacher_headers,
        )
        assert forbidden_delete.status_code == 403

        # Unknown or archived class_id returns 404
        unknown_post = await async_client.post(
            BASE_URL,
            json={"class_ids": [999_999]},
            headers=headers,
        )
        assert unknown_post.status_code == 404

        archived_post = await async_client.post(
            BASE_URL,
            json={"class_ids": [archived_class.id]},
            headers=headers,
        )
        assert archived_post.status_code == 404

        # Grant for two classes (unsorted + duplicate IDs verify deduplication and ordering)
        created = await async_client.post(
            BASE_URL,
            json={"class_ids": [class_b.id, seed.class_.id, seed.class_.id]},
            headers=headers,
        )
        assert created.status_code == 200
        items = created.json()["items"]
        assert [item["class_id"] for item in items] == [seed.class_.id, class_b.id]
        assert [item["class_name"] for item in items] == ["10A", "10B"]
        assert all(item["school_year_id"] == seed.year.id for item in items)
        assert all(item["authorized_by_membership_id"] == seed.membership.id for item in items)
        assert all(item["authorized_by_name"] == "Direção Teste" for item in items)

        await db_session.refresh(seed.state)
        version_after_create = seed.state.scheduler_state_version
        planning_after_create = seed.state.planning_revision
        assert version_after_create == 1
        assert planning_after_create == 1

        # Idempotent POST does not duplicate or bump state version
        repeat = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed.class_.id]},
            headers=headers,
        )
        assert repeat.status_code == 200
        assert [item["class_id"] for item in repeat.json()["items"]] == [
            seed.class_.id,
            class_b.id,
        ]
        await db_session.refresh(seed.state)
        assert seed.state.scheduler_state_version == version_after_create
        assert seed.state.planning_revision == planning_after_create

        # Revoke one class -> 204
        deleted = await async_client.delete(
            f"{BASE_URL}/{seed.class_.id}",
            headers=headers,
        )
        assert deleted.status_code == 204

        # Revoking again -> 404
        deleted_again = await async_client.delete(
            f"{BASE_URL}/{seed.class_.id}",
            headers=headers,
        )
        assert deleted_again.status_code == 404

        after_delete = await async_client.get(BASE_URL, headers=headers)
        assert after_delete.status_code == 200
        assert [item["class_id"] for item in after_delete.json()["items"]] == [class_b.id]

    async def test_f2_r20_tenant_isolation(self, async_client, db_session):
        seed_a = await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_iso_admin_a",
            clerk_org_id="s7_iso_org_a",
        )
        await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_iso_admin_b",
            clerk_org_id="s7_iso_org_b",
        )
        await db_session.commit()

        headers_a = _auth_headers("s7_iso_admin_a")
        headers_b = _auth_headers("s7_iso_admin_b")

        grant_a = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed_a.class_.id]},
            headers=headers_a,
        )
        assert grant_a.status_code == 200

        # School B cannot see School A's authorization
        list_b = await async_client.get(BASE_URL, headers=headers_b)
        assert list_b.status_code == 200
        assert list_b.json() == {"items": []}

        # School B cannot grant or revoke School A's class
        grant_b = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed_a.class_.id]},
            headers=headers_b,
        )
        assert grant_b.status_code == 404

        revoke_b = await async_client.delete(
            f"{BASE_URL}/{seed_a.class_.id}",
            headers=headers_b,
        )
        assert revoke_b.status_code == 404

        # School A's authorization remains intact
        list_a = await async_client.get(BASE_URL, headers=headers_a)
        assert list_a.status_code == 200
        assert [item["class_id"] for item in list_a.json()["items"]] == [seed_a.class_.id]


class TestDeadlineAuthorizationFingerprintAndReset:
    async def test_f2_r14_fingerprint_and_pending_proposal_staleness(
        self,
        async_client,
        db_session,
    ):
        seed = await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_fp_admin",
            clerk_org_id="s7_fp_org",
        )
        now = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
        job = SchedulerJobV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            strategy="COMPLETE_GENERATION",
            status="SUCCEEDED",
            origin="s7-test",
            revision=1,
            attempt_token=1,
            requested_by_membership_id=seed.membership.id,
            input_revision_used=seed.state.input_revision,
            planning_revision_used=seed.state.planning_revision,
            snapshot_digest="a" * 64,
            queued_at=now,
            finished_at=now,
            result_code="COMPLETE_SUCCESS",
        )
        db_session.add(job)
        await db_session.flush()
        proposal = SchedulerProposalV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            job_id=job.id,
            status="PENDING",
            snapshot_digest="a" * 64,
            policy_version="baseline-v1",
            input_revision_used=seed.state.input_revision,
            planning_revision_used=seed.state.planning_revision,
            created_at=now,
        )
        db_session.add(proposal)
        await db_session.commit()

        headers = _auth_headers("s7_fp_admin")
        fp_service = SchedulerFingerprintService(db_session)
        before_fp = await fp_service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )
        assert before_fp.snapshot["preferred_end_date"] == "2026-09-14"
        assert before_fp.snapshot["deadline_authorized_class_ids"] == []

        draft_before = await async_client.get("/api/v1/scheduler/drafts/current", headers=headers)
        assert draft_before.status_code == 200
        assert draft_before.json()["is_stale"] is False

        # Grant authorization -> fingerprint changes, state version bumps, proposal becomes stale
        resp = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed.class_.id]},
            headers=headers,
        )
        assert resp.status_code == 200

        await db_session.refresh(seed.state)
        assert seed.state.scheduler_state_version == 1
        assert seed.state.planning_revision == 1

        after_grant_fp = await fp_service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )
        assert after_grant_fp.value != before_fp.value
        assert after_grant_fp.snapshot["deadline_authorized_class_ids"] == [seed.class_.id]

        draft_after = await async_client.get("/api/v1/scheduler/drafts/current", headers=headers)
        assert draft_after.status_code == 200
        assert draft_after.json()["is_stale"] is True
        assert draft_after.json()["can_approve"] is False

        # Revoke authorization -> fingerprint returns to original value & state version bumps again
        del_resp = await async_client.delete(
            f"{BASE_URL}/{seed.class_.id}",
            headers=headers,
        )
        assert del_resp.status_code == 204
        await db_session.refresh(seed.state)
        assert seed.state.scheduler_state_version == 2
        assert seed.state.planning_revision == 2

        after_revoke_fp = await fp_service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )
        assert after_revoke_fp.value != after_grant_fp.value
        assert after_revoke_fp.snapshot["deadline_authorized_class_ids"] == []

    async def test_f2_r24_school_year_reset_clears_deadline_authorizations(
        self,
        async_client,
        db_session,
    ):
        seed = await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_reset_admin",
            clerk_org_id="s7_reset_org",
        )
        await db_session.commit()
        headers = _auth_headers("s7_reset_admin")

        resp = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed.class_.id]},
            headers=headers,
        )
        assert resp.status_code == 200
        assert len(resp.json()["items"]) == 1

        reset_result = await SchoolYearResetService(db_session).reset_year(
            seed.organization.id,
            reset_by_membership_id=seed.membership.id,
        )
        await db_session.commit()
        assert reset_result.deleted_rows.get("v1_deadline_authorizations_deleted") == 1

        after_reset = await async_client.get(BASE_URL, headers=headers)
        assert after_reset.status_code == 200
        assert after_reset.json() == {"items": []}


class TestDeadlineAuthorizationSnapshotAndEngine:
    async def test_f2_r06_authorizing_one_class_extends_only_that_class(
        self,
        async_client,
        db_session,
    ):
        # 2 Mondays <= preferred (Sep 7, Sep 14 = 120 min), 4 Mondays <= hard (Sep 21, Sep 28 = 240 min)
        seed = await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_r06_admin",
            clerk_org_id="s7_r06_org",
            module_minutes=180,
        )
        class_b, assignment_b = await _add_independent_class(
            db_session, seed, name="10B", module_minutes=120
        )
        await db_session.commit()

        now = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
        bundle_before = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=now,
        )
        assert bundle_before.snapshot.authorized_after_preferred_class_ids == frozenset()

        res_before = generate_complete(
            bundle_before.snapshot,
            bundle_before.periods,
            search=search_complete_schedule,
            allow_partial=True,
            time_limit_seconds=10.0,
        )
        assert res_before.outcome == OUTCOME_PARTIAL
        assert res_before.candidate is not None
        assert sum(u.minutes for u in res_before.candidate.unplaced) == 60
        assert all(
            lesson.period.school_date <= seed.year.preferred_end_date
            for lesson in res_before.candidate.lessons
        )

        # Authorize ONLY class A
        grant = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed.class_.id]},
            headers=_auth_headers("s7_r06_admin"),
        )
        assert grant.status_code == 200

        bundle_after = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=now,
        )
        assert bundle_after.snapshot.authorized_after_preferred_class_ids == frozenset(
            {seed.class_.id}
        )

        res_after = generate_complete(
            bundle_after.snapshot,
            bundle_after.periods,
            search=search_complete_schedule,
            allow_partial=True,
            time_limit_seconds=10.0,
        )
        assert res_after.outcome == OUTCOME_COMPLETE
        assert res_after.candidate is not None
        unit_a = bundle_after.unit_keys[f"A:{seed.assignment.id}"]
        unit_b = bundle_after.unit_keys[f"A:{assignment_b.id}"]
        lessons_a = [
            lesson for lesson in res_after.candidate.lessons if lesson.assignment_id == unit_a
        ]
        lessons_b = [
            lesson for lesson in res_after.candidate.lessons if lesson.assignment_id == unit_b
        ]
        assert any(lesson.period.school_date > seed.year.preferred_end_date for lesson in lessons_a)
        assert all(
            lesson.period.school_date <= seed.year.preferred_end_date for lesson in lessons_b
        )

    async def test_f2_r07_joint_lesson_requires_all_classes_authorized(
        self,
        async_client,
        db_session,
    ):
        joint = await seed_joint_school(
            db_session,
            module_minutes=180,
            preferred_end_date=date(2026, 9, 14),
        )
        seed = joint.base
        seed.year.start_date = date(2026, 9, 7)
        seed.year.hard_end_date = date(2026, 9, 28)
        # Keep only Monday 09:00-10:00 (2 slots <= preferred, 4 slots <= hard)
        timeslots = (
            await db_session.scalars(
                select(models.Timeslot).where(
                    models.Timeslot.organization_id == seed.organization.id
                )
            )
        ).all()
        for ts in timeslots:
            if ts.day_of_week == 0:
                ts.start_time = time(9, 0)
                ts.end_time = time(10, 0)
            else:
                await db_session.delete(ts)
        await db_session.commit()

        # Authorize ONLY first class, NOT second_class
        grant = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed.class_.id]},
            headers=_auth_headers("v1_admin"),
        )
        assert grant.status_code == 200

        now = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
        bundle = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=now,
        )
        assert bundle.snapshot.authorized_after_preferred_class_ids == frozenset({seed.class_.id})
        joint_assignment = next(a for a in bundle.snapshot.assignments if len(a.class_ids) > 1)
        assert bundle.snapshot.assignment_end_date(joint_assignment) == seed.year.preferred_end_date

        result = generate_complete(
            bundle.snapshot,
            bundle.periods,
            search=search_complete_schedule,
            allow_partial=True,
            time_limit_seconds=10.0,
        )
        assert result.outcome == OUTCOME_PARTIAL
        assert result.candidate is not None
        assert all(
            lesson.period.school_date <= seed.year.preferred_end_date
            for lesson in result.candidate.lessons
        )

    async def test_f2_r08_adaptive_recovery_without_authorization_cannot_use_after_preferred(
        self,
        db_session,
    ):
        # Mon & Tue 09:00-10:00: Sep 7, Sep 8, Sep 14 (preferred), Sep 15..28 (after preferred)
        seed = await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_r08_admin",
            clerk_org_id="s7_r08_org",
            start_date=date(2026, 9, 7),
            preferred_end_date=date(2026, 9, 14),
            hard_end_date=date(2026, 9, 28),
            module_minutes=240,
        )
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=1,
                start_time=time(9, 0),
                end_time=time(10, 0),
            )
        )
        version = await add_version(db_session, seed, status="ACTIVE")
        seed.state.active_schedule_version_id = str(version.id)
        seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED

        for index, lesson_date in enumerate(
            [date(2026, 9, 7), date(2026, 9, 8), date(2026, 9, 14), date(2026, 9, 21)],
            start=1,
        ):
            start, end = lesson_interval(lesson_date, 8, 60)
            await add_lesson(
                db_session,
                seed,
                version,
                stable_key=f"{index}",
                school_date=lesson_date,
                start=start,
                end=end,
                teaching_unit_key=f"A:{seed.assignment.id}",
            )

        await record_execution(
            db_session,
            seed.organization.id,
            seed.year.id,
            seed.assignment.id,
            ExecutionEntry(
                "exec:1",
                1,
                seed.membership.id,
                "Aula lecionada",
                (ModuleCredit(seed.module.id, 60),),
                recorded_at=datetime.combine(date(2026, 9, 7), time(10, 0), tzinfo=UTC),
            ),
            planning_relevant=True,
        )
        # Sep 14 becomes blocked; class has no deadline authorization -> recovery keeps Sep 8
        # and drops Sep 21 without placing anything after preferred_end_date.
        db_session.add(
            models.SchoolCalendarEvent(
                organization_id=seed.organization.id,
                school_year_start_year=2026,
                name="Feriado local",
                start_date=date(2026, 9, 14),
                end_date=date(2026, 9, 14),
                event_type=models.CalendarEventType.national_holiday,
            )
        )
        await db_session.commit()

        now_r08 = datetime(2026, 9, 7, 18, 0, tzinfo=UTC)
        bundle_r08 = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=now_r08,
        )
        assert bundle_r08.snapshot.authorized_after_preferred_class_ids == frozenset()
        res_r08 = repair_schedule(
            bundle_r08.snapshot,
            bundle_r08.periods,
            bundle_r08.baseline,
            search=search_adaptive_schedule,
            policy=bundle_r08.policy,
            allow_partial=True,
            time_limit_seconds=10.0,
        )
        assert res_r08.outcome == OUTCOME_PARTIAL
        assert res_r08.candidate is not None
        assert sum(u.minutes for u in res_r08.candidate.unplaced) == 120
        assert [lesson.period.school_date for lesson in res_r08.candidate.lessons] == [
            date(2026, 9, 8)
        ]

    async def test_f2_r09_revoke_authorization_keeps_past_and_drops_future_after_preferred(
        self,
        async_client,
        db_session,
    ):
        # Part A: now <= preferred_end_date -> revoking drops editable future lessons > preferred
        seed = await _seed_school_with_monday_grid(
            db_session,
            clerk_user_id="s7_r09_admin",
            clerk_org_id="s7_r09_org",
            start_date=date(2026, 9, 7),
            preferred_end_date=date(2026, 9, 14),
            hard_end_date=date(2026, 10, 5),
            module_minutes=180,
        )
        version = await add_version(db_session, seed, status="ACTIVE")
        seed.state.active_schedule_version_id = str(version.id)
        seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED

        lessons_db = []
        for index, lesson_date in enumerate(
            [date(2026, 9, 7), date(2026, 9, 14), date(2026, 9, 21)],
            start=1,
        ):
            # Europe/Lisbon is UTC+1 in September, so 09:00-10:00 local is 08:00-09:00 UTC.
            start, end = lesson_interval(lesson_date, 8, 60)
            lesson_row = await add_lesson(
                db_session,
                seed,
                version,
                stable_key=f"{index}",
                school_date=lesson_date,
                start=start,
                end=end,
                teaching_unit_key=f"A:{seed.assignment.id}",
            )
            db_session.add(
                SchedulerLessonSliceV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    lesson_id=lesson_row.id,
                    module_id=seed.module.id,
                    offset_minutes=(index - 1) * 60,
                    minutes=60,
                )
            )
            lessons_db.append(lesson_row)

        await record_execution(
            db_session,
            seed.organization.id,
            seed.year.id,
            seed.assignment.id,
            ExecutionEntry(
                "exec:1",
                1,
                seed.membership.id,
                "Aula lecionada",
                (ModuleCredit(seed.module.id, 60),),
                recorded_at=datetime.combine(date(2026, 9, 7), time(10, 0), tzinfo=UTC),
            ),
            planning_relevant=True,
        )
        await db_session.commit()

        grant = await async_client.post(
            BASE_URL,
            json={"class_ids": [seed.class_.id]},
            headers=_auth_headers("s7_r09_admin"),
        )
        assert grant.status_code == 200

        revoke = await async_client.delete(
            f"{BASE_URL}/{seed.class_.id}",
            headers=_auth_headers("s7_r09_admin"),
        )
        assert revoke.status_code == 204

        now_before_preferred = datetime(2026, 9, 10, 8, 0, tzinfo=UTC)
        bundle_a = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=now_before_preferred,
        )
        assert bundle_a.snapshot.authorized_after_preferred_class_ids == frozenset()
        res_a = repair_schedule(
            bundle_a.snapshot,
            bundle_a.periods,
            bundle_a.baseline,
            search=search_adaptive_schedule,
            policy=bundle_a.policy,
            allow_partial=True,
            time_limit_seconds=10.0,
        )
        assert res_a.outcome == OUTCOME_PARTIAL
        assert res_a.candidate is not None
        assert sum(u.minutes for u in res_a.candidate.unplaced) == 60
        assert [lesson.period.school_date for lesson in res_a.candidate.lessons] == [
            date(2026, 9, 14)
        ]

        # Part B: past/started lesson after preferred_end_date (Sep 21) is never deleted on revoke
        # and stays protected in load_snapshot even without authorization.
        await record_execution(
            db_session,
            seed.organization.id,
            seed.year.id,
            seed.assignment.id,
            ExecutionEntry(
                "exec:2",
                1,
                seed.membership.id,
                "Aula lecionada",
                (ModuleCredit(seed.module.id, 60),),
                recorded_at=datetime.combine(date(2026, 9, 14), time(10, 0), tzinfo=UTC),
            ),
            planning_relevant=True,
        )
        await db_session.commit()

        await db_session.refresh(lessons_db[2])
        assert lessons_db[2].school_date == date(2026, 9, 21)

        now_during_sep21 = datetime(2026, 9, 21, 8, 30, tzinfo=UTC)
        bundle_b = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=now_during_sep21,
        )
        assert bundle_b.snapshot.authorized_after_preferred_class_ids == frozenset()
        assert [lesson.period.school_date for lesson in bundle_b.snapshot.protected_lessons] == [
            date(2026, 9, 21)
        ]
