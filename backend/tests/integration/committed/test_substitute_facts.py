"""Substitute facts read once for every candidate (Phase 5 S2)."""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, select

from app import models, schemas
from app.scheduler.domain.substitution import class_grid_building
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure import operations
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import record_lesson_log
from app.scheduler.infrastructure.substitute_facts import (
    load_lesson_facts,
    load_school_facts,
)
from tests._support.db_fixtures import TestingSessionLocal, create_teacher_profile
from tests._support.scheduler_v1 import (
    MOMENT,
    V1Seed,
    add_lesson,
    seed_generatable_school,
    seed_published_baseline,
)

pytestmark = pytest.mark.postgresql


async def _lessons(db_session, seed: V1Seed) -> list[SchedulerLessonV1]:
    return list(
        (
            await db_session.scalars(
                select(SchedulerLessonV1)
                .where(SchedulerLessonV1.organization_id == seed.organization.id)
                .order_by(SchedulerLessonV1.school_date, SchedulerLessonV1.id)
            )
        ).all()
    )


async def _candidate(
    db_session,
    seed: V1Seed,
    index: int,
    *,
    label: str = "",
    class_id: int | None = None,
) -> tuple[models.Subject, models.Module, models.Teacher, CurricularAssignment]:
    subject = models.Subject(
        name=f"Cand {index} {label}",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject.id,
        name=f"Mod {index}",
        required_minutes=100,
        order=1,
    )
    db_session.add(module)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name=f"Prof {index} {label}"
    )
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_id or seed.class_.id,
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
            required_minutes=100,
        )
    )
    await db_session.flush()
    return subject, module, teacher, assignment


async def _school_with_candidates(
    db_session, suffix: str, count: int, *, rich: bool
) -> tuple[V1Seed, SchedulerLessonV1, dict, list]:
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"subfacts_{suffix}",
        clerk_org_id=f"subfacts_org_{suffix}",
    )
    await db_session.commit()
    version = await seed_published_baseline(db_session, seed)
    lesson = (await _lessons(db_session, seed))[0]
    candidates = [await _candidate(db_session, seed, index, label=suffix) for index in range(count)]
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    await db_session.commit()
    if rich:
        first_subject, first_module, first_teacher, first_assignment = candidates[0]
        db_session.add(
            models.SchoolRule(
                organization_id=seed.organization.id,
                kind="MAX_SIMULTANEOUS",
                strength="HARD",
                target_count=1,
                params={"max_teachers": 1},
                targets=[
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id, subject_id=first_subject.id
                    )
                ],
            )
        )
        db_session.add(
            models.SchoolRule(
                organization_id=seed.organization.id,
                kind="NO_LESSONS",
                strength="HARD",
                target_count=2,
                params={},
                dates=[lesson.school_date],
                targets=[
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id, subject_id=first_subject.id
                    ),
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id, module_id=first_module.id
                    ),
                ],
            )
        )
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"earlier-{suffix}",
            school_date=lesson.school_date,
            start=lesson.starts_at - timedelta(minutes=60),
            end=lesson.starts_at - timedelta(minutes=10),
            credit_minutes=50,
            assignment_id=first_assignment.id,
            room_id=seed.room.id,
        )
        source_lesson = await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"source-{suffix}",
            school_date=lesson.school_date + timedelta(days=7),
            start=lesson.starts_at + timedelta(days=7),
            end=lesson.ends_at + timedelta(days=7),
            credit_minutes=50,
            assignment_id=first_assignment.id,
            room_id=seed.room.id,
        )
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=source_lesson.id,
                module_id=first_module.id,
                offset_minutes=0,
                minutes=50,
            )
        )
        await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=source_lesson.id,
            status="OCCURRENCE",
            summary="Falta da origem.",
            notes=None,
            now_utc=MOMENT,
            planning_relevant=True,
        )
        await db_session.flush()
        source_log_id = await db_session.scalar(
            select(SchedulerLessonLogV1.id).where(
                SchedulerLessonLogV1.organization_id == seed.organization.id,
                SchedulerLessonLogV1.lesson_id == source_lesson.id,
            )
        )
        page = await occurrences_v1.list_occurrences(db_session, seed.organization.id)
        item = next(row for row in page["items"] if row["lesson_db_id"] == lesson.id)
        db_session.add(
            models.OperationalScheduleBlock(
                organization_id=seed.organization.id,
                origin_kind=models.OperationalBlockOrigin.V1,
                source_occurrence_revision=1,
                source_v1_lesson_log_id=source_log_id,
                substitute_curricular_assignment_id=first_assignment.id,
                date=lesson.school_date,
                timeslot_id=item["timeslot_id"],
                room_id=None,
                class_id=seed.class_.id,
                teacher_id=first_teacher.id,
                subject_id=first_subject.id,
                status=models.OperationalBlockStatus.ACTIVE,
                execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
                created_by_membership_id=seed.membership.id,
            )
        )
    await db_session.commit()
    page = await occurrences_v1.list_occurrences(db_session, seed.organization.id)
    item = next(row for row in page["items"] if row["lesson_db_id"] == lesson.id)
    return seed, lesson, item, candidates


@pytest.mark.parametrize("rich", [False, True])
async def test_f5_r23_substitute_diagnostics_uses_the_same_number_of_statements(db_session, rich):
    counts: dict[int, int] = {}
    for count in (7, 14):
        suffix = f"{'rich' if rich else 'plain'}_{count}"
        seed, _lesson, item, candidates = await _school_with_candidates(
            db_session, suffix, count, rich=rich
        )
        assert len(candidates) == count
        statements: list[str] = []

        def record(_conn, _cursor, statement, _params, _context, _many, sink=statements) -> None:
            sink.append(statement)

        async with TestingSessionLocal() as session:
            engine = session.get_bind()
            event.listen(engine, "before_cursor_execute", record)
            try:
                diagnostics = await occurrences_v1.get_substitute_diagnostics(
                    session, seed.organization.id, item["id"]
                )
            finally:
                event.remove(engine, "before_cursor_execute", record)
        assert len(diagnostics["candidates"]) == count
        if rich:
            assert any(
                exclusion["code"] == "school_rule"
                for candidate in diagnostics["candidates"]
                for exclusion in candidate["exclusions"]
            )
        counts[count] = len(statements)
    assert counts[7] == counts[14]


async def test_reading_one_absence_does_not_read_the_others(db_session):
    """The statements of one absence stay the same when the school has more of them."""
    seed, _lesson, item, _candidates = await _school_with_candidates(
        db_session, "others", 1, rich=False
    )

    async def statements_for_one() -> int:
        statements: list[str] = []

        def record(_conn, _cursor, statement, *_rest) -> None:
            statements.append(statement)

        async with TestingSessionLocal() as session:
            engine = session.get_bind()
            event.listen(engine, "before_cursor_execute", record)
            try:
                found = await occurrences_v1.get_occurrence(
                    session, seed.organization.id, item["id"]
                )
            finally:
                event.remove(engine, "before_cursor_execute", record)
        assert found["id"] == item["id"]
        return len(statements)

    before = await statements_for_one()
    for lesson in (await _lessons(db_session, seed))[1:]:
        await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=lesson.id,
            status="OCCURRENCE",
            summary=None,
            notes=None,
            now_utc=MOMENT,
        )
    await db_session.commit()
    listed = await occurrences_v1.list_occurrences(db_session, seed.organization.id)
    assert listed["total"] == 2

    assert await statements_for_one() == before


async def test_substitute_facts_refresh_after_a_substitution_in_another_class(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="subfacts_refresh",
        clerk_org_id="subfacts_refresh_org",
    )
    await db_session.commit()
    version = await seed_published_baseline(db_session, seed)
    lesson = (await _lessons(db_session, seed))[0]
    subject = models.Subject(
        name="Substituto Refresh",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject.id,
        name="Mod Refresh",
        required_minutes=100,
        order=1,
    )
    db_session.add(module)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Refresh"
    )
    assignment_a = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    class_b = models.Class(
        name="B Refresh",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    db_session.add_all((assignment_a, class_b))
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment_a.id,
            module_id=module.id,
            sequence=1,
            required_minutes=100,
        )
    )
    subject_b = models.Subject(
        name="Planeada B",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(subject_b)
    await db_session.flush()
    module_b = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject_b.id,
        name="Mod B",
        required_minutes=100,
        order=1,
    )
    db_session.add(module_b)
    await db_session.flush()
    teacher_b = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Planeado B"
    )
    assignment_b = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_b.id,
        subject_id=subject_b.id,
        teacher_id=teacher_b.id,
    )
    substitute_b = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_b.id,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    db_session.add_all((assignment_b, substitute_b))
    await db_session.flush()
    db_session.add_all(
        (
            CurricularRequirement(
                organization_id=seed.organization.id,
                assignment_id=assignment_b.id,
                module_id=module_b.id,
                sequence=1,
                required_minutes=100,
            ),
            CurricularRequirement(
                organization_id=seed.organization.id,
                assignment_id=substitute_b.id,
                module_id=module.id,
                sequence=1,
                required_minutes=100,
            ),
        )
    )
    lesson_b = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="refresh-b-lesson",
        school_date=lesson.school_date,
        start=lesson.starts_at,
        end=lesson.ends_at,
        credit_minutes=lesson.credit_minutes,
        room_id=seed.room.id,
        assignment_id=assignment_b.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson_b.id,
            module_id=module_b.id,
            offset_minutes=0,
            minutes=lesson_b.credit_minutes,
        )
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    await db_session.commit()
    page = await occurrences_v1.list_occurrences(db_session, seed.organization.id)
    item_a = next(row for row in page["items"] if row["lesson_db_id"] == lesson.id)
    school_facts = await load_school_facts(db_session, seed.organization.id)
    context = (seed.year, version, ZoneInfo(seed.year.timezone))
    facts = await load_lesson_facts(
        db_session,
        seed.organization.id,
        context,
        school_facts,
        lesson,
        item_a,
        ((teacher.id, subject.id),),
    )
    before, _room = occurrences_v1._substitute_exclusions(facts, teacher.id, subject.id)
    assert before == []

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson_b.id,
        status="OCCURRENCE",
        summary="Falta B.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    await db_session.commit()
    page = await occurrences_v1.list_occurrences(db_session, seed.organization.id)
    item_b = next(row for row in page["items"] if row["lesson_db_id"] == lesson_b.id)
    await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        item_b["id"],
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.SUBSTITUTED,
            version=item_b["version"],
            substitute_teacher_id=teacher.id,
            substitute_subject_id=subject.id,
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=MOMENT,
    )
    await db_session.commit()

    refreshed = await load_lesson_facts(
        db_session,
        seed.organization.id,
        context,
        school_facts,
        lesson,
        item_a,
        ((teacher.id, subject.id),),
    )
    after, _room = occurrences_v1._substitute_exclusions(refreshed, teacher.id, subject.id)

    assert after
    assert "operational_conflict" in {row["code"] for row in after}


@pytest.mark.parametrize("shared", ["room", "class"])
async def test_a_substitute_conflicts_with_another_planned_substitution_on_room_or_class(
    db_session, shared
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"subfacts_conflict_{shared}",
        clerk_org_id=f"subfacts_conflict_org_{shared}",
    )
    await db_session.commit()
    version = await seed_published_baseline(db_session, seed)
    lesson = (await _lessons(db_session, seed))[0]
    cand_subject, _cand_module, cand_teacher, _cand_assignment = await _candidate(
        db_session, seed, 0, label=shared
    )
    if shared == "room":
        other_class = models.Class(
            name="B Conflito",
            size=20,
            start_year=2026,
            end_year=2029,
            grade_level=10,
            course_id=seed.course.id,
            organization_id=seed.organization.id,
        )
        db_session.add(other_class)
        await db_session.flush()
        target_class = other_class
    else:
        target_class = seed.class_
    _other_subject, other_module, _other_teacher, other_assignment = await _candidate(
        db_session, seed, 1, label=shared, class_id=target_class.id
    )
    sub_subject, _sub_module, sub_teacher, _sub_assignment = await _candidate(
        db_session, seed, 2, label=shared, class_id=target_class.id
    )
    if shared == "room":
        room_id = lesson.room_id
    else:
        other_room = models.Room(
            organization_id=seed.organization.id,
            name="Sala Outra Conflito",
            capacity=30,
            room_type_id=seed.subject.room_type_id,
            building_id=seed.room.building_id,
        )
        db_session.add(other_room)
        await db_session.flush()
        room_id = other_room.id
    other_lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=f"conflict-{shared}",
        school_date=lesson.school_date,
        start=lesson.starts_at,
        end=lesson.ends_at,
        credit_minutes=lesson.credit_minutes,
        room_id=room_id,
        assignment_id=other_assignment.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=other_lesson.id,
            module_id=other_module.id,
            offset_minutes=0,
            minutes=lesson.credit_minutes,
        )
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=other_lesson.id,
        status="OCCURRENCE",
        summary="Falta do outro bloco.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    await db_session.commit()
    page = await occurrences_v1.list_occurrences(db_session, seed.organization.id)
    item = next(row for row in page["items"] if row["lesson_db_id"] == lesson.id)
    other_item = next(row for row in page["items"] if row["lesson_db_id"] == other_lesson.id)
    await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        other_item["id"],
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.SUBSTITUTED,
            version=other_item["version"],
            substitute_teacher_id=sub_teacher.id,
            substitute_subject_id=sub_subject.id,
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=MOMENT,
    )
    await db_session.commit()
    block = await db_session.scalar(
        select(models.OperationalScheduleBlock).where(
            models.OperationalScheduleBlock.organization_id == seed.organization.id,
            models.OperationalScheduleBlock.source_v1_lesson_log_id == other_item["id"],
        )
    )
    assert block is not None
    assert block.teacher_id == sub_teacher.id
    assert block.teacher_id != cand_teacher.id
    if shared == "room":
        assert block.room_id == lesson.room_id
        assert block.class_id != seed.class_.id
    else:
        assert block.class_id == seed.class_.id
        assert block.room_id != lesson.room_id
    school_facts = await load_school_facts(db_session, seed.organization.id)
    context = (seed.year, version, ZoneInfo(seed.year.timezone))
    facts = await load_lesson_facts(
        db_session,
        seed.organization.id,
        context,
        school_facts,
        lesson,
        item,
        ((cand_teacher.id, cand_subject.id),),
    )
    exclusions, _room = occurrences_v1._substitute_exclusions(
        facts, cand_teacher.id, cand_subject.id
    )

    assert {row["code"] for row in exclusions} == {"operational_conflict"}


async def test_class_grid_building_matches_the_database_function_on_three_cases(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="subfacts_grid_building",
        clerk_org_id="subfacts_grid_building_org",
    )
    await db_session.commit()
    sede = models.SchoolBuilding(
        organization_id=seed.organization.id,
        name="Sede GB",
        code="GBS",
        has_own_grid=True,
        sort_order=1,
    )
    polo = models.SchoolBuilding(
        organization_id=seed.organization.id,
        name="Polo GB",
        code="GBP",
        has_own_grid=True,
        sort_order=2,
    )
    exterior = models.SchoolBuilding(
        organization_id=seed.organization.id,
        name="Exterior GB",
        code="GBE",
        has_own_grid=False,
        sort_order=3,
    )
    db_session.add_all((sede, polo, exterior))
    await db_session.flush()
    seed.class_.building_id = sede.id
    monday = date(2026, 9, 21)
    tuesday = monday + timedelta(days=1)
    wednesday = monday + timedelta(days=2)
    db_session.add(
        models.ClassBuildingDay(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            building_id=polo.id,
            weekday=monday.weekday(),
        )
    )
    await db_session.flush()
    db_session.add_all(
        (
            models.ClassBuildingDay(
                organization_id=seed.organization.id,
                class_id=seed.class_.id,
                building_id=exterior.id,
                weekday=monday.weekday(),
            ),
            models.ClassBuildingDay(
                organization_id=seed.organization.id,
                class_id=seed.class_.id,
                building_id=exterior.id,
                weekday=tuesday.weekday(),
            ),
        )
    )
    await db_session.commit()

    async def both(day: date) -> tuple[int | None, int | None]:
        facts = await load_school_facts(db_session, seed.organization.id)
        pure = class_grid_building(
            facts.class_building_ids,
            facts.class_building_days_by_id,
            facts.building_has_own_grid,
            seed.class_.id,
            day,
        )
        stored = await operations.class_grid_building_id(
            db_session, seed.organization.id, seed.class_.id, day
        )
        return pure, stored

    assert await both(monday) == (polo.id, polo.id)
    assert await both(tuesday) == (sede.id, sede.id)
    missing_class_id = seed.class_.id + 1_000_000
    facts = await load_school_facts(db_session, seed.organization.id)
    pure = class_grid_building(
        facts.class_building_ids,
        facts.class_building_days_by_id,
        facts.building_has_own_grid,
        missing_class_id,
        wednesday,
    )
    stored = await operations.class_grid_building_id(
        db_session, seed.organization.id, missing_class_id, wednesday
    )
    assert (pure, stored) == (None, None)
