"""Lesson blocks, block exceptions and concentrated subjects in the engine (Phase 4 S11).

``_school`` gives building 1 and building 2 different hours and one teacher who
teaches in both with availability marks in only one.
"""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
from time import monotonic

import pytest

from app.scheduler.application.publishing import _rule_outcomes
from app.scheduler.domain.block_shape import AssignmentShape
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    PlanningSnapshot,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.diagnostics import DiagnosisCode, unplaced_cause_map
from app.scheduler.domain.priorities import school_priority_weights
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.rule_primitives import ClassHourRules, SchoolRuleSet
from app.scheduler.domain.rule_shortfalls import schedule_exceptions
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStatus,
    RuleStrength,
    RuleTarget,
    SchoolRule,
    SchoolRuleError,
    TargetKind,
    TargetRole,
    validate_rule,
)
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from app.schemas import SchedulerV1ScheduleExceptionRead
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    MONDAY,
    OWN,
    SHARED,
    SHORT,
    STARTS,
    TZ,
    WEDNESDAY,
    _school,
    _solve,
)

# Class 1 sits in building 1, class 2 in building 2; SHARED teaches both.
JOINT_HOURS = {1: [(SHARED, 8), (OWN, 6)], 2: [(SHARED, 6), (OWN, 4)]}
ONE_OF_EACH = {1: [(SHARED, 14)], 2: [(SHARED, 9)]}
TECHNOLOGICAL = {"block_min": 2, "block_max": 4, "day_max": 4}


def _shapes(snapshot, subjects=None, **values) -> tuple[AssignmentShape, ...]:
    """The values on every assignment of ``subjects`` (the subject id is the teacher id)."""
    return tuple(
        AssignmentShape(row.assignment_id, **values)
        for row in snapshot.assignments
        if subjects is None or row.subject_id in subjects
    )


def _ruled(snapshot, shapes, rules=(), periods=(), hours=None) -> PlanningSnapshot:
    days = tuple(sorted({period.school_date for period in periods}))
    scope = RuleScope(
        timezone_name=TZ,
        dates=days,
        assignments=snapshot.assignments,
        building_on=lambda class_id, day: None,
        has_buildings=False,
        class_hours=hours,
        block_shapes=tuple(shapes),
    )
    translated = translate_rules(rules, scope).school_rules
    return replace(snapshot, school_rules=translated)


def _exception(params, *, teachers=(), classes=(), subjects=(), identity=5, **when) -> SchoolRule:
    targets = [
        RuleTarget(kind, row, TargetRole.INCLUDE)
        for kind, rows in (
            (TargetKind.TEACHER, teachers),
            (TargetKind.CLASS, classes),
            (TargetKind.SUBJECT, subjects),
        )
        for row in rows
    ]
    return SchoolRule(
        kind=RuleKind.BLOCK_EXCEPTION,
        targets=tuple(targets),
        target_count=len(targets),
        strength=RuleStrength.HARD,
        status=RuleStatus.ACTIVE,
        params=params,
        id=identity,
        **when,
    )


def _index(lesson) -> int:
    """The place of the lesson in the grid of its building; neighbours differ by one."""
    for starts in STARTS.values():
        minutes = lesson.period.start_local.hour * 60 + lesson.period.start_local.minute
        if minutes in starts:
            return starts.index(minutes)
    raise AssertionError("A lesson outside the grid.")


def _runs(candidate) -> dict[tuple[int, object], list[int]]:
    """``{(assignment, date): [block lengths]}``, read straight from the hours."""
    days: dict[tuple[int, object], list[int]] = defaultdict(list)
    for lesson in candidate.lessons:
        days[(lesson.assignment_id, lesson.period.school_date)].append(_index(lesson))
    found = {}
    for key, rows in days.items():
        lengths, previous = [], None
        for index in sorted(rows):
            if previous is not None and index == previous + 1:
                lengths[-1] += 1
            else:
                lengths.append(1)
            previous = index
        found[key] = lengths
    return found


def _valid(snapshot, candidate) -> CandidateSchedule:
    assert candidate is not None
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    _totals(snapshot, candidate)
    return candidate


def _totals(snapshot, candidate) -> None:
    given: dict[int, int] = defaultdict(int)
    for row in (*candidate.lessons, *candidate.unplaced):
        given[row.assignment_id] += getattr(row, "credit_minutes", None) or row.minutes
    assert dict(given) == {
        row.assignment_id: sum(module.required_minutes for module in row.modules)
        for row in snapshot.assignments
    }


def _constructive(snapshot, periods) -> CandidateSchedule:
    return _valid(
        snapshot,
        construct_schedule(snapshot, periods, allow_partial=True, deadline=monotonic() + 120),
    )


def _recovery(snapshot, periods) -> CandidateSchedule:
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    return _valid(
        updated,
        construct_recovery(updated, periods, allow_partial=True, deadline=monotonic() + 120),
    )


ROUTES = pytest.mark.parametrize(
    "build", [_constructive, _solve, _recovery], ids=["constructive", "cp", "recovery"]
)


@ROUTES
def test_r08_five_hours_are_three_and_two(build) -> None:
    """F4-R08: never 4+1 and never five in a row."""
    snapshot, periods = _school({1: [(SHARED, 5)]}, None, weeks=1)
    snapshot = _ruled(snapshot, _shapes(snapshot, **TECHNOLOGICAL, single_shift=True), (), periods)

    candidate = build(snapshot, periods)

    assert not candidate.unplaced
    assert sorted(_runs(candidate).values()) == [[2], [3]]


@ROUTES
def test_r09_last_single_hour_is_given_and_listed(build) -> None:
    """F4-R09: a module with one hour left is taught alone, with no error."""
    snapshot, periods = _school({2: [(SHARED, 1)]}, None, weeks=1)
    snapshot = _ruled(snapshot, _shapes(snapshot, **TECHNOLOGICAL), (), periods)

    candidate = build(snapshot, periods)

    assert not candidate.unplaced
    day = candidate.lessons[0].period.school_date
    assert [
        (row.kind, row.class_id, row.day, row.minutes)
        for row in schedule_exceptions(snapshot, candidate)
    ] == [("SHORT_BLOCK", 2, day, 60)]


@ROUTES
@pytest.mark.parametrize(
    ("values", "longest_run", "most_a_day"),
    [({"block_max": 2}, 2, 8), ({"day_max": 3}, 3, 3)],
    ids=["block_max", "block_day_max"],
)
def test_block_limits(build, values, longest_run, most_a_day) -> None:
    snapshot, periods = _school(ONE_OF_EACH, None, weeks=2)
    snapshot = _ruled(snapshot, _shapes(snapshot, **values), (), periods)

    candidate = build(snapshot, periods)

    days = _runs(candidate).values()
    assert not candidate.unplaced
    assert max(max(rows) for rows in days) <= longest_run
    assert max(sum(rows) for rows in days) <= most_a_day


@ROUTES
def test_single_shift_keeps_one_side_of_lunch(build) -> None:
    lunch = ClassHourRules(lunch_turns=((1, ((750, 810),)),))
    snapshot, periods = _school({1: [(SHARED, 12)]}, None, weeks=1)
    snapshot = _ruled(
        snapshot, _shapes(snapshot, single_shift=True, day_max=6), (), periods, hours=lunch
    )

    candidate = build(snapshot, periods)

    for lesson_day in _runs(candidate):
        starts = [
            row.period.start_local.hour * 60 + row.period.start_local.minute
            for row in candidate.lessons
            if (row.assignment_id, row.period.school_date) == lesson_day
        ]
        ends = [start + 60 for start in starts]
        assert max(ends) <= 750 or min(starts) >= 810


@ROUTES
def test_r25_concentrated_classes_are_taught_in_turn(build) -> None:
    """F4-R25: fewest hours first, and the next one only after the last lesson."""
    hours = {1: [(SHARED, 9)], 2: [(SHARED, 6)], 3: [(SHARED, 12)]}
    snapshot, periods = _school(hours, None, weeks=4)
    snapshot = _ruled(snapshot, _shapes(snapshot, concentrated=True), (), periods)

    candidate = build(snapshot, periods)

    first, second, third = (200 + SHARED, 100 + SHARED, 300 + SHARED)
    spans = {
        identity: (
            min(row.period.start_utc for row in candidate.lessons if row.assignment_id == identity),
            max(row.period.end_utc for row in candidate.lessons if row.assignment_id == identity),
        )
        for identity in (first, second, third)
    }
    assert not candidate.unplaced
    assert spans[first][1] <= spans[second][0]
    assert spans[second][1] <= spans[third][0]


def test_r37_an_incomplete_first_class_does_not_block_the_next() -> None:
    """F4-R37: the second still gets every hour after the last lesson of the first."""
    # Class 1 has common time on Monday of the first week only.
    snapshot, periods = _school({1: [(SHARED, 10)], 3: [(SHARED, 12)]}, None, weeks=3)
    open_hours = {period for period in periods if period.school_date == MONDAY}
    snapshot = replace(
        snapshot,
        unavailable=(
            *snapshot.unavailable,
            *_closed_class(1, (row for row in periods if row not in open_hours)),
        ),
    )
    concentrated = _ruled(snapshot, _shapes(snapshot, concentrated=True), (), periods)

    plain = _constructive(snapshot, periods)
    candidate = _constructive(concentrated, periods)

    first = [row for row in candidate.lessons if row.assignment_id == 100 + SHARED]
    second = [row for row in candidate.lessons if row.assignment_id == 300 + SHARED]
    assert sum(row.credit_minutes for row in second) == 12 * 60
    assert max(row.period.end_utc for row in first) <= min(row.period.start_utc for row in second)
    assert sum(row.minutes for row in candidate.unplaced) == sum(
        row.minutes for row in plain.unplaced
    )


def _closed_class(class_id, periods):
    return tuple(Unavailability(UnavailableResource.CLASS, class_id, period) for period in periods)


def test_r42_no_values_keeps_the_digest_and_the_dict() -> None:
    """F4-R42."""
    snapshot, periods = _school(JOINT_HOURS, ClassHourRules(max_day_minutes=420))
    plain = snapshot.school_rules
    same = _ruled(snapshot, (), (), periods, hours=plain.class_hours).school_rules

    assert same.to_dict() == plain.to_dict()
    assert "block_rules" not in same.to_dict()
    assert same.cache_text() == plain.cache_text()


def test_rules_survive_serialization() -> None:
    snapshot, periods = _school(JOINT_HOURS, None, weeks=1)
    rule = _exception({"block_max": 7}, teachers=[SHARED], dates=(MONDAY,))
    rules = _ruled(snapshot, _shapes(snapshot, **TECHNOLOGICAL), (rule,), periods).school_rules

    assert SchoolRuleSet.from_dict(rules.to_dict()) == rules


@pytest.mark.parametrize(
    ("when", "days"),
    [
        ({"dates": (WEDNESDAY,)}, {WEDNESDAY}),
        ({"weekdays": (2,)}, {WEDNESDAY, WEDNESDAY + timedelta(days=7)}),
    ],
    ids=["date", "weekday"],
)
def test_exception_changes_exactly_its_days(when, days) -> None:
    snapshot, periods = _school({1: [(SHARED, 14)]}, None, weeks=2)
    rule = _exception({"block_max": 7}, teachers=[SHARED], classes=[1], **when)
    rules = _ruled(snapshot, _shapes(snapshot, **TECHNOLOGICAL), (rule,), periods).school_rules

    limits = {
        period.school_date: rules.block_rules.limits_on(100 + SHARED, period.school_date)
        for period in periods
    }
    changed = {day for day, row in limits.items() if (row.block_max, row.day_max) == (7, 7)}
    assert changed == days
    assert {(row.block_max, row.day_max) for day, row in limits.items() if day not in days} == {
        (4, 4)
    }


@ROUTES
def test_exception_allows_one_long_day(build) -> None:
    """Seven hours in a row only on the excepted date."""
    snapshot, periods = _school({2: [(SHARED, 7)]}, None, weeks=1)
    open_day = [period for period in periods if period.school_date == WEDNESDAY]
    snapshot = replace(
        snapshot,
        unavailable=(
            *snapshot.unavailable,
            *_closed_class(2, (row for row in periods if row not in open_day)),
        ),
    )
    shapes = _shapes(snapshot, **TECHNOLOGICAL)
    rule = _exception({"block_max": 7}, classes=[2], dates=(WEDNESDAY,))

    without = build_partial(_ruled(snapshot, shapes, (), periods), periods, build)
    candidate = build(_ruled(snapshot, shapes, (rule,), periods), periods)

    assert sum(row.minutes for row in without.unplaced) == 3 * 60
    assert list(_runs(candidate).values()) == [[7]]


def build_partial(snapshot, periods, build):
    """The CP route only returns complete timetables; partial ones are the constructive's."""
    return (_constructive if build is _solve else build)(snapshot, periods)


def test_exceptions_merge_to_the_most_permissive_and_need_block_values() -> None:
    snapshot, periods = _school(JOINT_HOURS, None, weeks=1)
    rules = (
        _exception({"block_min": 2, "block_max": 5}, teachers=[SHARED], identity=1),
        _exception({"block_min": 1, "block_single_shift": False}, classes=[1], identity=2),
    )
    shapes = _shapes(snapshot, {SHARED}, block_min=3, block_max=4, single_shift=True)

    translated = _ruled(snapshot, shapes, rules, periods).school_rules.block_rules

    limits = translated.limits_on(100 + SHARED, MONDAY)
    assert (limits.block_min, limits.block_max, limits.single_shift) == (1, 5, False)
    assert translated.limits_on(100 + OWN, MONDAY) is None


@pytest.mark.parametrize(
    ("targets", "params", "when", "code"),
    [
        ({}, {"block_max": 5}, {}, "TARGET_REQUIRED"),
        ({"subjects": [1]}, {"block_max": 5}, {}, "TARGET_REQUIRED"),
        ({"teachers": [1]}, {}, {}, "PARAM_INVALID"),
        ({"teachers": [1]}, {"block_max": 13}, {}, "PARAM_INVALID"),
        ({"teachers": [1]}, {"block_min": 3, "block_max": 2}, {}, "PARAM_INVALID"),
        ({"teachers": [1]}, {"block_single_shift": True}, {}, "PARAM_INVALID"),
    ],
)
def test_block_exception_validation(targets, params, when, code) -> None:
    with pytest.raises(SchoolRuleError) as error:
        validate_rule(_exception(params, **targets, **when))
    assert error.value.code == code


def test_validator_reports_hard_breaches_and_unplaced_cause() -> None:
    snapshot, periods = _school({1: [(SHARED, 6)]}, None, weeks=1)
    free = _constructive(snapshot, periods)
    one_day = _ruled(snapshot, _shapes(snapshot, day_max=1), (), periods)

    report = validate_candidate(one_day, free)

    assert {row.code for row in report.violations} == {ValidationViolationCode.BLOCK_SHAPE}

    candidate = _constructive(one_day, periods)

    assert sum(row.minutes for row in candidate.unplaced) == 60
    assert set(unplaced_cause_map(one_day, candidate, periods).values()) == {
        DiagnosisCode.BLOCK_SHAPE
    }


def test_update_keeps_a_published_run_above_the_maximum() -> None:
    """F4-I03: published lessons never break a new rule, and nothing is added to them."""
    snapshot, periods = _school({1: [(SHARED, 8)]}, None, weeks=1)
    monday = tuple(period for period in periods if period.school_date == MONDAY)
    free = _constructive(snapshot, periods)
    published = tuple(row for row in free.lessons if row.period.school_date == MONDAY)[:5]
    assert [row.period for row in published] == list(monday[:5])
    updated = replace(
        _ruled(snapshot, _shapes(snapshot, block_max=2), (), periods),
        protected_lessons=published,
    )

    candidate = _recovery(updated, periods)

    assert _runs(candidate)[(100 + SHARED, MONDAY)][0] == 5
    assert not candidate.unplaced


def _short_day_school(**changes):
    """Class-hour limits, the short day and a shared teacher across both buildings."""
    hours = ClassHourRules(max_day_minutes=420, max_week_minutes=2100, short_day=SHORT)
    return _school(JOINT_HOURS, hours, weeks=3, wednesday_in_two=True, **changes)


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
def test_seeded_schools_break_no_hard_limit(build, seed) -> None:
    random_ = random.Random(seed)
    hours = {
        class_id: [
            (teacher, random_.randrange(5, 25))
            for teacher in (SHARED, OWN, 11)
            if teacher == SHARED or random_.random() < 0.7
        ]
        for class_id in (1, 2, 3)
    }
    rules = ClassHourRules(
        max_day_minutes=420,
        max_week_minutes=2100,
        short_day=SHORT if seed % 2 else None,
    )
    snapshot, periods = _school(hours, rules, weeks=4)
    low = random_.randrange(1, 4)
    high = low + random_.randrange(0, 3)
    shapes = _shapes(
        snapshot,
        block_min=low,
        block_max=high,
        day_max=high + random_.randrange(0, 2),
        single_shift=bool(seed % 3),
        concentrated=seed % 2 == 0,
    )
    exception = _exception(
        {"block_max": high + 2}, teachers=[SHARED], weekdays=(random_.randrange(5),)
    )
    snapshot = _ruled(snapshot, shapes, (exception,), periods, hours=rules)

    candidate = build(snapshot, periods)
    compacted = compact_class_days(snapshot, candidate, school_priority_weights())

    _valid(snapshot, compacted)


@pytest.mark.parametrize("joint_hours", [6, 10])
@pytest.mark.parametrize("maximum", [None, 300], ids=["no-teacher-max", "teacher-max"])
@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
def test_the_day_repair_keeps_the_blocks_of_a_joint_lesson(build, joint_hours, maximum) -> None:
    """Short days make the repair move and borrow lessons out of the joint blocks."""
    snapshot, periods = _school({1: [(OWN, 8)], 2: [(SHARED, 2)], 3: [(OWN + 1, 8)]}, None, weeks=3)
    joint = Assignment(
        assignment_id=190,
        class_ids=(1, 3),
        subject_id=50,
        teacher_id=SHARED,
        eligible_room_ids=frozenset({301}),
        modules=(ModuleRequirement(190, 1, joint_hours * 60),),
    )
    snapshot = replace(snapshot, assignments=(*snapshot.assignments, joint))
    hours = ClassHourRules(max_day_minutes=420, max_week_minutes=2100, short_day=SHORT)
    rules = ()
    if maximum:
        rules = (
            SchoolRule(
                kind=RuleKind.TEACHER_HOURS,
                targets=(RuleTarget(TargetKind.TEACHER, SHARED, TargetRole.INCLUDE),),
                target_count=1,
                strength=RuleStrength.HARD,
                status=RuleStatus.ACTIVE,
                params={"max_minutes": maximum},
                id=9,
            ),
        )
    shapes = _shapes(snapshot, block_min=2, block_max=2, day_max=2)
    snapshot = _ruled(snapshot, shapes, rules, periods, hours=hours)

    candidate = build(snapshot, periods)

    assert max(sum(lengths) for lengths in _runs(candidate).values()) <= 2


def test_the_proposal_row_of_a_short_block_names_the_subject() -> None:
    snapshot, periods = _school({2: [(SHARED, 1)]}, None, weeks=1)
    shapes = _shapes(snapshot, subject_name="Torno", **TECHNOLOGICAL)
    snapshot = _ruled(snapshot, shapes, (), periods)

    rows = _rule_outcomes(snapshot, _constructive(snapshot, periods))["exceptions"]

    read = [SchedulerV1ScheduleExceptionRead.model_validate(row) for row in rows]
    assert [(row.kind, row.class_id, row.minutes, row.subject_name) for row in read] == [
        ("SHORT_BLOCK", 2, 60, "Torno")
    ]
    assert "Torno" not in str(snapshot.school_rules.to_dict())


@ROUTES
def test_later_walks_keep_the_module_order(build) -> None:
    """Blocks of three leave hours for a later walk, which books earlier times."""
    snapshot, periods = _school(ONE_OF_EACH, None, weeks=4)
    split = tuple(
        replace(
            row,
            modules=tuple(
                ModuleRequirement(row.assignment_id * 100 + n, n, 60)
                for n in range(1, sum(m.required_minutes for m in row.modules) // 60 + 1)
            ),
        )
        for row in snapshot.assignments
    )
    snapshot = replace(snapshot, assignments=split)
    shapes = _shapes(snapshot, block_min=3, block_max=3, day_max=3)

    candidate = build(_ruled(snapshot, shapes, (), periods), periods)

    assert not candidate.unplaced
    report = validate_candidate(_ruled(snapshot, shapes, (), periods), candidate)
    assert report.violations == ()


@ROUTES
def test_lessons_given_today_count_for_the_day_maximum(build) -> None:
    """An update at midday: today's morning is history, not a lesson of the snapshot."""
    snapshot, periods = _school({2: [(SHARED, 2)]}, None, weeks=1)
    snapshot = _ruled(snapshot, _shapes(snapshot, day_max=2), (), periods)
    today = min(period.school_date for period in periods)
    identity = snapshot.assignments[0].assignment_id
    given = tuple((identity, today, minute, minute + 50) for minute in (0, 60))
    blocks = replace(snapshot.school_rules.block_rules, given=given)
    snapshot = replace(snapshot, school_rules=replace(snapshot.school_rules, block_rules=blocks))

    candidate = build(snapshot, periods)

    assert not candidate.unplaced
    assert today not in {lesson.period.school_date for lesson in candidate.lessons}
    assert type(blocks).from_dict(blocks.to_dict()) == blocks
