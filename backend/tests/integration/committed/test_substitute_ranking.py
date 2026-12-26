"""Substitute ranking and same-subject rules (Phase 5 S3)."""

from __future__ import annotations

import pytest
from joint_lesson_support import (
    MOMENT,
    add_joint_lesson,
    seed_joint_pair,
)
from sqlalchemy import select
from test_module_teacher_change import (
    _log_lesson,
    _slot_lesson_in,
    _teacher,
    _third_module,
    _two_module_school,
)
from test_module_teachers import _assignment_id, _link_id, _select, _sync

from app import models, schemas
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebt,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerVersionUnplacedV1,
)
from app.scheduler.infrastructure.operations import (
    record_lesson_log,
    record_operational_lesson_log,
)
from app.scheduler.infrastructure.progress import load_executed_minutes, load_open_debt
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql


async def test_r14_the_other_teacher_of_the_same_subject_is_accepted_and_given_the_credit(
    db_session,
):
    """F5-R14: B gives M3 of the same subject; the missed M1 of A stays in debt."""
    seed, _second = await _two_module_school(db_session)
    other = await _teacher(db_session, seed)
    link = await _link_id(db_session, seed)
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson, minutes = await _slot_lesson_in(db_session, seed, version, seed.module.id, key="m1")
    third = await _third_module(db_session, seed, minutes=minutes)
    await _select(db_session, seed, link, third.id, teacher_id=other.id)
    await _sync(db_session, seed)
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == lesson.id)
    )

    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, log.id
    )
    candidate = next(row for row in diagnostics["candidates"] if row["teacher_id"] == other.id)
    assert candidate["eligible"] is True, candidate["exclusions"]

    decided = await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        log.id,
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.SUBSTITUTED,
            version=log.revision,
            substitute_teacher_id=other.id,
            substitute_subject_id=seed.subject.id,
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    await db_session.commit()
    await record_operational_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        operational_block_id=decided["substitute_block_id"],
        payload=schemas.LessonLogCreate(
            status=models.LessonLogStatus.COMPLETED,
            summary="Módulo do substituto dado.",
            notes=None,
        ),
        now_utc=lesson.ends_at,
    )
    await db_session.commit()

    other_assignment = await _assignment_id(db_session, seed, other.id)
    executed = await load_executed_minutes(db_session, seed.organization.id, [other_assignment])
    assert executed[other_assignment] == {third.id: minutes}
    open_debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(open_debt.values()) == minutes


async def test_r41_a_joint_substitute_needs_own_modules_in_every_class(db_session):
    """F5-R41: B with own modules in only class A is excluded; C with both is eligible."""
    seed, class_b, assignment_b, group = await seed_joint_pair(
        db_session, clerk_user_id="joint_rank", clerk_org_id="joint_rank_org"
    )
    third = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Módulo B",
        required_minutes=100,
        order=1,
    )
    fourth = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Módulo C",
        required_minutes=100,
        order=2,
    )
    db_session.add_all((third, fourth))
    await db_session.flush()
    teacher_b = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name="Prof. B",
        subject_ids=[seed.subject.id],
    )
    teacher_c = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name="Prof. C",
        subject_ids=[seed.subject.id],
    )
    link_a = await _link_id(db_session, seed)
    link_b = await _link_id(db_session, seed, class_b.id)
    await _select(db_session, seed, link_a, third.id, teacher_id=teacher_b.id)
    await _select(db_session, seed, link_b, third.id)
    await _select(db_session, seed, link_a, fourth.id, teacher_id=teacher_c.id)
    await _select(db_session, seed, link_b, fourth.id, teacher_id=teacher_c.id)
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            [
                {
                    "organization_id": seed.organization.id,
                    "group_id": group.id,
                    "module_id": third.id,
                },
                {
                    "organization_id": seed.organization.id,
                    "group_id": group.id,
                    "module_id": fourth.id,
                },
            ]
        )
    )
    await _sync(db_session, seed)
    # B is assigned to class B too, but owns no module there.
    db_session.add(
        CurricularAssignment(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            class_id=class_b.id,
            subject_id=seed.subject.id,
            teacher_id=teacher_b.id,
        )
    )
    await db_session.flush()
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, _lesson_b = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="r41"
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson_a.id,
        status="OCCURRENCE",
        summary="Falta conjunta.",
        notes=None,
        now_utc=MOMENT,
    )
    await db_session.commit()
    item = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"][0]

    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, item["id"]
    )

    by_teacher = {
        row["teacher_id"]: row
        for row in diagnostics["candidates"]
        if row["subject_id"] == seed.subject.id
    }
    codes_b = {row["code"] for row in by_teacher[teacher_b.id]["exclusions"]}
    assert by_teacher[teacher_b.id]["eligible"] is False
    assert codes_b and "same_subject" not in codes_b
    assert by_teacher[teacher_c.id]["eligible"] is True, by_teacher[teacher_c.id]["exclusions"]


async def test_r40_a_substitute_that_would_break_the_block_limit_is_excluded(db_session):
    """F5-R40: three lessons in a row on the substitute subject break block_max 2."""
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="rank_blocks",
        clerk_org_id="rank_blocks_org",
        module_minutes=1500,
    )
    subject = models.Subject(
        name="Blocos",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
        block_max=2,
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject.id,
        name="Bloco",
        required_minutes=1500,
        order=1,
    )
    db_session.add(module)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name="Prof. Blocos",
        subject_ids=[subject.id],
    )
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    db_session.add(assignment)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment.id,
            module_id=module.id,
            sequence=1,
            required_minutes=1500,
        )
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    date = seed.year.start_date
    planned_start, planned_end = lesson_interval(date, 11, 60)
    planned = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="planned",
        school_date=date,
        start=planned_start,
        end=planned_end,
        credit_minutes=60,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=planned.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    for hour, key in ((9, "b1"), (10, "b2")):
        start, end = lesson_interval(date, hour, 60)
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=key,
            school_date=date,
            start=start,
            end=end,
            credit_minutes=60,
            assignment_id=assignment.id,
        )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=planned.id,
        status="OCCURRENCE",
        summary="Falta.",
        notes=None,
        now_utc=planned.ends_at,
    )
    await db_session.commit()
    item = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"][0]

    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, item["id"]
    )

    candidate = next(row for row in diagnostics["candidates"] if row["teacher_id"] == teacher.id)
    assert candidate["eligible"] is False
    assert candidate["exclusions"] == [
        {
            "code": "block_limit",
            "message": (
                "A disciplina do substituto passaria o limite de tempos seguidos ou por dia "
                "desta turma."
            ),
            "setup": "assignment",
        }
    ]


async def _candidate_assignment(
    db_session, seed, *, name: str, subject_name: str, minutes: int = 1500
):
    subject = models.Subject(
        name=subject_name,
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject.id,
        name=f"Módulo {subject_name}",
        required_minutes=minutes,
        order=1,
    )
    db_session.add(module)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name=name,
        subject_ids=[subject.id],
    )
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    db_session.add(assignment)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment.id,
            module_id=module.id,
            sequence=1,
            required_minutes=minutes,
        )
    )
    await db_session.flush()
    return subject, module, teacher, assignment


async def _occurrence_item(db_session, seed, version):
    lesson, _minutes = await _slot_lesson_in(
        db_session, seed, version, seed.module.id, key="target"
    )
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    await db_session.commit()
    return next(
        row
        for row in (await occurrences_v1.list_occurrences(db_session, seed.organization.id))[
            "items"
        ]
        if row["lesson_db_id"] == lesson.id
    )


async def test_candidates_with_more_open_debt_come_first(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="rank_debt",
        clerk_org_id="rank_debt_org",
        module_minutes=1500,
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    _ana_subject, _ana_module, ana_teacher, _ana_assignment = await _candidate_assignment(
        db_session, seed, name="Ana", subject_name="Alfa"
    )
    _ze_subject, _ze_module, ze_teacher, ze_assignment = await _candidate_assignment(
        db_session, seed, name="Zé", subject_name="Zeta"
    )
    db_session.add(
        CurricularDebt(
            organization_id=seed.organization.id,
            assignment_id=ze_assignment.id,
            origin="rank-debt:1",
            origin_revision=1,
            origin_date=seed.year.start_date,
            created_minutes=120,
            author_membership_id=seed.membership.id,
            reason="Dívida de teste",
            recorded_at=MOMENT,
        )
    )
    item = await _occurrence_item(db_session, seed, version)

    recommendations = await occurrences_v1.get_substitute_recommendations(
        db_session, seed.organization.id, item["id"]
    )

    assert [row["teacher_id"] for row in recommendations] == [ze_teacher.id, ana_teacher.id]
    assert [row["rank"] for row in recommendations] == [1, 2]
    assert recommendations[0]["justification"] == (
        "Faltam 2 h desta disciplina à turma. Não tem aulas neste dia."
    )
    assert recommendations[1]["justification"] == (
        "Esta disciplina não tem horas em falta. Não tem aulas neste dia."
    )
    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, item["id"]
    )
    assert [row["teacher_id"] for row in diagnostics["candidates"]] == [
        ze_teacher.id,
        ana_teacher.id,
    ]


async def test_candidates_with_more_unplaced_minutes_come_first(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="rank_unplaced",
        clerk_org_id="rank_unplaced_org",
        module_minutes=1500,
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    _ana_subject, _ana_module, ana_teacher, _ana_assignment = await _candidate_assignment(
        db_session, seed, name="Ana", subject_name="Alfa"
    )
    _ze_subject, ze_module, ze_teacher, ze_assignment = await _candidate_assignment(
        db_session, seed, name="Zé", subject_name="Zeta"
    )
    db_session.add(
        SchedulerVersionUnplacedV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            version_id=version.id,
            assignment_id=ze_assignment.id,
            teaching_unit_key="rank-unit:1",
            module_id=ze_module.id,
            unplaced_minutes=90,
            cause_code="INSUFFICIENT_TIME",
        )
    )
    item = await _occurrence_item(db_session, seed, version)

    recommendations = await occurrences_v1.get_substitute_recommendations(
        db_session, seed.organization.id, item["id"]
    )

    assert [row["teacher_id"] for row in recommendations] == [ze_teacher.id, ana_teacher.id]
    assert recommendations[0]["justification"] == (
        "Faltam 1,5 h desta disciplina à turma. Não tem aulas neste dia."
    )
    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, item["id"]
    )
    assert [row["teacher_id"] for row in diagnostics["candidates"]] == [
        ze_teacher.id,
        ana_teacher.id,
    ]
