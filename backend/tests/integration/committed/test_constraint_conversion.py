"""Contract for migration 0024_convert_constraints (S24a, F4-R41).

The old ``constraint`` table becomes dated school rules and teacher marks, and is left
empty. Tests start at 0024 because 0025 drops the empty table, and each test returns
the schema to ``head`` in a ``finally`` block.
"""

from datetime import UTC, date, datetime, time, timedelta

import pytest
import sqlalchemy as sa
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
from app.scheduler.infrastructure.rule_translation import load_school_rules, school_rule_from_row
from app.scheduler.infrastructure.snapshot import load_snapshot
from tests._support.db_fixtures import _alembic_config, create_teacher_profile
from tests._support.scheduler_v1 import add_class_sharing_subject, seed_generatable_school

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0023_student_groups"
CONVERSION_REVISION = "0024_convert_constraints"
NOW = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
TARGET_COLUMNS = {
    "teacher_id": "teacher",
    "class_id": "class",
    "subject_id": "subject",
    "room_id": "room",
}
CONSTRAINT_TABLE = sa.table(
    "constraint",
    sa.column("id", sa.Integer),
    sa.column("organization_id", sa.Integer),
    sa.column(
        "rule_type",
        sa.Enum(
            "specific_room",
            "lock_time",
            "teacher_unavailable",
            "teacher_preferred",
            name="constrainttype",
        ),
    ),
    sa.column("class_id", sa.Integer),
    sa.column("subject_id", sa.Integer),
    sa.column("teacher_id", sa.Integer),
    sa.column("room_id", sa.Integer),
    sa.column("timeslot_id", sa.Integer),
    sa.column("constraint_date", sa.Date),
    sa.column("day_of_week", sa.Integer),
)


def _weekly(start: date, end: date) -> tuple[date, ...]:
    return tuple(start + timedelta(weeks=week) for week in range((end - start).days // 7 + 1))


# Parity values recorded from the present code before the legacy readers were removed.
EXPECTED_PREFERRED_SOFT = {
    (day, time(9), time(9, 50)) for day in _weekly(date(2026, 9, 1), date(2027, 6, 29))
}
EXPECTED_SNAPSHOT_STARTS = {
    *((day, time(10)) for day in _weekly(date(2026, 9, 2), date(2027, 6, 30))),
    *((day, time(9)) for day in _weekly(date(2026, 9, 8), date(2027, 6, 29))),
} - {(date(2026, 9, 9), time(10)), (date(2026, 9, 15), time(9))}
EXPECTED_SNAPSHOT_DIGEST = "78ea832bc18d382ca961c8be3e9b470bc06a62819f02f02c4faebba41ac756ee"


@pytest.fixture(autouse=True)
def _schema_at_conversion_revision(clean_database):
    yield
    command.upgrade(_alembic_config(), "head")


async def _ensure_conversion_schema(db_session) -> None:
    has_constraint = await db_session.run_sync(
        lambda sync_session: sa.inspect(sync_session.connection()).has_table("constraint")
    )
    if not has_constraint:
        await db_session.commit()
        command.downgrade(_alembic_config(), CONVERSION_REVISION)


def _run_conversion() -> None:
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    command.upgrade(config, CONVERSION_REVISION)


async def _convert(db_session) -> None:
    await _ensure_conversion_schema(db_session)
    await db_session.commit()
    _run_conversion()


async def _restore_head(db_session) -> None:
    await db_session.rollback()
    command.upgrade(_alembic_config(), "head")


async def _seed(db_session, suffix: str):
    return await seed_generatable_school(
        db_session, clerk_user_id=f"s24_{suffix}", clerk_org_id=f"s24_org_{suffix}"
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
    await _ensure_conversion_schema(db_session)
    result = await db_session.execute(
        CONSTRAINT_TABLE.insert()
        .values(organization_id=organization_id, rule_type=rule_type, **fields)
        .returning(CONSTRAINT_TABLE.c.id)
    )
    return result.scalar_one()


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
    return {
        (target.role, kind, value)
        for target in rule.targets
        for column, kind in TARGET_COLUMNS.items()
        if (value := getattr(target, column)) is not None
    }


def _signature(rule: models.SchoolRule) -> tuple:
    return (
        rule.kind,
        rule.weekdays,
        rule.dates,
        rule.start_time,
        rule.end_time,
        rule.target_count,
        _targets(rule),
    )


async def _link(db_session, org, class_id, subject_id, teacher_id):
    link = models.ClassSubjectLink(
        organization_id=org,
        class_id=class_id,
        subject_id=subject_id,
        grade_level=10,
        teacher_id=teacher_id,
    )
    db_session.add(link)
    await db_session.flush()
    return link


async def _marks(db_session, org, teacher_id):
    rows = await db_session.execute(
        select(
            models.Availability.timeslot_id,
            models.Availability.week,
            models.Availability.score,
        ).where(
            models.Availability.organization_id == org,
            models.Availability.teacher_id == teacher_id,
        )
    )
    return sorted(tuple(row) for row in rows.all())


async def _flags(db_session, org):
    rows = await db_session.execute(
        select(models.Teacher.id, models.Teacher.availability_submitted).where(
            models.Teacher.organization_id == org
        )
    )
    return dict(rows.all())


async def _count(db_session, model) -> int:
    return await db_session.scalar(select(func.count()).select_from(model))


async def _load(db_session, seed, *, org_id: int | None = None, year_id: int | None = None):
    return await load_snapshot(
        db_session,
        seed.organization.id if org_id is None else org_id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=NOW,
        school_year_id=seed.year.id if year_id is None else year_id,
    )


def _teacher_periods(rows, teacher_id: int) -> set[tuple[date, time, time]]:
    return {
        (row.period.school_date, row.period.start_local, row.period.end_local)
        for row in rows
        if row.resource_id == teacher_id
    }


async def test_f4_r41_r1_each_selector_becomes_its_rule_and_the_table_empties(db_session):
    seed = await _seed(db_session, "r1")
    org = seed.organization.id
    other_class = models.Class(
        name="Turma sem professor",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=org,
    )
    other_subject = models.Subject(
        name="Disciplina sem professor", organization_id=org, room_type_id=seed.subject.room_type_id
    )
    db_session.add_all((other_class, other_subject))
    await db_session.flush()
    await _link(db_session, org, other_class.id, other_subject.id, None)
    monday = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == org,
            models.Timeslot.day_of_week == 0,
        )
    )
    await _slot(db_session, org, 1, time(10), time(10, 50))
    await _slot(db_session, org, 2, time(11), time(11, 50))
    thursday = await _slot(db_session, org, 3, time(12), time(12, 50))
    teacher, klass, subject = seed.assignment.teacher_id, seed.class_.id, seed.subject.id
    for fields in (
        {"teacher_id": teacher, "day_of_week": 2},
        {"teacher_id": teacher, "constraint_date": date(2026, 9, 16)},
        {"teacher_id": teacher, "timeslot_id": monday.id},
        {"teacher_id": teacher, "constraint_date": date(2026, 9, 14), "timeslot_id": monday.id},
    ):
        await _constraint(db_session, org, "teacher_unavailable", **fields)
    await _constraint(
        db_session, org, "specific_room", class_id=klass, subject_id=subject, room_id=seed.room.id
    )
    await _constraint(
        db_session, org, "lock_time", class_id=klass, subject_id=subject, timeslot_id=thursday.id
    )
    await _constraint(
        db_session,
        org,
        "lock_time",
        class_id=other_class.id,
        subject_id=other_subject.id,
        timeslot_id=thursday.id,
    )
    await db_session.commit()
    try:
        await _convert(db_session)
        rules = await _rules(db_session, org)
        assert await _count(db_session, CONSTRAINT_TABLE) == 0
        teacher_target = {("INCLUDE", "teacher", teacher)}
        assert [_signature(rule) for rule in rules] == [
            ("UNAVAILABLE", [2], None, None, None, 1, teacher_target),
            ("UNAVAILABLE", None, [date(2026, 9, 16)], None, None, 1, teacher_target),
            ("UNAVAILABLE", [0], None, time(9), time(9, 50), 1, teacher_target),
            ("UNAVAILABLE", None, [date(2026, 9, 14)], time(9), time(9, 50), 1, teacher_target),
            (
                "ROOM_REQUIRED",
                None,
                None,
                None,
                None,
                3,
                {
                    ("INCLUDE", "class", klass),
                    ("INCLUDE", "subject", subject),
                    ("INCLUDE", "room", seed.room.id),
                },
            ),
            (
                "FIXED_LESSON",
                [3],
                None,
                time(12),
                time(12, 50),
                3,
                {
                    ("INCLUDE", "teacher", teacher),
                    ("INCLUDE", "class", klass),
                    ("INCLUDE", "subject", subject),
                },
            ),
            (
                "FIXED_LESSON",
                [3],
                None,
                time(12),
                time(12, 50),
                3,
                {("INCLUDE", "class", other_class.id), ("INCLUDE", "subject", other_subject.id)},
            ),
        ]
        for rule in rules:
            assert (
                rule.strength,
                rule.status,
                rule.repeat_weeks,
                rule.params,
                rule.created_by_membership_id,
            ) == ("HARD", "ACTIVE", 1, {}, None)
            assert (rule.starts_on, rule.ends_on, rule.repeat_anchor) == (None, None, None)
            assert all(target.organization_id == org for target in rule.targets)
            assert {target.role for target in rule.targets} == {"INCLUDE"}
        for rule in rules[:6]:
            validate_rule(school_rule_from_row(rule))
        incomplete = school_rule_from_row(rules[6])
        assert effective_status(incomplete) is RuleStatus.TO_CONFIRM
        with pytest.raises(SchoolRuleError):
            validate_rule(incomplete)
        next_rule = models.SchoolRule(
            organization_id=org, kind="UNAVAILABLE", strength="HARD", target_count=0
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
    org = seed.organization.id
    first_teacher = seed.assignment.teacher_id
    submitted_teacher = await create_teacher_profile(
        db_session, organization_id=org, name="Professora submetida"
    )
    _, second_assignment, link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=seed.module.required_minutes
    )
    second_assignment.teacher_id = submitted_teacher.id
    link.teacher_id = submitted_teacher.id
    await db_session.flush()
    slots = (
        await db_session.scalars(
            select(models.Timeslot)
            .where(models.Timeslot.organization_id == org)
            .order_by(models.Timeslot.id)
        )
    ).all()
    monday = next(slot for slot in slots if slot.day_of_week == 0)
    tuesday = next(slot for slot in slots if slot.day_of_week == 1)
    submitted_teacher.availability_submitted = True
    for slot, score in ((monday, 2), (tuesday, 0)):
        db_session.add(
            models.Availability(
                organization_id=org,
                teacher_id=submitted_teacher.id,
                timeslot_id=slot.id,
                week=1,
                score=score,
            )
        )
    await _constraint(
        db_session, org, "teacher_preferred", teacher_id=first_teacher, timeslot_id=monday.id
    )
    await _constraint(
        db_session,
        org,
        "teacher_preferred",
        teacher_id=submitted_teacher.id,
        timeslot_id=tuesday.id,
    )
    year_id = seed.year.id
    submitted_id = submitted_teacher.id
    monday_id, tuesday_id = monday.id, tuesday.id
    await db_session.commit()
    submitted_before = await _marks(db_session, org, submitted_id)
    try:
        await _convert(db_session)
        assert await _count(db_session, CONSTRAINT_TABLE) == 0
        await _restore_head(db_session)
        after = await _load(db_session, seed, org_id=org, year_id=year_id)
        flags = await _flags(db_session, org)
        assert flags[first_teacher] is True and flags[submitted_id] is True
        assert await _marks(db_session, org, first_teacher) == sorted(
            [(monday_id, 1, 2), (tuesday_id, 1, 0)]
        )
        assert await _marks(db_session, org, submitted_id) == submitted_before
        for teacher_id in (first_teacher, submitted_id):
            assert (
                _teacher_periods(after.snapshot.soft_unavailable, teacher_id)
                == EXPECTED_PREFERRED_SOFT
            )
            assert _teacher_periods(after.snapshot.unavailable, teacher_id) == set()
    finally:
        await _restore_head(db_session)


def _eligible_summary(bundle):
    (assignment,) = bundle.snapshot.assignments
    eligible = eligible_periods(bundle.snapshot, assignment, bundle.periods)
    return (
        assignment.assignment_id,
        {(period.school_date, period.start_local) for period in eligible},
        {rooms_for(bundle.snapshot, assignment, period) for period in eligible},
    )


async def test_f4_r41_r3_snapshot_parity_for_unavailable_and_specific_room(db_session):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="s24_r3", clerk_org_id="s24_r3_org", module_minutes=100
    )
    org = seed.organization.id
    teacher_id = seed.assignment.teacher_id
    existing = list(
        (
            await db_session.scalars(
                select(models.Timeslot)
                .where(models.Timeslot.organization_id == org)
                .order_by(models.Timeslot.id)
            )
        ).all()
    )
    monday = next(slot for slot in existing if slot.day_of_week == 0)
    tuesday = next(slot for slot in existing if slot.day_of_week == 1)
    await _slot(db_session, org, 2, time(10), time(10, 50))
    await _slot(db_session, org, 3, time(11), time(11, 50))
    second_room = models.Room(
        name="Sala 2", capacity=30, organization_id=org, room_type_id=seed.room.room_type_id
    )
    db_session.add(second_room)
    await db_session.flush()
    assignment_id = (await _load(db_session, seed)).snapshot.assignments[0].assignment_id
    for fields in (
        {"teacher_id": teacher_id, "day_of_week": 3},
        {"teacher_id": teacher_id, "constraint_date": date(2026, 9, 9)},
        {"teacher_id": teacher_id, "timeslot_id": monday.id},
        {"teacher_id": teacher_id, "constraint_date": date(2026, 9, 15), "timeslot_id": tuesday.id},
    ):
        await _constraint(db_session, org, "teacher_unavailable", **fields)
    await _constraint(
        db_session,
        org,
        "specific_room",
        class_id=seed.class_.id,
        subject_id=seed.subject.id,
        room_id=seed.room.id,
    )
    year_id = seed.year.id
    await db_session.commit()
    try:
        await _convert(db_session)
        assert await _count(db_session, CONSTRAINT_TABLE) == 0
        await _restore_head(db_session)
        after = await _load(db_session, seed, org_id=org, year_id=year_id)
        assignment_id_after, starts_after, rooms_after = _eligible_summary(after)
        candidate = construct_schedule(after.snapshot, after.periods)
        assert assignment_id_after == assignment_id
        assert starts_after == EXPECTED_SNAPSHOT_STARTS
        assert rooms_after == {frozenset({seed.room.id})}
        assert after.snapshot.school_rules is not None
        (assignment,) = after.snapshot.assignments
        choice = after.snapshot.school_rules.rooms_on(assignment.assignment_id, NOW.date())
        assert choice is not None and choice.allowed == frozenset({seed.room.id})
        assert candidate is not None
        assert candidate_digest(candidate) == EXPECTED_SNAPSHOT_DIGEST
    finally:
        await _restore_head(db_session)


async def test_f4_r41_r4_rules_targets_and_marks_keep_their_organization(db_session):
    first = await _seed(db_session, "r4a")
    second = await _seed(db_session, "r4b")
    expected_marks = {}
    for school in (first, second):
        org = school.organization.id
        teacher_id = school.assignment.teacher_id
        slots = (
            await db_session.scalars(
                select(models.Timeslot)
                .where(models.Timeslot.organization_id == org)
                .order_by(models.Timeslot.id)
            )
        ).all()
        monday = next(slot for slot in slots if slot.day_of_week == 0)
        tuesday = next(slot for slot in slots if slot.day_of_week == 1)
        expected_marks[org] = sorted([(monday.id, 1, 2), (tuesday.id, 1, 0)])
        await _constraint(
            db_session, org, "teacher_unavailable", teacher_id=teacher_id, day_of_week=0
        )
        await _constraint(
            db_session,
            org,
            "specific_room",
            class_id=school.class_.id,
            subject_id=school.subject.id,
            room_id=school.room.id,
        )
        await _constraint(
            db_session, org, "teacher_preferred", teacher_id=teacher_id, timeslot_id=monday.id
        )
    await db_session.commit()
    try:
        await _convert(db_session)
        for school, other in ((first, second), (second, first)):
            org = school.organization.id
            teacher_id = school.assignment.teacher_id
            rules = await _rules(db_session, org)
            assert [rule.kind for rule in rules] == ["UNAVAILABLE", "ROOM_REQUIRED"]
            for rule in rules:
                assert rule.organization_id == org
                assert all(target.organization_id == org for target in rule.targets)
            assert _targets(rules[0]) == {("INCLUDE", "teacher", teacher_id)}
            assert _targets(rules[1]) == {
                ("INCLUDE", "class", school.class_.id),
                ("INCLUDE", "subject", school.subject.id),
                ("INCLUDE", "room", school.room.id),
            }
            loaded = await load_school_rules(db_session, org)
            assert {rule.kind for rule in loaded} == {"UNAVAILABLE", "ROOM_REQUIRED"}
            assert all(
                target.id != other.assignment.teacher_id
                for rule in loaded
                for target in rule.targets
                if target.kind.value == "teacher"
            )
            assert await _marks(db_session, org, teacher_id) == expected_marks[org]
    finally:
        await _restore_head(db_session)


async def test_f4_r41_r5_duplicates_merge_and_dead_timeslots_turn_off(db_session):
    seed = await _seed(db_session, "r5")
    org = seed.organization.id
    school_class, subject, teacher_id = seed.class_.id, seed.subject.id, seed.assignment.teacher_id
    building = await db_session.scalar(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == org)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )
    active_grid = models.GridVersion(
        organization_id=org,
        building_id=building.id,
        effective_date=date(2026, 9, 1),
        state=models.GridVersionState.ACTIVE,
    )
    pending_grid = models.GridVersion(
        organization_id=org,
        building_id=building.id,
        effective_date=date(2027, 9, 1),
        state=models.GridVersionState.PENDING,
    )
    rejected_grid = models.GridVersion(
        organization_id=org,
        building_id=building.id,
        effective_date=date(2025, 9, 1),
        state=models.GridVersionState.REJECTED,
    )
    db_session.add_all((active_grid, pending_grid, rejected_grid))
    await db_session.flush()
    active_slot = await _slot(
        db_session, org, 0, time(9), time(9, 50), grid_version_id=active_grid.id
    )
    pending_slot = await _slot(
        db_session, org, 0, time(9), time(9, 50), grid_version_id=pending_grid.id
    )
    rejected_slot = await _slot(
        db_session, org, 4, time(8), time(8, 50), grid_version_id=rejected_grid.id
    )
    pending_only_slot = await _slot(
        db_session, org, 2, time(10), time(10, 50), grid_version_id=pending_grid.id
    )
    for slot in (active_slot, pending_slot, rejected_slot, pending_only_slot):
        await _constraint(
            db_session, org, "teacher_unavailable", teacher_id=teacher_id, timeslot_id=slot.id
        )
    await _constraint(
        db_session,
        org,
        "teacher_unavailable",
        teacher_id=teacher_id,
        constraint_date=date(2026, 9, 15),
        timeslot_id=active_slot.id,
    )
    for slot in (active_slot, pending_slot):
        await _constraint(
            db_session,
            org,
            "lock_time",
            class_id=school_class,
            subject_id=subject,
            timeslot_id=slot.id,
        )
    await db_session.commit()
    try:
        await _convert(db_session)
        rules = await _rules(db_session, org)
        teacher_target = {("INCLUDE", "teacher", teacher_id)}
        assert [_signature(rule) for rule in rules] == [
            ("UNAVAILABLE", [0], None, time(9), time(9, 50), 1, teacher_target),
            ("UNAVAILABLE", [4], None, time(8), time(8, 50), 1, teacher_target),
            ("UNAVAILABLE", [2], None, time(10), time(10, 50), 1, teacher_target),
            ("UNAVAILABLE", None, [date(2026, 9, 15)], time(9), time(9, 50), 1, teacher_target),
            (
                "FIXED_LESSON",
                [0],
                None,
                time(9),
                time(9, 50),
                3,
                {
                    ("INCLUDE", "teacher", teacher_id),
                    ("INCLUDE", "class", school_class),
                    ("INCLUDE", "subject", subject),
                },
            ),
        ]
        assert [rule.status for rule in rules] == [
            "ACTIVE",
            "OFF",
            "TO_CONFIRM",
            "OFF",
            "ACTIVE",
        ]
        for rule in rules:
            validate_rule(school_rule_from_row(rule))
        assert await _count(db_session, CONSTRAINT_TABLE) == 0
    finally:
        await _restore_head(db_session)


async def test_f4_r41_r6_empty_table_converts_nothing(db_session):
    seed = await _seed(db_session, "r6")
    await db_session.commit()
    try:
        await _convert(db_session)
        assert await _count(db_session, models.SchoolRule) == 0
        assert await _count(db_session, models.SchoolRuleTarget) == 0
        assert await _count(db_session, CONSTRAINT_TABLE) == 0
        assert await _count(db_session, models.Availability) == 0
        teacher = await db_session.scalar(
            select(models.Teacher)
            .where(models.Teacher.id == seed.assignment.teacher_id)
            .execution_options(populate_existing=True)
        )
        assert teacher.availability_submitted is False
    finally:
        await _restore_head(db_session)
