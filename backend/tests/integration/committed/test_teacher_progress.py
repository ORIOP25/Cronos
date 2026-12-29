"""Teacher progress over the v1 execution ledger and open debt."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app import models
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.operations import record_lesson_log
from app.services.teacher_service import get_teacher_progress
from tests._support.occurrences_v1 import _decide, _lessons, _occurrence, _school
from tests._support.scheduler_v1 import seed_generatable_school, seed_published_baseline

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


async def test_teacher_progress_keeps_the_legacy_ledger_for_classes_without_v1_assignments(
    db_session,
):
    seed = await seed_generatable_school(db_session)
    teacher_id = seed.assignment.teacher_id
    organization_id = seed.organization.id
    legacy_class = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=organization_id,
    )
    db_session.add(legacy_class)
    await db_session.flush()
    legacy_link = models.ClassSubjectLink(
        organization_id=organization_id,
        class_id=legacy_class.id,
        subject_id=seed.subject.id,
        grade_level=legacy_class.grade_level,
        teacher_id=teacher_id,
    )
    db_session.add(legacy_link)
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=organization_id,
            class_subject_link_id=legacy_link.id,
            module_id=seed.module.id,
        )
    )
    db_session.add_all(
        [
            models.ProgressLedgerEntry(
                organization_id=organization_id,
                source_type="MANUAL_ADJUSTMENT",
                source_id=seed.class_.id,
                class_id=seed.class_.id,
                module_id=seed.module.id,
                completed_minutes_delta=600,
                debt_minutes_delta=120,
                idempotency_key="teacher-progress-v1-class-legacy",
            ),
            models.ProgressLedgerEntry(
                organization_id=organization_id,
                source_type="MANUAL_ADJUSTMENT",
                source_id=legacy_class.id,
                class_id=legacy_class.id,
                module_id=seed.module.id,
                completed_minutes_delta=30,
                debt_minutes_delta=20,
                idempotency_key="teacher-progress-legacy-class",
            ),
        ]
    )
    await db_session.commit()

    result = await get_teacher_progress(db_session, teacher_id, organization_id)

    assert [row["class_name"] for row in result] == ["A", "B"]
    v1_module = result[0]["subjects"][0]["modules"][0]
    assert (v1_module["hours_completed"], v1_module["hours_debt"]) == (0, 0)
    legacy_module = result[1]["subjects"][0]["modules"][0]
    assert legacy_module["hours_completed"] == 0.5
    assert legacy_module["hours_debt"] == round(20 / 60, 1)
