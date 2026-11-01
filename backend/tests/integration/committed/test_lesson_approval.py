"""Per-lesson approval: teacher submission, administrator decisions and the generation gate.

Rules and scenario IDs (R01-R14) come from LESSON_APPROVAL_TECH_SPEC.md. The
teacher acts over HTTP as a teacher-only member; the administrator is the seed
admin. Lessons are past lessons of the active version, so they are finished.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from joint_lesson_support import add_joint_lesson, add_joint_subject, seed_joint_pair
from sqlalchemy import func, select

from app import models, schemas
from app.scheduler.infrastructure import occurrences as occurrences_v1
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
from app.scheduler.infrastructure.progress import load_executed_minutes
from app.scheduler.infrastructure.snapshot import load_version_lessons, split_version_history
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
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == lesson_id)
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


async def _joint_substitution(db_session, *, prefix: str):
    """A joint lesson whose two classes are covered by one joint substitute subject."""
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id=f"{prefix}_admin", clerk_org_id=f"{prefix}_org"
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
