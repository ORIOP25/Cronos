"""Integration tests for Phase 2 S9: read-only progression endpoint (F2-R20..R22, I08)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from app import models
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.infrastructure.jobs import enqueue_generation
from app.scheduler.infrastructure.models import (
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerVersionUnplacedV1,
)
from app.scheduler.infrastructure.progress import record_execution
from app.scheduler.infrastructure.proposals import approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from app.services.progression_service import get_progression
from tests._support.db_fixtures import (
    TestingSessionLocal,
    create_completed_organization,
    test_engine,
)
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
    seed_v1_assignment,
)

pytestmark = pytest.mark.postgresql

BASE_URL = "/api/v1/progression"
DEADLINE_URL = "/api/v1/scheduler/deadline-authorizations"


def _auth_headers(clerk_user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {clerk_user_id}"}


def _next_monday(today: date) -> date:
    return today + timedelta(days=(7 - today.weekday()) or 7)


async def _run_worker(monkeypatch, now: datetime) -> None:
    from app import scheduler_v1_worker as worker

    monkeypatch.setattr(worker, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(worker, "engine_async", test_engine)
    monkeypatch.setattr(worker, "_now", lambda: now)
    monkeypatch.setattr(worker, "RECOVERY_ASSESSMENT_SECONDS", 0.0)
    await worker.process_next_jobs()


class TestProgressionEndpoint:
    async def test_f2_r22_estimate_before_publish_and_missing_after_partial_approval(
        self,
        async_client,
        db_session,
        monkeypatch,
    ):
        today = date.today()
        start = _next_monday(today)
        preferred = start + timedelta(days=8)
        hard = start + timedelta(days=180)
        now = datetime.combine(start - timedelta(days=1), time(6, 0), tzinfo=UTC)
        seed = await seed_generatable_school(
            db_session,
            clerk_user_id="s9_r22_admin",
            clerk_org_id="s9_r22_org",
            module_minutes=800,
            preferred_end_date=preferred,
        )
        seed.year.start_date = start
        seed.year.preferred_end_date = preferred
        seed.year.hard_end_date = hard
        await db_session.commit()

        headers = _auth_headers("s9_r22_admin")
        before = await async_client.get(BASE_URL, headers=headers)
        assert before.status_code == 200
        before_body = before.json()
        assert before_body["is_estimate"] is True
        assert before_body["class_max_week_minutes"] is None
        before_class = next(
            item for item in before_body["classes"] if item["class_id"] == seed.class_.id
        )
        assert before_class["remaining_minutes"] == 800
        assert before_class["scheduled_minutes"] == 0
        assert before_class["missing_minutes"] is None

        await enqueue_generation(
            db_session,
            seed.organization.id,
            idempotency_key="s9-r22-partial",
            requested_by_membership_id=seed.membership.id,
            now_utc=now,
        )
        await db_session.commit()
        await _run_worker(monkeypatch, now)

        proposal = await current_proposal(db_session, seed.organization.id)
        assert proposal is not None
        await db_session.refresh(seed.state)
        await approve_proposal(
            db_session,
            organization_id=seed.organization.id,
            proposal_id=proposal["proposal_id"],
            decided_by_membership_id=seed.membership.id,
            now_utc=now,
        )
        await db_session.commit()

        after = await async_client.get(BASE_URL, headers=headers)
        assert after.status_code == 200
        after_body = after.json()
        assert after_body["is_estimate"] is False
        after_class = next(
            item for item in after_body["classes"] if item["class_id"] == seed.class_.id
        )
        assert after_class["missing_minutes"] == 600
        assert after_class["unplaced_minutes"] == 600
        assert after_class["scheduled_minutes"] == 200

    async def test_f2_i08_executed_minutes_follow_the_c04_ledger(
        self,
        async_client,
        db_session,
    ):
        seed = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_i08_admin",
            clerk_org_id="s9_i08_org",
            module_minutes=180,
        )
        today = date.today()
        seed.year.start_date = today - timedelta(days=14)
        seed.year.preferred_end_date = today + timedelta(days=180)
        seed.year.hard_end_date = today + timedelta(days=200)
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            )
        )
        await db_session.commit()

        headers = _auth_headers("s9_i08_admin")
        before = await async_client.get(BASE_URL, headers=headers)
        assert before.status_code == 200
        before_class = next(
            item for item in before.json()["classes"] if item["class_id"] == seed.class_.id
        )
        assert before_class["executed_minutes"] == 0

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
                recorded_at=datetime.now(UTC),
            ),
            planning_relevant=True,
        )
        await db_session.commit()

        after = await async_client.get(BASE_URL, headers=headers)
        assert after.status_code == 200
        after_body = after.json()
        after_class = next(
            item for item in after_body["classes"] if item["class_id"] == seed.class_.id
        )
        assert after_class["executed_minutes"] - before_class["executed_minutes"] == 60
        assert after_class["executed_minutes"] == 60
        assert after_class["remaining_minutes"] == 120
        assert after_class["subjects"][0]["modules"][0]["executed_minutes"] == 60
        assert after_body["teachers"][0]["executed_minutes"] == 60

    async def test_class_hour_limits_of_the_school_change_the_report(
        self,
        async_client,
        db_session,
    ):
        seed = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_limits_admin",
            clerk_org_id="s9_limits_org",
            module_minutes=1200,
        )
        today = date.today()
        seed.year.start_date = today - timedelta(days=14)
        seed.year.preferred_end_date = today + timedelta(days=180)
        seed.year.hard_end_date = today + timedelta(days=200)
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            )
        )
        await db_session.commit()
        headers = _auth_headers("s9_limits_admin")

        async def class_row():
            body = (await async_client.get(BASE_URL, headers=headers)).json()
            row = next(item for item in body["classes"] if item["class_id"] == seed.class_.id)
            return body["class_max_week_minutes"], row["risk_status"]

        assert await class_row() == (None, "ON_TRACK")
        saved = await async_client.put(
            "/api/v1/school/settings/class-hours",
            headers=headers,
            json={"class_max_day_minutes": 30, "class_max_week_minutes": 1800},
        )
        assert saved.status_code == 200, saved.text
        assert await class_row() == (1800, "DOES_NOT_FIT")

    async def test_a_lesson_given_earlier_this_week_uses_up_the_week_limit(self, db_session):
        monday, wednesday = date(2026, 10, 5), date(2026, 10, 7)
        seed = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_week_admin",
            clerk_org_id="s9_week_org",
            module_minutes=120,
        )
        seed.year.start_date = monday
        seed.year.preferred_end_date = seed.year.hard_end_date = date(2026, 10, 9)
        for weekday in (2, 3):
            db_session.add(
                models.Timeslot(
                    organization_id=seed.organization.id,
                    day_of_week=weekday,
                    start_time=time(9, 0),
                    end_time=time(10, 0),
                )
            )
        db_session.add(
            models.OrganizationGridSettings(
                organization_id=seed.organization.id, class_max_week_minutes=120
            )
        )
        version = await add_version(db_session, seed)

        async def risk():
            await db_session.commit()
            report = await get_progression(db_session, seed.organization.id, today=wednesday)
            return report.classes[0].risk_status

        assert await risk() == "ON_TRACK"
        start, end = lesson_interval(monday, 9)
        lesson = await add_lesson(
            db_session,
            seed,
            version,
            stable_key="monday",
            school_date=monday,
            start=start,
            end=end,
        )
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                module_id=seed.module.id,
                offset_minutes=0,
                minutes=60,
            )
        )
        assert await risk() == "DOES_NOT_FIT"
        # A reported absence means that the class did not have the lesson.
        db_session.add(
            SchedulerLessonLogV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                status="OCCURRENCE",
                revision=1,
                logged_by_membership_id=seed.membership.id,
                logged_at=end,
                created_at=end,
                updated_at=end,
            )
        )
        assert await risk() == "ON_TRACK"

    async def test_f2_r20_tenant_isolation_hides_other_school_data(
        self,
        async_client,
        db_session,
    ):
        seed_a = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_iso_admin_a",
            clerk_org_id="s9_iso_org_a",
            module_minutes=600,
        )
        seed_b = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_iso_admin_b",
            clerk_org_id="s9_iso_org_b",
            module_minutes=120,
        )
        today = date.today()
        seed_a.year.start_date = today - timedelta(days=14)
        seed_a.year.preferred_end_date = today + timedelta(days=180)
        seed_a.year.hard_end_date = today + timedelta(days=200)
        db_session.add(
            models.Timeslot(
                organization_id=seed_a.organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            )
        )
        version_a = await add_version(db_session, seed_a, status="ACTIVE")
        db_session.add(
            SchedulerVersionUnplacedV1(
                organization_id=seed_a.organization.id,
                school_year_id=seed_a.year.id,
                version_id=version_a.id,
                assignment_id=seed_a.assignment.id,
                teaching_unit_key=f"A:{seed_a.assignment.id}",
                module_id=seed_a.module.id,
                unplaced_minutes=600,
                cause_code="INSUFFICIENT_CLASS_TIME",
                created_at=datetime.now(UTC),
            )
        )
        await db_session.commit()

        headers_a = _auth_headers("s9_iso_admin_a")
        headers_b = _auth_headers("s9_iso_admin_b")
        grant = await async_client.post(
            DEADLINE_URL,
            json={"class_ids": [seed_a.class_.id]},
            headers=headers_a,
        )
        assert grant.status_code == 200

        list_b = await async_client.get(BASE_URL, headers=headers_b)
        assert list_b.status_code == 200
        body_b = list_b.json()
        assert body_b["school_year_id"] == seed_b.year.id
        assert [item["class_id"] for item in body_b["classes"]] == [seed_b.class_.id]
        assert all(seed_a.class_.id != item["class_id"] for item in body_b["classes"])
        assert all(item["unplaced_minutes"] == 0 for item in body_b["classes"])
        assert body_b["teachers"]

        list_a = await async_client.get(BASE_URL, headers=headers_a)
        assert list_a.status_code == 200
        body_a = list_a.json()
        class_a = next(item for item in body_a["classes"] if item["class_id"] == seed_a.class_.id)
        assert class_a["deadline_authorized"] is True
        assert class_a["unplaced_minutes"] == 600
        assert class_a["risk_status"] == "DOES_NOT_FIT"
        assert "NO_SCHOOL_DAYS" not in class_a["risk_causes"]
        assert "CLASS_WITHOUT_FREE_HOURS" not in class_a["risk_causes"]

    async def test_future_scheduled_excludes_completed_logs_and_counts_withdrawn(
        self,
        async_client,
        db_session,
    ):
        seed = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_logs_admin",
            clerk_org_id="s9_logs_org",
            module_minutes=300,
        )
        today = date.today()
        seed.year.start_date = today - timedelta(days=14)
        seed.year.preferred_end_date = today + timedelta(days=180)
        seed.year.hard_end_date = today + timedelta(days=200)
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            )
        )
        version = await add_version(db_session, seed, status="ACTIVE")
        unit_key = f"A:{seed.assignment.id}"
        completed_start, completed_end = lesson_interval(today, 8, 60)
        completed = await add_lesson(
            db_session,
            seed,
            version,
            stable_key="completed-log",
            school_date=today,
            start=completed_start,
            end=completed_end,
            credit_minutes=60,
            teaching_unit_key=unit_key,
        )
        withdrawn_date = today + timedelta(days=7)
        withdrawn_start, withdrawn_end = lesson_interval(withdrawn_date, 8, 60)
        withdrawn = await add_lesson(
            db_session,
            seed,
            version,
            stable_key="withdrawn-log",
            school_date=withdrawn_date,
            start=withdrawn_start,
            end=withdrawn_end,
            credit_minutes=60,
            teaching_unit_key=unit_key,
        )
        db_session.add_all(
            [
                SchedulerLessonSliceV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    lesson_id=completed.id,
                    module_id=seed.module.id,
                    offset_minutes=0,
                    minutes=60,
                ),
                SchedulerLessonSliceV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    lesson_id=withdrawn.id,
                    module_id=seed.module.id,
                    offset_minutes=0,
                    minutes=60,
                ),
            ]
        )
        now = datetime.now(UTC)
        db_session.add_all(
            [
                SchedulerLessonLogV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    lesson_id=completed.id,
                    status="COMPLETED",
                    revision=1,
                    logged_by_membership_id=seed.membership.id,
                    logged_at=now,
                    created_at=now,
                    updated_at=now,
                ),
                SchedulerLessonLogV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    lesson_id=withdrawn.id,
                    status="OCCURRENCE",
                    revision=1,
                    logged_by_membership_id=seed.membership.id,
                    logged_at=now,
                    created_at=now,
                    updated_at=now,
                    withdrawn_at=now,
                ),
            ]
        )
        await db_session.commit()

        response = await async_client.get(BASE_URL, headers=_auth_headers("s9_logs_admin"))
        assert response.status_code == 200
        body = response.json()
        assert body["is_estimate"] is False
        class_row = next(item for item in body["classes"] if item["class_id"] == seed.class_.id)
        assert class_row["scheduled_minutes"] == 60
        assert class_row["missing_minutes"] == 240
        assert class_row["subjects"][0]["modules"][0]["scheduled_minutes"] == 60

    async def test_inactive_teacher_membership_flags_module_without_teacher(
        self,
        async_client,
        db_session,
    ):
        seed = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_inactive_admin",
            clerk_org_id="s9_inactive_org",
            module_minutes=600,
        )
        today = date.today()
        seed.year.start_date = today - timedelta(days=14)
        seed.year.preferred_end_date = today + timedelta(days=180)
        seed.year.hard_end_date = today + timedelta(days=200)
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            )
        )
        teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
        membership = await db_session.get(
            models.OrganizationMembership, teacher.organization_membership_id
        )
        membership.lifecycle_status = models.MembershipLifecycleStatus.archived
        await db_session.commit()

        response = await async_client.get(BASE_URL, headers=_auth_headers("s9_inactive_admin"))
        assert response.status_code == 200
        body = response.json()
        class_row = next(item for item in body["classes"] if item["class_id"] == seed.class_.id)
        assert class_row["risk_status"] == "DOES_NOT_FIT"
        assert "MODULE_WITHOUT_TEACHER" in class_row["risk_causes"]
        assert class_row["subjects"][0]["modules"][0]["teacher_active"] is False
        assert body["teachers"] == []

    async def test_configuration_error_maps_to_validation_error(
        self,
        async_client,
        db_session,
    ):
        seed = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_cfg_admin",
            clerk_org_id="s9_cfg_org",
        )
        db_session.add(
            models.SchoolCalendarEvent(
                organization_id=seed.organization.id,
                school_year_start_year=seed.year.start_date.year,
                name="Evento inválido",
                start_date=date(2026, 9, 10),
                end_date=date(2026, 9, 9),
                event_type=models.CalendarEventType.national_holiday,
            )
        )
        await db_session.commit()

        response = await async_client.get(BASE_URL, headers=_auth_headers("s9_cfg_admin"))
        assert response.status_code == 422
        assert "INVALID_CALENDAR_EVENT" in response.text

    async def test_fixed_lesson_rule_does_not_block_progression(
        self,
        async_client,
        db_session,
    ):
        seed = await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_lock_admin",
            clerk_org_id="s9_lock_org",
        )
        timeslot = models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=0,
            start_time=time(9, 0),
            end_time=time(10, 0),
        )
        db_session.add(timeslot)
        await db_session.flush()
        db_session.add(
            models.SchoolRule(
                organization_id=seed.organization.id,
                kind="FIXED_LESSON",
                strength="HARD",
                target_count=3,
                weekdays=[0],
                start_time=time(9, 0),
                end_time=time(10, 0),
                targets=[
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id,
                        teacher_id=seed.assignment.teacher_id,
                    ),
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id,
                        class_id=seed.class_.id,
                    ),
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id,
                        subject_id=seed.subject.id,
                    ),
                ],
            )
        )
        await db_session.commit()

        response = await async_client.get(BASE_URL, headers=_auth_headers("s9_lock_admin"))
        assert response.status_code == 200
        assert any(item["class_id"] == seed.class_.id for item in response.json()["classes"])

    async def test_non_direction_member_is_forbidden(
        self,
        async_client,
        db_session,
        clerk_teacher_headers,
    ):
        await seed_v1_assignment(
            db_session,
            clerk_user_id="s9_perm_admin",
            clerk_org_id="s9_perm_org",
        )
        await db_session.commit()

        response = await async_client.get(BASE_URL, headers=clerk_teacher_headers)
        assert response.status_code == 403


class TestProgressionEmptySchool:
    async def test_empty_school_returns_empty_lists(
        self,
        async_client,
        db_session,
    ):
        organization, _user = await create_completed_organization(
            db_session, clerk_user_id="s9_empty_admin", clerk_org_id="s9_empty_org"
        )
        today = date.today()
        year = models.SchedulerSchoolYear(
            organization_id=organization.id,
            label="2026/27",
            start_date=today,
            preferred_end_date=today + timedelta(days=180),
            hard_end_date=today + timedelta(days=200),
        )
        db_session.add(year)
        await db_session.commit()

        response = await async_client.get(BASE_URL, headers=_auth_headers("s9_empty_admin"))
        assert response.status_code == 200
        body = response.json()
        assert body["school_year_id"] == year.id
        assert body["is_estimate"] is True
        assert body["classes"] == []
        assert body["teachers"] == []
