"""The two lesson switches of a school (phase 1, S3): Sumários no Cronos and Aprovação de aulas.

Scenario IDs F1-R15, F1-R16, F1-R42 and the decision F1-D38 come from
PHASE_1_SCHOOL_DATA.md and its WBS. The administrator and the teacher act over
HTTP, like in test_lesson_approval.py, whose seeds and helpers are reused.
"""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

import pytest
from joint_lesson_support import add_joint_lesson, seed_joint_pair
from sqlalchemy import func, select
from test_lesson_approval import (
    NOW,
    PAST_START,
    _add_past_lesson,
    _decide_over_http,
    _execution_count,
    _headers,
    _joint_substitution,
    _log_of,
    _seed_school,
    _submit,
)

from app import models, schemas
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.jobs import GenerationUnavailable, enqueue_generation
from app.scheduler.infrastructure.operations import record_lesson_log
from app.scheduler.infrastructure.progress import load_executed_minutes
from app.scheduler.infrastructure.queries import scheduler_status
from app.services import dashboard_service, grid_change_service
from tests._support.db_fixtures import create_teacher_user
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql

SETTINGS = "/api/v1/school/settings/"
LOGS_OFF = {"lesson_logs_enabled": False}
APPROVAL_OFF = {"lesson_approval_enabled": False}
PENDING_MESSAGE = "Há aulas à espera de aprovação. Decida-as antes de desligar esta opção."


COUNTS_ALREADY_MESSAGE = "Esta aula já conta. Peça ao administrador para a corrigir."


async def _save(async_client, clerk_user_id: str, **fields):
    return await async_client.post(SETTINGS, json=fields, headers=_headers(clerk_user_id))


async def _switches(async_client, clerk_user_id: str) -> tuple[bool, bool]:
    seen = await _member_sees(async_client, clerk_user_id)
    return seen["lesson_logs_enabled"], seen["lesson_approval_enabled"]


async def _member_sees(async_client, clerk_user_id: str) -> dict:
    response = await async_client.get("/api/v1/members/me", headers=_headers(clerk_user_id))
    assert response.status_code == 200, response.text
    body = response.json()
    return {key: body[key] for key in ("lesson_logs_enabled", "lesson_approval_enabled")}


async def _put_log(async_client, lesson_id: int, clerk_user_id: str, status="COMPLETED", **extra):
    return await async_client.put(
        f"/api/v1/schedule/lessons/{lesson_id}/log",
        json={"status": status, "summary": "Aula dada.", "notes": None, **extra},
        headers=_headers(clerk_user_id),
    )


async def _state_events(db_session) -> int:
    return await db_session.scalar(select(func.count(models.SchedulerStateVersionEvent.id)))


async def test_a_school_that_changes_nothing_keeps_today_behavior(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="hoje")
    lesson = await _add_past_lesson(db_session, seed, version, key="9001")

    assert await _member_sees(async_client, "hoje_teacher") == {
        "lesson_logs_enabled": True,
        "lesson_approval_enabled": True,
    }
    response = await _put_log(async_client, lesson.id, "hoje_teacher")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "SUBMITTED"
    assert response.json()["credited_minutes"] == 0


async def test_turning_logs_off_turns_approval_off_in_the_same_save(db_session, async_client):
    await _seed_school(db_session, prefix="duplo")

    response = await _save(async_client, "duplo_admin", **LOGS_OFF)

    assert response.status_code == 200, response.text
    assert response.json()["lesson_logs_enabled"] is False
    assert response.json()["lesson_approval_enabled"] is False
    assert await _member_sees(async_client, "duplo_teacher") == {
        "lesson_logs_enabled": False,
        "lesson_approval_enabled": False,
    }


async def test_omitted_switches_keep_their_value(db_session, async_client):
    await _seed_school(db_session, prefix="omite")

    approval_off = await _save(async_client, "omite_admin", **APPROVAL_OFF)
    other_field = await _save(async_client, "omite_admin", repair_stability_window_days=7)

    assert approval_off.status_code == 200, approval_off.text
    assert other_field.status_code == 200, other_field.text
    assert await _switches(async_client, "omite_admin") == (True, False)


async def test_approval_on_while_logs_are_off_is_refused_in_portuguese(db_session, async_client):
    await _seed_school(db_session, prefix="ordem")
    assert (await _save(async_client, "ordem_admin", **LOGS_OFF)).status_code == 200

    only_approval = await _save(async_client, "ordem_admin", lesson_approval_enabled=True)
    contradiction = await _save(
        async_client, "ordem_admin", lesson_logs_enabled=False, lesson_approval_enabled=True
    )

    for response in (only_approval, contradiction):
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "lesson_approval_requires_logs"
        assert detail["message"] == "Ligue primeiro os sumários para ligar a aprovação de aulas."
    assert await _switches(async_client, "ordem_admin") == (False, False)
    both_on = await _save(
        async_client, "ordem_admin", lesson_logs_enabled=True, lesson_approval_enabled=True
    )
    assert both_on.status_code == 200, both_on.text
    assert await _switches(async_client, "ordem_admin") == (True, True)


async def test_switches_create_no_planning_revision(db_session, async_client):
    await _seed_school(db_session, prefix="revisao")
    before = await _state_events(db_session)

    saved = [
        await _save(async_client, "revisao_admin", **APPROVAL_OFF),
        await _save(async_client, "revisao_admin", **LOGS_OFF),
        await _save(async_client, "revisao_admin", lesson_logs_enabled=True),
    ]

    assert [response.status_code for response in saved] == [200, 200, 200]
    assert await _state_events(db_session) == before


async def test_r15_turning_logs_off_with_a_lesson_awaiting_approval_is_refused(
    db_session, async_client
):
    seed, version = await _seed_school(db_session, prefix="r15")
    lesson = await _add_past_lesson(db_session, seed, version, key="9101")
    await _submit(async_client, lesson.id, "r15_teacher")

    response = await _save(async_client, "r15_admin", **LOGS_OFF)

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "lesson_approvals_pending"
    assert detail["message"] == PENDING_MESSAGE
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    start = PAST_START.astimezone(ZoneInfo(seed.year.timezone))
    assert detail["context"] == {
        "pending": [
            {
                "kind": "lesson",
                "date": start.date().isoformat(),
                "start_time": start.strftime("%H:%M"),
                "end_time": "11:50",
                "class_names": [seed.class_.name],
                "subject_name": seed.subject.name,
                "teacher_name": teacher.name,
            }
        ]
    }
    assert await _switches(async_client, "r15_admin") == (True, True)
    assert (await _log_of(db_session, lesson.id)).status == "SUBMITTED"


async def test_r15_turning_approval_off_with_a_lesson_awaiting_approval_is_refused(
    db_session, async_client
):
    seed, version = await _seed_school(db_session, prefix="r15b")
    lesson = await _add_past_lesson(db_session, seed, version, key="9201")
    await _submit(async_client, lesson.id, "r15b_teacher")

    response = await _save(async_client, "r15b_admin", **APPROVAL_OFF)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "lesson_approvals_pending"
    assert await _switches(async_client, "r15b_admin") == (True, True)

    approved = await _decide_over_http(
        async_client, "r15b_admin", decision="APPROVE", items=[("lesson", lesson.id)]
    )
    assert approved.status_code == 200, approved.text
    assert (await _save(async_client, "r15b_admin", **LOGS_OFF)).status_code == 200
    assert await _switches(async_client, "r15b_admin") == (False, False)


async def test_r15_lists_a_substitute_lesson_awaiting_approval(db_session, async_client):
    seed, class_b, lesson_a, teacher, _assignments, blocks = await _joint_substitution(
        db_session, prefix="r15c"
    )
    await create_teacher_user(
        db_session,
        clerk_user_id="r15c_sub",
        org_id=seed.organization.id,
        teacher_id=teacher.id,
    )
    await db_session.commit()
    sent = await async_client.put(
        f"/api/v1/schedule/operational-blocks/{blocks[seed.class_.id].id}/log",
        json={"status": "COMPLETED", "summary": "Inglês.", "notes": None},
        headers=_headers("r15c_sub"),
    )
    assert sent.status_code == 200, sent.text

    response = await _save(async_client, "r15c_admin", **LOGS_OFF)

    assert response.status_code == 409, response.text
    [item] = response.json()["detail"]["context"]["pending"]
    assert item["kind"] == "operational_block"
    assert item["teacher_name"] == teacher.name
    assert item["subject_name"] == "Inglês"
    assert item["class_names"] == [seed.class_.name, class_b.name]
    assert await _switches(async_client, "r15c_admin") == (True, True)


async def test_f1_d38_with_approval_off_the_teacher_lesson_counts_at_once(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="d38")
    lesson = await _add_past_lesson(db_session, seed, version, key="9301", minutes=60)
    assert (await _save(async_client, "d38_admin", **APPROVAL_OFF)).status_code == 200

    response = await _put_log(async_client, lesson.id, "d38_teacher")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "COMPLETED"
    assert response.json()["credited_minutes"] == 60
    log = await _log_of(db_session, lesson.id)
    assert log.status == "COMPLETED"
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == 60
    waiting = await async_client.get("/api/v1/lesson-approvals/", headers=_headers("d38_admin"))
    assert waiting.json() == []
    again = await _put_log(async_client, lesson.id, "d38_teacher", summary="Outra vez.")
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "lesson_counted"
    assert again.json()["detail"]["message"] == COUNTS_ALREADY_MESSAGE


async def test_f1_d38_with_approval_off_a_substitute_lesson_counts_at_once(
    db_session, async_client
):
    seed, class_b, lesson_a, teacher, assignments, blocks = await _joint_substitution(
        db_session, prefix="d38b"
    )
    await create_teacher_user(
        db_session,
        clerk_user_id="d38b_sub",
        org_id=seed.organization.id,
        teacher_id=teacher.id,
    )
    await db_session.commit()
    assert (await _save(async_client, "d38b_admin", **APPROVAL_OFF)).status_code == 200

    sent = await async_client.put(
        f"/api/v1/schedule/operational-blocks/{blocks[seed.class_.id].id}/log",
        json={"status": "COMPLETED", "summary": "Inglês.", "notes": None},
        headers=_headers("d38b_sub"),
    )

    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == "COMPLETED"
    executed = await load_executed_minutes(
        db_session, seed.organization.id, [assignments[seed.class_.id].id]
    )
    assert sum(executed[assignments[seed.class_.id].id].values()) == lesson_a.credit_minutes
    waiting = await async_client.get("/api/v1/lesson-approvals/", headers=_headers("d38b_admin"))
    assert waiting.json() == []
    again = await async_client.put(
        f"/api/v1/schedule/operational-blocks/{blocks[seed.class_.id].id}/log",
        json={"status": "COMPLETED", "summary": "Outra vez.", "notes": None},
        headers=_headers("d38b_sub"),
    )
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["message"] == COUNTS_ALREADY_MESSAGE


async def test_with_logs_off_nobody_records_a_lesson_given(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="semlog")
    lesson = await _add_past_lesson(db_session, seed, version, key="9401")
    assert (await _save(async_client, "semlog_admin", **LOGS_OFF)).status_code == 200

    for clerk_user_id in ("semlog_teacher", "semlog_admin"):
        response = await _put_log(async_client, lesson.id, clerk_user_id)
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "lesson_logs_disabled"
        assert (
            response.json()["detail"]["message"]
            == "Os sumários estão desligados nesta escola. Esta aula não se regista no Cronos."
        )

    assert await _log_of(db_session, lesson.id) is None
    assert await _execution_count(db_session) == 0


async def test_with_logs_off_a_joint_lesson_cannot_be_recorded(db_session, async_client):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="semlogj_admin", clerk_org_id="semlogj_org"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="9501", start=PAST_START
    )
    await create_teacher_user(
        db_session,
        clerk_user_id="semlogj_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    await db_session.commit()
    assert (await _save(async_client, "semlogj_admin", **LOGS_OFF)).status_code == 200

    response = await _put_log(
        async_client, lesson_a.id, "semlogj_teacher", absent_class_ids=[class_b.id]
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "lesson_logs_disabled"
    assert await _log_of(db_session, lesson_a.id) is None
    assert await _log_of(db_session, lesson_b.id) is None


async def test_with_logs_off_a_substitute_lesson_cannot_be_recorded(db_session, async_client):
    seed, class_b, lesson_a, teacher, _assignments, blocks = await _joint_substitution(
        db_session, prefix="semlogb"
    )
    await create_teacher_user(
        db_session,
        clerk_user_id="semlogb_sub",
        org_id=seed.organization.id,
        teacher_id=teacher.id,
    )
    await db_session.commit()
    assert (await _save(async_client, "semlogb_admin", **LOGS_OFF)).status_code == 200
    block = blocks[seed.class_.id]

    for clerk_user_id in ("semlogb_sub", "semlogb_admin"):
        response = await async_client.put(
            f"/api/v1/schedule/operational-blocks/{block.id}/log",
            json={"status": "COMPLETED", "summary": "Inglês.", "notes": None},
            headers=_headers(clerk_user_id),
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "lesson_logs_disabled"

    await db_session.refresh(block)
    assert block.execution_status == models.OperationalBlockExecutionStatus.PENDING_LOG


async def test_with_logs_off_absences_and_their_decisions_still_work(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="falta_off")
    lesson = await _add_past_lesson(db_session, seed, version, key="9601")
    assert (await _save(async_client, "falta_off_admin", **LOGS_OFF)).status_code == 200

    reported = await _put_log(async_client, lesson.id, "falta_off_teacher", status="OCCURRENCE")

    assert reported.status_code == 200, reported.text
    assert (await _log_of(db_session, lesson.id)).status == "OCCURRENCE"
    item = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"][0]
    await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        item["id"],
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.GIVEN, version=item["version"]
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    await db_session.commit()
    assert (await _log_of(db_session, lesson.id)).status == "COMPLETED"
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == lesson.credit_minutes


async def test_with_logs_off_a_substitution_can_still_be_decided(db_session):
    seed, class_b, _lesson_a, _teacher, _assignments, blocks = await _joint_substitution(
        db_session, prefix="subst_off", switches_off=True
    )

    assert set(blocks) == {seed.class_.id, class_b.id}
    assert {block.status for block in blocks.values()} == {models.OperationalBlockStatus.ACTIVE}


async def test_r16_with_logs_off_an_absence_without_decision_still_blocks_generation(db_session):
    seed, version = await _seed_school(db_session, prefix="r16")
    lesson = await _add_past_lesson(db_session, seed, version, key="9701")
    await _add_past_lesson(db_session, seed, version, key="9702")
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta comunicada.",
        notes=None,
        now_utc=lesson.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    status = await scheduler_status(db_session, seed.organization.id, now_utc=NOW)
    assert status["eligibility"]["blocker"] == "PENDING_REVIEWS"
    with pytest.raises(GenerationUnavailable) as blocked:
        await enqueue_generation(
            db_session,
            seed.organization.id,
            idempotency_key="r16-absence",
            requested_by_membership_id=seed.membership.id,
            now_utc=NOW,
        )
    assert blocked.value.code == "pending_reviews"

    item = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"][0]
    await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        item["id"],
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.GIVEN, version=item["version"]
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    await db_session.commit()
    cleared = await scheduler_status(db_session, seed.organization.id, now_utc=NOW)
    # The other past lesson has no log and, with logs off, that does not block.
    assert cleared["eligibility"]["blocker"] is None


async def test_r42_with_logs_off_past_lessons_without_a_log_do_not_block_a_grid_change(
    db_session,
):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="r42-admin", clerk_org_id="r42-org"
    )
    active = await add_version(db_session, seed, status="ACTIVE")
    past = date(2020, 1, 1)
    start, end = lesson_interval(past, 9)
    await add_lesson(
        db_session, seed, active, stable_key="1", school_date=past, start=start, end=end
    )
    await db_session.flush()
    proposal = schemas.TimeslotBulkCreate(
        start_time="09:00",
        end_time="12:00",
        slot_duration_minutes=50,
        break_duration_minutes=10,
        break_overrides=[],
        days_of_week=[0],
    )

    with_logs = await grid_change_service.analyze_grid_change(
        db_session, seed.organization.id, proposal
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=date(2026, 9, 1),
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    await db_session.flush()
    without_logs = await grid_change_service.analyze_grid_change(
        db_session, seed.organization.id, proposal
    )

    assert with_logs.can_propose is False
    assert [row["date"] for row in with_logs.lessons_without_closure] == [past]
    assert without_logs.can_propose is True
    assert without_logs.lessons_without_closure == ()
    assert without_logs.blockers == ()


async def test_dashboard_with_logs_off_shows_no_missing_logs(db_session):
    seed, version = await _seed_school(db_session, prefix="painel")
    await _add_past_lesson(db_session, seed, version, key="9801")

    before = await dashboard_service.get_dashboard_insights(
        db_session, seed.organization.id, now=NOW
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    await db_session.commit()
    after = await dashboard_service.get_dashboard_insights(
        db_session, seed.organization.id, now=NOW
    )

    assert before.lesson_logs_enabled is True
    assert [row.value for row in before.teacher_missing_logs] == [1]
    assert sum(week.missing_logs for week in before.weeks) == 1
    assert after.lesson_logs_enabled is False
    assert after.teacher_missing_logs == []
    assert sum(week.missing_logs for week in after.weeks) == 0


async def test_switches_of_one_school_do_not_touch_another(db_session, async_client):
    seed_a, version_a = await _seed_school(db_session, prefix="esc_a")
    seed_b, version_b = await _seed_school(db_session, prefix="esc_b")
    lesson_b = await _add_past_lesson(db_session, seed_b, version_b, key="9901")
    assert (await _save(async_client, "esc_a_admin", **LOGS_OFF)).status_code == 200

    assert await _switches(async_client, "esc_a_admin") == (False, False)
    assert await _member_sees(async_client, "esc_b_teacher") == {
        "lesson_logs_enabled": True,
        "lesson_approval_enabled": True,
    }
    response = await _put_log(async_client, lesson_b.id, "esc_b_teacher")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "SUBMITTED"
    assert seed_a.organization.id != seed_b.organization.id and version_a.id != version_b.id
