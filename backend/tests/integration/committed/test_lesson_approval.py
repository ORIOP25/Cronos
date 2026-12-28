"""Per-lesson approval: teacher submission, administrator decisions and the generation gate.

Rules and scenario IDs (R01-R14) come from LESSON_APPROVAL_TECH_SPEC.md. The
teacher acts over HTTP as a teacher-only member; the administrator is the seed
admin. Lessons are past lessons of the active version, so they are finished.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from joint_lesson_support import add_joint_lesson, add_joint_subject, seed_joint_pair
from sqlalchemy import func, select

from app import models, schemas
from app.scheduler.domain.planned_credit import HandSetHours
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.jobs import (
    GenerationUnavailable,
    enqueue_generation,
    enqueue_grid_change,
)
from app.scheduler.infrastructure.models import (
    CurricularExecution,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import (
    record_lesson_log,
    record_operational_lesson_log,
)
from app.scheduler.infrastructure.progress import load_executed_minutes, load_open_debt
from app.scheduler.infrastructure.queries import scheduler_status
from app.scheduler.infrastructure.snapshot import load_version_lessons, split_version_history
from app.services import lesson_approval_service
from tests._support.db_fixtures import create_teacher_user
from tests._support.scheduler_v1 import add_lesson, add_version, seed_v1_assignment

pytestmark = pytest.mark.postgresql

PAST_START = datetime(2026, 9, 22, 10, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


async def _seed_school(db_session, *, prefix: str):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id=f"{prefix}_admin", clerk_org_id=f"{prefix}_org"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    await create_teacher_user(
        db_session,
        clerk_user_id=f"{prefix}_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    await db_session.commit()
    return seed, version


async def _add_past_lesson(
    db_session, seed, version, *, key: str, start: datetime = PAST_START, minutes: int = 50
) -> SchedulerLessonV1:
    end = start + timedelta(minutes=minutes)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=key,
        school_date=start.date(),
        start=start,
        end=end,
        credit_minutes=minutes,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=minutes,
        )
    )
    await db_session.commit()
    return lesson


def _headers(clerk_user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_{clerk_user_id}"}


async def _log_of(db_session, lesson_id: int) -> SchedulerLessonLogV1 | None:
    await db_session.commit()
    return await db_session.scalar(
        select(SchedulerLessonLogV1)
        .where(SchedulerLessonLogV1.lesson_id == lesson_id)
        .execution_options(populate_existing=True)
    )


async def _execution_count(db_session) -> int:
    await db_session.commit()
    return await db_session.scalar(select(func.count()).select_from(CurricularExecution))


async def test_teacher_completion_is_stored_as_submitted_without_credit(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="sub")
    lesson = await _add_past_lesson(db_session, seed, version, key="101")

    response = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson.id}/log",
        json={"status": "COMPLETED", "summary": "Aula dada.", "notes": None},
        headers=_headers("sub_teacher"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "SUBMITTED"
    assert response.json()["credited_minutes"] == 0
    log = await _log_of(db_session, lesson.id)
    assert log.status == "SUBMITTED"
    assert await _execution_count(db_session) == 0


async def test_submitted_past_lesson_is_not_history_for_the_generator(db_session):
    seed, version = await _seed_school(db_session, prefix="hist")
    submitted = await _add_past_lesson(db_session, seed, version, key="201")
    approved_like = await _add_past_lesson(
        db_session, seed, version, key="202", start=PAST_START + timedelta(hours=1)
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=submitted.id,
        status="COMPLETED",
        summary="Por rever.",
        notes=None,
        now_utc=submitted.ends_at,
        requires_approval=True,
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=approved_like.id,
        status="COMPLETED",
        summary="Dada.",
        notes=None,
        now_utc=approved_like.ends_at,
    )
    await db_session.commit()

    lessons = await load_version_lessons(
        db_session, seed.organization.id, seed.year.id, version, ZoneInfo(seed.year.timezone)
    )
    history, rest = await split_version_history(
        db_session,
        seed.organization.id,
        seed.year.id,
        version,
        lessons.lessons,
        {},
        {},
        HandSetHours(),
        now_utc=NOW,
    )

    history_ids = {row.lesson_id for row in history}
    rest_ids = {row.lesson_id for row in rest}
    assert int("202") in history_ids
    assert int("201") not in history_ids
    assert int("201") in rest_ids


async def test_teacher_cannot_change_an_approved_lesson(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="fecho")
    lesson = await _add_past_lesson(db_session, seed, version, key="301")
    approved = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson.id}/log",
        json={"status": "COMPLETED", "summary": "Aprovada.", "notes": None},
        headers=_headers("fecho_admin"),
    )
    assert approved.status_code == 200, approved.text

    for status in ("COMPLETED", "OCCURRENCE"):
        response = await async_client.put(
            f"/api/v1/schedule/lessons/{lesson.id}/log",
            json={"status": status, "summary": "Alteração.", "notes": None},
            headers=_headers("fecho_teacher"),
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "lesson_approved"
        assert response.json()["detail"]["message"] == (
            "Esta aula já foi aprovada. Peça ao administrador para a corrigir."
        )

    log = await _log_of(db_session, lesson.id)
    assert log.status == "COMPLETED"
    assert log.summary == "Aprovada."
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == lesson.credit_minutes


async def test_administrator_completion_is_approved_and_credited_at_once(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="direto")
    lesson = await _add_past_lesson(db_session, seed, version, key="401")

    response = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson.id}/log",
        json={"status": "COMPLETED", "summary": "Registo direto.", "notes": None},
        headers=_headers("direto_admin"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "COMPLETED"
    assert response.json()["credited_minutes"] == lesson.credit_minutes
    log = await _log_of(db_session, lesson.id)
    assert log.status == "COMPLETED"
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == lesson.credit_minutes


async def _joint_substitution(db_session, *, prefix: str, switches_off: bool = False):
    """A joint lesson whose two classes are covered by one joint substitute subject."""
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id=f"{prefix}_admin", clerk_org_id=f"{prefix}_org"
    )
    if switches_off:
        db_session.add(
            models.OrganizationSettings(
                organization_id=seed.organization.id,
                lesson_logs_enabled=False,
                lesson_approval_enabled=False,
            )
        )
    seed.year.timezone = "UTC"
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, _lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="501", start=PAST_START
    )
    db_session.add(
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=PAST_START.weekday(),
            start_time=time(10, 0),
            end_time=time(10, 50),
        )
    )
    subject, teacher, _module, assignments = await add_joint_subject(
        db_session, seed, class_b, name="Inglês"
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson_a.id,
        status="OCCURRENCE",
        summary="Falta.",
        notes=None,
        now_utc=PAST_START,
    )
    await db_session.commit()
    item = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"][0]
    await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        item["id"],
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.SUBSTITUTED,
            version=item["version"],
            substitute_teacher_id=teacher.id,
            substitute_subject_id=subject.id,
            class_ids=[seed.class_.id, class_b.id],
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=PAST_START,
    )
    await db_session.commit()
    blocks = (
        await db_session.scalars(
            select(models.OperationalScheduleBlock).where(
                models.OperationalScheduleBlock.organization_id == seed.organization.id,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            )
        )
    ).all()
    blocks_by_class = {row.class_id: row for row in blocks}
    return seed, class_b, lesson_a, teacher, assignments, blocks_by_class


async def test_joint_substitution_submission_keeps_absent_blocks_and_writes_no_execution(
    db_session,
):
    seed, class_b, lesson_a, teacher, assignments, blocks = await _joint_substitution(
        db_session, prefix="blk_sub"
    )
    block_a = blocks[seed.class_.id]

    log = await record_operational_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=teacher.organization_membership_id,
        operational_block_id=block_a.id,
        payload=schemas.LessonLogCreate(
            status=models.LessonLogStatus.COMPLETED,
            summary="Inglês dado.",
            notes=None,
            absent_class_ids=[class_b.id],
        ),
        now_utc=lesson_a.ends_at,
        requires_approval=True,
    )
    await db_session.commit()

    assert log.status == "SUBMITTED"
    await db_session.refresh(block_a)
    await db_session.refresh(blocks[class_b.id])
    assert block_a.execution_status == models.OperationalBlockExecutionStatus.PENDING_LOG
    assert blocks[class_b.id].status == models.OperationalBlockStatus.ACTIVE
    executed = await load_executed_minutes(
        db_session,
        seed.organization.id,
        [assignments[seed.class_.id].id, assignments[class_b.id].id],
    )
    assert sum(sum(row.values()) for row in executed.values()) == 0


async def _submit(async_client, lesson_id: int, clerk_user_id: str, **payload):
    body = {"status": "COMPLETED", "summary": "Aula dada.", "notes": None, **payload}
    response = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson_id}/log",
        json=body,
        headers=_headers(clerk_user_id),
    )
    assert response.status_code == 200, response.text
    return response


async def _decide_over_http(async_client, clerk_user_id: str, *, decision: str, items, reason=None):
    return await async_client.post(
        "/api/v1/lesson-approvals/decisions",
        json={
            "decision": decision,
            "reason": reason,
            "items": [{"kind": kind, "id": item_id} for kind, item_id in items],
        },
        headers=_headers(clerk_user_id),
    )


async def _teacher_membership_id(db_session, seed) -> int:
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    return teacher.organization_membership_id


async def test_approval_credits_the_submitted_lesson_to_the_teacher(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="aprova")
    lesson = await _add_past_lesson(db_session, seed, version, key="1001")
    await _submit(async_client, lesson.id, "aprova_teacher")

    response = await _decide_over_http(
        async_client, "aprova_admin", decision="APPROVE", items=[("lesson", lesson.id)]
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"decided": 1}
    log = await _log_of(db_session, lesson.id)
    assert log.status == "COMPLETED"
    assert log.logged_by_membership_id == await _teacher_membership_id(db_session, seed)
    assert log.reviewed_by_membership_id == seed.membership.id
    assert log.reviewed_at is not None
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == lesson.credit_minutes


async def test_rejection_returns_the_lesson_until_the_teacher_resubmits(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="rejeita")
    lesson = await _add_past_lesson(db_session, seed, version, key="1101")
    await _submit(async_client, lesson.id, "rejeita_teacher")

    response = await _decide_over_http(
        async_client,
        "rejeita_admin",
        decision="REJECT",
        items=[("lesson", lesson.id)],
        reason="Falta o sumário.",
    )

    assert response.status_code == 200, response.text
    log = await _log_of(db_session, lesson.id)
    assert log.status == "REJECTED"
    assert log.rejection_reason == "Falta o sumário."
    assert log.reviewed_by_membership_id == seed.membership.id
    assert await _execution_count(db_session) == 0

    await _submit(async_client, lesson.id, "rejeita_teacher", summary="Sumário completo.")
    log = await _log_of(db_session, lesson.id)
    assert log.status == "SUBMITTED"
    assert log.rejection_reason is None
    assert log.reviewed_at is None
    assert log.reviewed_by_membership_id is None


async def test_batch_with_a_decided_item_changes_nothing(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="lote")
    first = await _add_past_lesson(db_session, seed, version, key="1201")
    second = await _add_past_lesson(
        db_session, seed, version, key="1202", start=PAST_START + timedelta(hours=1)
    )
    await _submit(async_client, first.id, "lote_teacher")
    await _submit(async_client, second.id, "lote_teacher")
    first_done = await _decide_over_http(
        async_client, "lote_admin", decision="APPROVE", items=[("lesson", first.id)]
    )
    assert first_done.status_code == 200, first_done.text

    response = await _decide_over_http(
        async_client,
        "lote_admin",
        decision="APPROVE",
        items=[("lesson", second.id), ("lesson", first.id)],
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "lesson_not_pending"
    log = await _log_of(db_session, second.id)
    assert log.status == "SUBMITTED"
    assert await _execution_count(db_session) == 1


async def test_joint_lesson_approval_credits_the_present_class_only(db_session, async_client):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="jointa_admin", clerk_org_id="jointa_org"
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="1301", start=PAST_START
    )
    await create_teacher_user(
        db_session,
        clerk_user_id="jointa_teacher",
        org_id=seed.organization.id,
        teacher_id=seed.assignment.teacher_id,
    )
    await db_session.commit()
    await _submit(async_client, lesson_a.id, "jointa_teacher", absent_class_ids=[class_b.id])

    response = await _decide_over_http(
        async_client, "jointa_admin", decision="APPROVE", items=[("lesson", lesson_a.id)]
    )

    assert response.status_code == 200, response.text
    assert (await _log_of(db_session, lesson_a.id)).status == "COMPLETED"
    assert (await _log_of(db_session, lesson_b.id)).status == "OCCURRENCE"
    executed_a = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed_a[seed.assignment.id].values()) == lesson_a.credit_minutes
    executed_b = await load_executed_minutes(db_session, seed.organization.id, [assignment_b.id])
    assert sum(executed_b.get(assignment_b.id, {}).values()) == 0


async def test_joint_substitution_approval_completes_present_and_cancels_absent(
    db_session, async_client
):
    seed, class_b, lesson_a, teacher, assignments, blocks = await _joint_substitution(
        db_session, prefix="jsub"
    )
    block_a, block_b = blocks[seed.class_.id], blocks[class_b.id]
    await record_operational_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=teacher.organization_membership_id,
        operational_block_id=block_a.id,
        payload=schemas.LessonLogCreate(
            status=models.LessonLogStatus.COMPLETED,
            summary="Inglês dado.",
            notes=None,
            absent_class_ids=[class_b.id],
        ),
        now_utc=lesson_a.ends_at,
        requires_approval=True,
    )
    await db_session.commit()
    listed = await async_client.get("/api/v1/lesson-approvals/", headers=_headers("jsub_admin"))
    assert listed.status_code == 200, listed.text
    [pending] = listed.json()
    assert pending["kind"] == "operational_block"
    assert pending["id"] == block_a.id
    assert pending["class_names"] == [seed.class_.name]

    response = await _decide_over_http(
        async_client, "jsub_admin", decision="APPROVE", items=[("operational_block", block_a.id)]
    )

    assert response.status_code == 200, response.text
    await db_session.refresh(block_a)
    await db_session.refresh(block_b)
    assert block_a.execution_status == models.OperationalBlockExecutionStatus.COMPLETED
    assert block_b.status == models.OperationalBlockStatus.CANCELLED
    log = await db_session.scalar(
        select(models.LessonLog).where(models.LessonLog.operational_block_id == block_a.id)
    )
    assert log.status == models.LessonLogStatus.COMPLETED
    assert log.reviewed_by_membership_id == seed.membership.id
    executed = await load_executed_minutes(
        db_session,
        seed.organization.id,
        [assignments[seed.class_.id].id, assignments[class_b.id].id],
    )
    assert sum(executed[assignments[seed.class_.id].id].values()) == lesson_a.credit_minutes
    assert sum(executed.get(assignments[class_b.id].id, {}).values()) == 0


async def test_decision_on_another_organization_is_not_found_and_writes_nothing(
    db_session, async_client
):
    await _seed_school(db_session, prefix="tenant_a")
    seed_b, version_b = await _seed_school(db_session, prefix="tenant_b")
    foreign = await _add_past_lesson(db_session, seed_b, version_b, key="1401")
    await _submit(async_client, foreign.id, "tenant_b_teacher")

    response = await _decide_over_http(
        async_client, "tenant_a_admin", decision="APPROVE", items=[("lesson", foreign.id)]
    )

    assert response.status_code == 404, response.text
    assert (await _log_of(db_session, foreign.id)).status == "SUBMITTED"
    assert await _execution_count(db_session) == 0


async def test_teacher_cannot_list_or_decide_lesson_approvals(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="perm")
    lesson = await _add_past_lesson(db_session, seed, version, key="1501")
    await _submit(async_client, lesson.id, "perm_teacher")

    listed = await async_client.get("/api/v1/lesson-approvals/", headers=_headers("perm_teacher"))
    decided = await _decide_over_http(
        async_client, "perm_teacher", decision="APPROVE", items=[("lesson", lesson.id)]
    )

    assert listed.status_code == 403, listed.text
    assert decided.status_code == 403, decided.text
    assert (await _log_of(db_session, lesson.id)).status == "SUBMITTED"


async def test_rejection_without_a_reason_is_refused(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="motivo")
    lesson = await _add_past_lesson(db_session, seed, version, key="1601")
    await _submit(async_client, lesson.id, "motivo_teacher")

    for reason in (None, "   "):
        response = await _decide_over_http(
            async_client,
            "motivo_admin",
            decision="REJECT",
            items=[("lesson", lesson.id)],
            reason=reason,
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "rejection_reason_required"
    assert (await _log_of(db_session, lesson.id)).status == "SUBMITTED"


async def test_pending_list_shows_the_submitted_lesson_in_school_time(db_session, async_client):
    seed, version = await _seed_school(db_session, prefix="lista")
    lesson = await _add_past_lesson(db_session, seed, version, key="1701")
    await _submit(async_client, lesson.id, "lista_teacher")

    response = await async_client.get("/api/v1/lesson-approvals/", headers=_headers("lista_admin"))

    assert response.status_code == 200, response.text
    [item] = response.json()
    local_start = PAST_START.astimezone(ZoneInfo(seed.year.timezone))
    assert item["kind"] == "lesson"
    assert item["id"] == lesson.id
    assert item["start_time"] == local_start.strftime("%H:%M")
    assert item["class_names"] == [seed.class_.name]
    assert item["subject_name"] == seed.subject.name
    assert item["teacher_id"] == seed.assignment.teacher_id


async def test_generation_waits_while_a_lesson_awaits_approval(db_session):
    seed, version = await _seed_school(db_session, prefix="gate")
    lesson = await _add_past_lesson(db_session, seed, version, key="1801")
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Por rever.",
        notes=None,
        now_utc=lesson.ends_at,
        requires_approval=True,
    )
    await db_session.commit()

    status = await scheduler_status(db_session, seed.organization.id, now_utc=NOW)
    assert status["eligibility"]["blocker"] == "PENDING_REVIEWS"
    with pytest.raises(GenerationUnavailable) as blocked:
        await enqueue_generation(
            db_session,
            seed.organization.id,
            idempotency_key="gate-pending-lesson",
            requested_by_membership_id=seed.membership.id,
            now_utc=NOW,
        )
    assert blocked.value.code == "pending_reviews"

    await lesson_approval_service.decide(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        request=schemas.LessonApprovalDecisionRequest(
            decision="APPROVE",
            items=[schemas.LessonApprovalItemRef(kind="lesson", id=lesson.id)],
        ),
        now_utc=NOW,
    )
    await db_session.commit()

    cleared = await scheduler_status(db_session, seed.organization.id, now_utc=NOW)
    assert cleared["eligibility"]["blocker"] is None
    assert cleared["eligibility"]["can_generate"] is True


async def test_generation_waits_while_an_absence_has_no_decision(db_session):
    seed, version = await _seed_school(db_session, prefix="falta")
    lesson = await _add_past_lesson(db_session, seed, version, key="1901")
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

    with pytest.raises(GenerationUnavailable) as blocked:
        await enqueue_generation(
            db_session,
            seed.organization.id,
            idempotency_key="gate-pending-absence",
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
            status=models.LessonOccurrenceStatus.GIVEN,
            version=item["version"],
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    await db_session.commit()

    cleared = await scheduler_status(db_session, seed.organization.id, now_utc=NOW)
    assert cleared["eligibility"]["blocker"] is None


async def test_grid_change_waits_while_a_lesson_awaits_approval(db_session):
    seed, version = await _seed_school(db_session, prefix="grade")
    lesson = await _add_past_lesson(db_session, seed, version, key="2001")
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Por rever.",
        notes=None,
        now_utc=lesson.ends_at,
        requires_approval=True,
    )
    pending_grid = models.GridVersion(
        organization_id=seed.organization.id,
        effective_date=date(2026, 11, 2),
        state=models.GridVersionState.PENDING,
    )
    db_session.add(pending_grid)
    await db_session.commit()

    with pytest.raises(GenerationUnavailable) as blocked:
        await enqueue_grid_change(
            db_session,
            seed.organization.id,
            grid_version_id=pending_grid.id,
            idempotency_key="grid-pending-review",
            requested_by_membership_id=seed.membership.id,
            now_utc=NOW,
        )
    assert blocked.value.code == "pending_reviews"


async def test_a_lesson_given_after_a_reverted_absence_is_approved_and_counts_once(
    db_session, async_client
):
    seed, version = await _seed_school(db_session, prefix="revaprov")
    lesson = await _add_past_lesson(db_session, seed, version, key="2101")
    admin = _headers("revaprov_admin")
    teacher = _headers("revaprov_teacher")

    reported = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson.id}/log",
        json={"status": "OCCURRENCE", "summary": "Falta comunicada.", "notes": None},
        headers=teacher,
    )
    assert reported.status_code == 200, reported.text
    listed = await async_client.get("/api/v1/occurrences/", headers=admin)
    assert listed.status_code == 200, listed.text
    [occurrence] = listed.json()["items"]
    decided = await async_client.patch(
        f"/api/v1/occurrences/{occurrence['id']}",
        json={"status": "GAP", "version": occurrence["version"]},
        headers=admin,
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["operational_state"] == "DECIDED_GAP"
    await db_session.commit()
    debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(debt.values()) == lesson.credit_minutes

    cancelled = await async_client.post(
        f"/api/v1/occurrences/{occurrence['id']}/cancel",
        json={"version": decided.json()["version"], "cancel_completed_substitute_log": False},
        headers=admin,
    )
    assert cancelled.status_code == 200, cancelled.text
    reverted = await _log_of(db_session, lesson.id)
    assert reverted.status == "REVOKED"
    assert reverted.revoked_by_membership_id == seed.membership.id
    assert reverted.revoked_at is not None
    assert reverted.revoked_reason == "ADMINISTRATIVE_REVERSAL"
    revoked_at = reverted.revoked_at
    debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(debt.values()) == 0

    submitted = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson.id}/log",
        json={"status": "COMPLETED", "summary": "Aula dada.", "notes": None},
        headers=teacher,
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "SUBMITTED"
    assert submitted.json()["credited_minutes"] == 0

    approved = await _decide_over_http(
        async_client, "revaprov_admin", decision="APPROVE", items=[("lesson", lesson.id)]
    )

    assert approved.status_code == 200, approved.text
    assert approved.json() == {"decided": 1}
    log = await _log_of(db_session, lesson.id)
    assert log.status == "COMPLETED"
    assert log.decision is None
    assert log.decided_at is None
    assert log.decided_by_membership_id is None
    assert log.revoked_by_membership_id == seed.membership.id
    assert log.revoked_at == revoked_at
    assert log.revoked_reason == "ADMINISTRATIVE_REVERSAL"
    assert log.reviewed_by_membership_id == seed.membership.id
    assert log.logged_by_membership_id == await _teacher_membership_id(db_session, seed)
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == lesson.credit_minutes
    assert await _execution_count(db_session) == 1
    debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(debt.values()) == 0

    again = await _decide_over_http(
        async_client, "revaprov_admin", decision="APPROVE", items=[("lesson", lesson.id)]
    )
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "lesson_not_pending"
    assert await _execution_count(db_session) == 1


async def test_an_existing_submitted_row_with_a_reverted_decision_can_be_approved(
    db_session, async_client
):
    seed, version = await _seed_school(db_session, prefix="presasub")
    lesson = await _add_past_lesson(db_session, seed, version, key="2201")
    teacher_membership_id = await _teacher_membership_id(db_session, seed)
    revoked_at = lesson.ends_at + timedelta(minutes=30)
    logged_at = lesson.ends_at + timedelta(hours=1)
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            status="SUBMITTED",
            decision="GAP",
            decided_at=lesson.ends_at,
            decided_by_membership_id=seed.membership.id,
            revoked_at=revoked_at,
            revoked_by_membership_id=seed.membership.id,
            revoked_reason="Reversão administrativa",
            summary="Aula dada.",
            notes=None,
            revision=4,
            logged_by_membership_id=teacher_membership_id,
            logged_at=logged_at,
            created_at=lesson.ends_at,
            updated_at=logged_at,
        )
    )
    await db_session.commit()

    approved = await _decide_over_http(
        async_client, "presasub_admin", decision="APPROVE", items=[("lesson", lesson.id)]
    )

    assert approved.status_code == 200, approved.text
    log = await _log_of(db_session, lesson.id)
    assert log.status == "COMPLETED"
    assert log.decision is None
    assert log.decided_at is None
    assert log.decided_by_membership_id is None
    assert log.revoked_at == revoked_at
    assert log.revoked_by_membership_id == seed.membership.id
    assert log.revoked_reason == "Reversão administrativa"
    assert log.reviewed_by_membership_id == seed.membership.id
    assert log.logged_by_membership_id == teacher_membership_id
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == lesson.credit_minutes
    assert await _execution_count(db_session) == 1


async def test_an_existing_rejected_row_with_a_reverted_decision_can_be_resubmitted_and_approved(
    db_session, async_client
):
    seed, version = await _seed_school(db_session, prefix="presarej")
    lesson = await _add_past_lesson(db_session, seed, version, key="2301")
    teacher_membership_id = await _teacher_membership_id(db_session, seed)
    revoked_at = lesson.ends_at + timedelta(minutes=30)
    logged_at = lesson.ends_at + timedelta(hours=1)
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            status="REJECTED",
            decision="GAP",
            decided_at=lesson.ends_at,
            decided_by_membership_id=seed.membership.id,
            revoked_at=revoked_at,
            revoked_by_membership_id=seed.membership.id,
            revoked_reason="Reversão administrativa",
            summary="Aula dada.",
            notes=None,
            revision=5,
            logged_by_membership_id=teacher_membership_id,
            logged_at=logged_at,
            rejection_reason="Falta o sumário.",
            reviewed_at=logged_at,
            reviewed_by_membership_id=seed.membership.id,
            created_at=lesson.ends_at,
            updated_at=logged_at,
        )
    )
    await db_session.commit()

    submitted = await async_client.put(
        f"/api/v1/schedule/lessons/{lesson.id}/log",
        json={"status": "COMPLETED", "summary": "Sumário completo.", "notes": None},
        headers=_headers("presarej_teacher"),
    )

    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "SUBMITTED"
    resubmitted = await _log_of(db_session, lesson.id)
    assert resubmitted.status == "SUBMITTED"
    assert resubmitted.decision is None
    assert resubmitted.decided_at is None
    assert resubmitted.decided_by_membership_id is None
    assert resubmitted.revoked_by_membership_id == seed.membership.id
    assert resubmitted.revoked_at == revoked_at
    assert resubmitted.revoked_reason == "Reversão administrativa"

    approved = await _decide_over_http(
        async_client, "presarej_admin", decision="APPROVE", items=[("lesson", lesson.id)]
    )

    assert approved.status_code == 200, approved.text
    log = await _log_of(db_session, lesson.id)
    assert log.status == "COMPLETED"
    assert log.revoked_by_membership_id == seed.membership.id
    assert log.revoked_reason == "Reversão administrativa"
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed[seed.assignment.id].values()) == lesson.credit_minutes
    assert await _execution_count(db_session) == 1
