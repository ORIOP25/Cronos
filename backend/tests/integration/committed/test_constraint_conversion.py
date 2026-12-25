"""Contract for migration 0024_convert_constraints (S24a, F4-R41).

The old ``constraint`` table becomes dated school rules and teacher marks, and
is left empty. Each test returns the schema to ``head`` in a ``finally`` block.
"""

from datetime import UTC, date, datetime, time
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from alembic import command
from app import models
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.capacity import eligible_periods, rooms_for
from app.scheduler.domain.school_rules import (
    RuleStatus,
    SchoolRuleError,
    effective_status,
    validate_rule,
)
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.models import CurricularAssignment, CurricularRequirement
from app.scheduler.infrastructure.rule_translation import load_school_rules, school_rule_from_row
from app.scheduler.infrastructure.snapshot import load_snapshot
from tests._support.db_fixtures import (
    _alembic_config,
    create_completed_organization,
    create_teacher_profile,
)
from tests._support.scheduler_v1 import seed_generatable_school

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0023_student_groups"
NOW = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
TARGET_COLUMNS = {
    "teacher_id": "teacher",
    "class_id": "class",
    "subject_id": "subject",
    "room_id": "room",
}


def _run_conversion() -> None:
    """Run migration 0024 on the test database."""
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    command.upgrade(config, "head")


async def _convert(db_session) -> None:
    await db_session.commit()
    _run_conversion()


async def _restore_head(db_session) -> None:
    await db_session.rollback()
    command.upgrade(_alembic_config(), "head")


async def _seed_school(db_session, suffix: str) -> SimpleNamespace:
    organization, _user = await create_completed_organization(
        db_session,
        clerk_user_id=f"s24_{suffix}",
        clerk_org_id=f"s24_org_{suffix}",
    )
    normal_type_id = await db_session.scalar(
        select(models.SchoolRoomType.id).where(
            models.SchoolRoomType.organization_id == organization.id,
            models.SchoolRoomType.is_normal.is_(True),
            models.SchoolRoomType.is_archived.is_(False),
        )
    )
    course = models.Course(
        name=f"Curso {suffix}",
        abbreviation=f"C{suffix[:6].upper()}",
        organization_id=organization.id,
    )
    subject = models.Subject(
        name=f"Disciplina {suffix}",
        organization_id=organization.id,
        room_type_id=normal_type_id,
    )
    room = models.Room(
        name=f"Sala {suffix}",
        capacity=30,
        organization_id=organization.id,
        room_type_id=normal_type_id,
    )
    db_session.add_all((course, subject, room))
    await db_session.flush()
    school_class = models.Class(
        name=f"Turma {suffix}",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=course.id,
        organization_id=organization.id,
    )
    db_session.add(school_class)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session, organization_id=organization.id, name=f"Professor {suffix}"
    )
    return SimpleNamespace(
        organization=organization,
        course=course,
        subject=subject,
        room=room,
        class_=school_class,
        teacher=teacher,
        normal_type_id=normal_type_id,
    )


async def _slot(
    db_session,
    organization_id: int,
    day_of_week: int,
    start: time,
    end: time,
    *,
    grid_version_id: int | None = None,
) -> models.Timeslot:
    slot = models.Timeslot(
        organization_id=organization_id,
        grid_version_id=grid_version_id,
        day_of_week=day_of_week,
        start_time=start,
        end_time=end,
    )
    db_session.add(slot)
    await db_session.flush()
    return slot


async def _constraint(db_session, organization_id: int, rule_type: str, **fields):
    row = models.Constraint(
        organization_id=organization_id,
        rule_type=models.ConstraintType(rule_type),
        **fields,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _rules(db_session, organization_id: int) -> list[models.SchoolRule]:
    return list(
        (
            await db_session.scalars(
                select(models.SchoolRule)
                .options(selectinload(models.SchoolRule.targets))
                .where(models.SchoolRule.organization_id == organization_id)
                .order_by(models.SchoolRule.id)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


def _targets(rule: models.SchoolRule) -> set[tuple[str, str, int]]:
    found = set()
    for target in rule.targets:
        for column, kind in TARGET_COLUMNS.items():
            value = getattr(target, column)
            if value is not None:
                found.add((target.role, kind, value))
    return found


async def _count(db_session, model) -> int:
    return await db_session.scalar(select(func.count()).select_from(model))


async def _load(db_session, seed):
    return await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=NOW,
        school_year_id=seed.year.id,
    )


def _teacher_periods(rows, teacher_id: int) -> set[tuple[date, time, time]]:
    return {
        (row.period.school_date, row.period.start_local, row.period.end_local)
        for row in rows
        if row.resource_id == teacher_id
    }


async def test_f4_r41_r1_each_selector_becomes_its_rule_and_the_table_empties(db_session):
    school = await _seed_school(db_session, "r1")
    organization_id = school.organization.id
    other_class = models.Class(
        name="Turma sem professor",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=school.course.id,
        organization_id=organization_id,
    )
    other_subject = models.Subject(
        name="Disciplina sem professor",
        organization_id=organization_id,
        room_type_id=school.normal_type_id,
    )
    db_session.add_all((other_class, other_subject))
    await db_session.flush()
    db_session.add_all(
        (
            models.ClassSubjectLink(
                organization_id=organization_id,
                class_id=school.class_.id,
                subject_id=school.subject.id,
                grade_level=10,
                teacher_id=school.teacher.id,
            ),
            models.ClassSubjectLink(
                organization_id=organization_id,
                class_id=other_class.id,
                subject_id=other_subject.id,
                grade_level=10,
                teacher_id=None,
            ),
        )
    )
    await db_session.flush()
    monday = await _slot(db_session, organization_id, 0, time(9), time(9, 50))
    await _slot(db_session, organization_id, 1, time(10), time(10, 50))
    await _slot(db_session, organization_id, 2, time(11), time(11, 50))
    thursday = await _slot(db_session, organization_id, 3, time(12), time(12, 50))

    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        day_of_week=2,
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        constraint_date=date(2026, 9, 16),
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        timeslot_id=monday.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        constraint_date=date(2026, 9, 14),
        timeslot_id=monday.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "specific_room",
        class_id=school.class_.id,
        subject_id=school.subject.id,
        room_id=school.room.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "lock_time",
        class_id=school.class_.id,
        subject_id=school.subject.id,
        timeslot_id=thursday.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "lock_time",
        class_id=other_class.id,
        subject_id=other_subject.id,
        timeslot_id=thursday.id,
    )
    await db_session.commit()

    try:
        await _convert(db_session)
        rules = await _rules(db_session, organization_id)
        remaining = await _count(db_session, models.Constraint)

        assert remaining == 0
        assert [rule.kind for rule in rules] == [
            "UNAVAILABLE",
            "UNAVAILABLE",
            "UNAVAILABLE",
            "UNAVAILABLE",
            "ROOM_REQUIRED",
            "FIXED_LESSON",
            "FIXED_LESSON",
        ]
        for rule in rules:
            assert rule.strength == "HARD"
            assert rule.status == "ACTIVE"
            assert rule.repeat_weeks == 1
            assert rule.params == {}
            assert rule.created_by_membership_id is None
            assert rule.starts_on is None and rule.ends_on is None and rule.repeat_anchor is None
            assert all(target.organization_id == organization_id for target in rule.targets)
            assert {target.role for target in rule.targets} == {"INCLUDE"}

        assert [
            (rule.weekdays, rule.dates, rule.start_time, rule.end_time, rule.target_count)
            for rule in rules[:4]
        ] == [
            ([2], None, None, None, 1),
            (None, [date(2026, 9, 16)], None, None, 1),
            ([0], None, time(9), time(9, 50), 1),
            (None, [date(2026, 9, 14)], time(9), time(9, 50), 1),
        ]
        assert _targets(rules[0]) == {("INCLUDE", "teacher", school.teacher.id)}
        assert _targets(rules[1]) == {("INCLUDE", "teacher", school.teacher.id)}
        assert _targets(rules[2]) == {("INCLUDE", "teacher", school.teacher.id)}
        assert _targets(rules[3]) == {("INCLUDE", "teacher", school.teacher.id)}

        assert rules[4].weekdays is None and rules[4].dates is None
        assert rules[4].start_time is None and rules[4].end_time is None
        assert rules[4].target_count == 3
        assert _targets(rules[4]) == {
            ("INCLUDE", "class", school.class_.id),
            ("INCLUDE", "subject", school.subject.id),
            ("INCLUDE", "room", school.room.id),
        }

        assert (rules[5].weekdays, rules[5].start_time, rules[5].end_time) == (
            [3],
            time(12),
            time(12, 50),
        )
        assert rules[5].target_count == 3
        assert _targets(rules[5]) == {
            ("INCLUDE", "teacher", school.teacher.id),
            ("INCLUDE", "class", school.class_.id),
            ("INCLUDE", "subject", school.subject.id),
        }

        assert (rules[6].weekdays, rules[6].start_time, rules[6].end_time) == (
            [3],
            time(12),
            time(12, 50),
        )
        assert rules[6].target_count == 3
        assert _targets(rules[6]) == {
            ("INCLUDE", "class", other_class.id),
            ("INCLUDE", "subject", other_subject.id),
        }

        for rule in rules[:6]:
            validate_rule(school_rule_from_row(rule))
        incomplete = school_rule_from_row(rules[6])
        assert effective_status(incomplete) is RuleStatus.TO_CONFIRM
        with pytest.raises(SchoolRuleError):
            validate_rule(incomplete)
        next_rule = models.SchoolRule(
            organization_id=organization_id, kind="UNAVAILABLE", strength="HARD", target_count=0
        )
        db_session.add(next_rule)
        await db_session.flush()
        assert next_rule.id > rules[-1].id
    finally:
        await _restore_head(db_session)


async def test_f4_r41_r2_teacher_preferred_becomes_equivalent_marks(db_session):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="s24_r2", clerk_org_id="s24_r2_org"
    )
    organization_id = seed.organization.id
    first_teacher = seed.assignment.teacher_id
    submitted_teacher = await create_teacher_profile(
        db_session, organization_id=organization_id, name="Professora submetida"
    )
    second_class = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=organization_id,
    )
    db_session.add(second_class)
    await db_session.flush()
    second_assignment = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=second_class.id,
        subject_id=seed.subject.id,
        teacher_id=submitted_teacher.id,
    )
    db_session.add(second_assignment)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=organization_id,
            assignment_id=second_assignment.id,
            module_id=seed.module.id,
            sequence=1,
            required_minutes=seed.module.required_minutes,
        )
    )
    second_link = models.ClassSubjectLink(
        organization_id=organization_id,
        class_id=second_class.id,
        subject_id=seed.subject.id,
        grade_level=10,
        teacher_id=submitted_teacher.id,
    )
    db_session.add(second_link)
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=organization_id,
            class_subject_link_id=second_link.id,
            module_id=seed.module.id,
        )
    )

    slots = list(
        (
            await db_session.scalars(
                select(models.Timeslot)
                .where(models.Timeslot.organization_id == organization_id)
                .order_by(models.Timeslot.id)
            )
        ).all()
    )
    monday = next(slot for slot in slots if slot.day_of_week == 0)
    tuesday = next(slot for slot in slots if slot.day_of_week == 1)
    submitted_teacher.availability_submitted = True
    db_session.add_all(
        (
            models.Availability(
                organization_id=organization_id,
                teacher_id=submitted_teacher.id,
                timeslot_id=monday.id,
                week=1,
                score=2,
            ),
            models.Availability(
                organization_id=organization_id,
                teacher_id=submitted_teacher.id,
                timeslot_id=tuesday.id,
                week=1,
                score=0,
            ),
        )
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_preferred",
        teacher_id=first_teacher,
        timeslot_id=monday.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_preferred",
        teacher_id=submitted_teacher.id,
        timeslot_id=tuesday.id,
    )
    await db_session.commit()

    async def submitted_marks():
        rows = (
            await db_session.execute(
                select(
                    models.Availability.timeslot_id,
                    models.Availability.week,
                    models.Availability.score,
                ).where(
                    models.Availability.organization_id == organization_id,
                    models.Availability.teacher_id == submitted_teacher.id,
                )
            )
        ).all()
        return sorted(tuple(row) for row in rows)

    before = await _load(db_session, seed)
    submitted_before = await submitted_marks()
    first_soft_before = _teacher_periods(before.snapshot.soft_unavailable, first_teacher)
    first_hard_before = _teacher_periods(before.snapshot.unavailable, first_teacher)
    submitted_soft_before = _teacher_periods(before.snapshot.soft_unavailable, submitted_teacher.id)
    submitted_hard_before = _teacher_periods(before.snapshot.unavailable, submitted_teacher.id)
    assert {period[0].weekday() for period in first_soft_before} == {1}
    assert first_hard_before == set()
    assert {period[0].weekday() for period in submitted_soft_before} == {1}
    assert submitted_hard_before == set()

    try:
        await _convert(db_session)
        after = await _load(db_session, seed)
        rows = (
            await db_session.scalars(
                select(models.Teacher)
                .where(models.Teacher.organization_id == organization_id)
                .execution_options(populate_existing=True)
            )
        ).all()
        flags = {teacher.id: teacher.availability_submitted for teacher in rows}
        first_marks = sorted(
            (
                await db_session.execute(
                    select(
                        models.Availability.timeslot_id,
                        models.Availability.week,
                        models.Availability.score,
                    ).where(
                        models.Availability.organization_id == organization_id,
                        models.Availability.teacher_id == first_teacher,
                    )
                )
            ).all()
        )
        submitted_after = await submitted_marks()

        assert await _count(db_session, models.Constraint) == 0
        assert flags[first_teacher] is True
        assert flags[submitted_teacher.id] is True
        assert [tuple(row) for row in first_marks] == sorted(
            [(monday.id, 1, 2), (tuesday.id, 1, 0)]
        )
        assert submitted_after == submitted_before
        assert _teacher_periods(after.snapshot.soft_unavailable, first_teacher) == first_soft_before
        assert _teacher_periods(after.snapshot.unavailable, first_teacher) == first_hard_before
        assert (
            _teacher_periods(after.snapshot.soft_unavailable, submitted_teacher.id)
            == submitted_soft_before
        )
        assert (
            _teacher_periods(after.snapshot.unavailable, submitted_teacher.id)
            == submitted_hard_before
        )
    finally:
        await _restore_head(db_session)


def _eligible_summary(bundle):
    (assignment,) = bundle.snapshot.assignments
    eligible = eligible_periods(bundle.snapshot, assignment, bundle.periods)
    starts = {(period.school_date, period.start_local) for period in eligible}
    rooms = {rooms_for(bundle.snapshot, assignment, period) for period in eligible}
    return assignment.assignment_id, starts, rooms


async def test_f4_r41_r3_snapshot_parity_for_unavailable_and_specific_room(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s24_r3",
        clerk_org_id="s24_r3_org",
        module_minutes=100,
    )
    organization_id = seed.organization.id
    teacher_id = seed.assignment.teacher_id
    existing = list(
        (
            await db_session.scalars(
                select(models.Timeslot)
                .where(models.Timeslot.organization_id == organization_id)
                .order_by(models.Timeslot.id)
            )
        ).all()
    )
    monday = next(slot for slot in existing if slot.day_of_week == 0)
    tuesday = next(slot for slot in existing if slot.day_of_week == 1)
    await _slot(db_session, organization_id, 2, time(10), time(10, 50))
    await _slot(db_session, organization_id, 3, time(11), time(11, 50))
    second_room = models.Room(
        name="Sala 2",
        capacity=30,
        organization_id=organization_id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(second_room)
    await db_session.flush()

    await _constraint(
        db_session, organization_id, "teacher_unavailable", teacher_id=teacher_id, day_of_week=3
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=teacher_id,
        constraint_date=date(2026, 9, 9),
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=teacher_id,
        timeslot_id=monday.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=teacher_id,
        constraint_date=date(2026, 9, 15),
        timeslot_id=tuesday.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "specific_room",
        class_id=seed.class_.id,
        subject_id=seed.subject.id,
        room_id=seed.room.id,
    )
    await db_session.commit()

    before = await _load(db_session, seed)
    assignment_id, starts_before, rooms_before = _eligible_summary(before)
    assert starts_before
    assert rooms_before == {frozenset({seed.room.id})}
    candidate_before = construct_schedule(before.snapshot, before.periods)
    assert candidate_before is not None
    digest_before = candidate_digest(candidate_before)

    try:
        await _convert(db_session)
        after = await _load(db_session, seed)
        assignment_id_after, starts_after, rooms_after = _eligible_summary(after)
        candidate_after = construct_schedule(after.snapshot, after.periods)

        assert await _count(db_session, models.Constraint) == 0
        assert assignment_id_after == assignment_id
        assert starts_after == starts_before
        assert rooms_after == rooms_before
        assert after.snapshot.school_rules is not None
        (assignment,) = after.snapshot.assignments
        choice = after.snapshot.school_rules.rooms_on(assignment.assignment_id, NOW.date())
        assert choice is not None and choice.allowed == frozenset({seed.room.id})
        assert candidate_after is not None
        assert candidate_digest(candidate_after) == digest_before
    finally:
        await _restore_head(db_session)


async def test_f4_r41_r4_rules_targets_and_marks_keep_their_organization(db_session):
    first = await _seed_school(db_session, "r4a")
    second = await _seed_school(db_session, "r4b")
    marks = {}
    for school in (first, second):
        organization_id = school.organization.id
        slot = await _slot(db_session, organization_id, 0, time(9), time(9, 50))
        marks[organization_id] = slot.id
        await _constraint(
            db_session,
            organization_id,
            "teacher_unavailable",
            teacher_id=school.teacher.id,
            day_of_week=0,
        )
        await _constraint(
            db_session,
            organization_id,
            "specific_room",
            class_id=school.class_.id,
            subject_id=school.subject.id,
            room_id=school.room.id,
        )
        await _constraint(
            db_session,
            organization_id,
            "teacher_preferred",
            teacher_id=school.teacher.id,
            timeslot_id=slot.id,
        )
    await db_session.commit()

    try:
        await _convert(db_session)
        for school, other in ((first, second), (second, first)):
            organization_id = school.organization.id
            rules = await _rules(db_session, organization_id)
            assert [rule.kind for rule in rules] == ["UNAVAILABLE", "ROOM_REQUIRED"]
            for rule in rules:
                assert rule.organization_id == organization_id
                assert all(target.organization_id == organization_id for target in rule.targets)
            assert _targets(rules[0]) == {("INCLUDE", "teacher", school.teacher.id)}
            assert _targets(rules[1]) == {
                ("INCLUDE", "class", school.class_.id),
                ("INCLUDE", "subject", school.subject.id),
                ("INCLUDE", "room", school.room.id),
            }
            loaded = await load_school_rules(db_session, organization_id)
            assert {rule.kind for rule in loaded} == {"UNAVAILABLE", "ROOM_REQUIRED"}
            assert all(
                target.id != other.teacher.id
                for rule in loaded
                for target in rule.targets
                if target.kind.value == "teacher"
            )
            availability_rows = (
                await db_session.execute(
                    select(
                        models.Availability.organization_id,
                        models.Availability.teacher_id,
                        models.Availability.timeslot_id,
                        models.Availability.week,
                        models.Availability.score,
                    ).where(
                        models.Availability.organization_id == organization_id,
                        models.Availability.teacher_id.in_(
                            [
                                school.teacher.id,
                                other.teacher.id,
                            ]
                        ),
                    )
                )
            ).all()
            assert [tuple(row) for row in availability_rows] == [
                (organization_id, school.teacher.id, marks[organization_id], 1, 2)
            ]
    finally:
        await _restore_head(db_session)


async def test_f4_r41_r5_duplicates_merge_and_dead_timeslots_turn_off(db_session):
    school = await _seed_school(db_session, "r5")
    organization_id = school.organization.id
    building = await db_session.scalar(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == organization_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )
    active_grid = models.GridVersion(
        organization_id=organization_id,
        building_id=building.id,
        effective_date=date(2026, 9, 1),
        state=models.GridVersionState.ACTIVE,
    )
    pending_grid = models.GridVersion(
        organization_id=organization_id,
        building_id=building.id,
        effective_date=date(2027, 9, 1),
        state=models.GridVersionState.PENDING,
    )
    rejected_grid = models.GridVersion(
        organization_id=organization_id,
        building_id=building.id,
        effective_date=date(2025, 9, 1),
        state=models.GridVersionState.REJECTED,
    )
    db_session.add_all((active_grid, pending_grid, rejected_grid))
    await db_session.flush()
    active_slot = await _slot(
        db_session, organization_id, 0, time(9), time(9, 50), grid_version_id=active_grid.id
    )
    pending_slot = await _slot(
        db_session, organization_id, 0, time(9), time(9, 50), grid_version_id=pending_grid.id
    )
    rejected_slot = await _slot(
        db_session, organization_id, 4, time(8), time(8, 50), grid_version_id=rejected_grid.id
    )
    db_session.add(
        models.ClassSubjectLink(
            organization_id=organization_id,
            class_id=school.class_.id,
            subject_id=school.subject.id,
            grade_level=10,
            teacher_id=school.teacher.id,
        )
    )
    await db_session.flush()

    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        timeslot_id=active_slot.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        timeslot_id=pending_slot.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        timeslot_id=rejected_slot.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "teacher_unavailable",
        teacher_id=school.teacher.id,
        constraint_date=date(2026, 9, 15),
        timeslot_id=active_slot.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "lock_time",
        class_id=school.class_.id,
        subject_id=school.subject.id,
        timeslot_id=active_slot.id,
    )
    await _constraint(
        db_session,
        organization_id,
        "lock_time",
        class_id=school.class_.id,
        subject_id=school.subject.id,
        timeslot_id=pending_slot.id,
    )
    await db_session.commit()

    try:
        await _convert(db_session)
        rules = await _rules(db_session, organization_id)

        assert [rule.kind for rule in rules] == [
            "UNAVAILABLE",
            "UNAVAILABLE",
            "UNAVAILABLE",
            "FIXED_LESSON",
        ]
        assert [rule.status for rule in rules] == ["ACTIVE", "OFF", "OFF", "ACTIVE"]
        assert (rules[0].weekdays, rules[0].start_time, rules[0].end_time) == (
            [0],
            time(9),
            time(9, 50),
        )
        assert (rules[1].weekdays, rules[1].start_time, rules[1].end_time) == (
            [4],
            time(8),
            time(8, 50),
        )
        assert (rules[2].dates, rules[2].weekdays, rules[2].start_time, rules[2].end_time) == (
            [date(2026, 9, 15)],
            None,
            time(9),
            time(9, 50),
        )
        assert (rules[3].weekdays, rules[3].start_time, rules[3].end_time) == (
            [0],
            time(9),
            time(9, 50),
        )
        assert _targets(rules[0]) == {("INCLUDE", "teacher", school.teacher.id)}
        assert _targets(rules[1]) == {("INCLUDE", "teacher", school.teacher.id)}
        assert _targets(rules[2]) == {("INCLUDE", "teacher", school.teacher.id)}
        assert _targets(rules[3]) == {
            ("INCLUDE", "teacher", school.teacher.id),
            ("INCLUDE", "class", school.class_.id),
            ("INCLUDE", "subject", school.subject.id),
        }
        for rule in rules:
            validate_rule(school_rule_from_row(rule))
        assert await _count(db_session, models.Constraint) == 0
    finally:
        await _restore_head(db_session)


async def test_f4_r41_r6_empty_table_converts_nothing(db_session):
    school = await _seed_school(db_session, "r6")
    await db_session.commit()

    try:
        await _convert(db_session)
        assert await _count(db_session, models.SchoolRule) == 0
        assert await _count(db_session, models.SchoolRuleTarget) == 0
        assert await _count(db_session, models.Constraint) == 0
        assert await _count(db_session, models.Availability) == 0
        teacher = await db_session.scalar(
            select(models.Teacher)
            .where(models.Teacher.id == school.teacher.id)
            .execution_options(populate_existing=True)
        )
        assert teacher.availability_submitted is False
    finally:
        await _restore_head(db_session)
