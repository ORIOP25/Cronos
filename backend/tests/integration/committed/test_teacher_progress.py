"""Teacher progress over the v1 execution ledger and open debt."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app import models
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.operations import record_lesson_log
from app.services.teacher_service import get_teacher_progress
from tests._support.occurrences_v1 import _decide, _lessons, _occurrence, _school
from tests._support.scheduler_v1 import seed_published_baseline

pytestmark = pytest.mark.postgresql


async def test_teacher_progress_reads_v1_execution_and_open_debt(db_session, monkeypatch):
    seed = await _school(db_session, suffix="_teacher_progress")
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    lessons_rows = await _lessons(db_session, seed)
    missed, completed = lessons_rows[:2]
    await _occurrence(db_session, seed, missed)
    pending = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"][0]
    before = await get_teacher_progress(
        db_session, seed.assignment.teacher_id, seed.organization.id
    )
    assert before[0]["subjects"][0]["modules"][0]["hours_debt"] == 0
    await _decide(db_session, seed, pending, models.LessonOccurrenceStatus.GAP, now=missed.ends_at)
    gap = await get_teacher_progress(db_session, seed.assignment.teacher_id, seed.organization.id)
    assert gap[0]["subjects"][0]["modules"][0]["hours_debt"] == round(missed.credit_minutes / 60, 1)
    assert gap[0]["subjects"][0]["completed_hours"] == 0
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=completed.id,
        status="COMPLETED",
        summary="Aula concluída.",
        notes=None,
        now_utc=completed.ends_at + timedelta(minutes=1),
        planning_relevant=True,
    )
    await db_session.commit()
    result = await get_teacher_progress(
        db_session, seed.assignment.teacher_id, seed.organization.id
    )
    module = result[0]["subjects"][0]["modules"][0]
    assert module["hours_completed"] == round(completed.credit_minutes / 60, 1)
    # Completing the remaining minutes also settles the open claim in this assignment.
    assert module["hours_debt"] == 0
    assert (await occurrences_v1.get_debts(db_session, seed.organization.id))[
        "total_hours_owed"
    ] == 0
    assert result[0]["subjects"][0]["completed_hours"] == round(completed.credit_minutes / 60, 1)
    assert (
        await get_teacher_progress(
            db_session, seed.assignment.teacher_id, seed.organization.id + 100000
        )
        == []
    )
