"""Lesson blocks, block exceptions and concentrated subjects in the engine (Phase 4 S11).

``_school`` gives building 1 and building 2 different hours and one teacher who
teaches in both with availability marks in only one.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import time, timedelta
from itertools import combinations, pairwise
from time import monotonic

import pytest

from app.scheduler.application.publishing import _rule_outcomes
from app.scheduler.domain.block_gate import BlockGate
from app.scheduler.domain.block_shape import AssignmentShape, BlockException, BlockRules
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
    continuous_break_minutes,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    concentration_chains,
    validate_candidate,
)
from app.scheduler.domain.class_day_gaps import class_day_gap_worsened
from app.scheduler.domain.diagnostics import DiagnosisCode, unplaced_cause_map
from app.scheduler.domain.priorities import (
    DEFAULT_LEVELS,
    PriorityWeights,
    school_priority_weights,
)
from app.scheduler.domain.projection import (
    ModuleRequirement,
    ModuleSlice,
    UnplacedModule,
)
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
from app.scheduler.infrastructure import constructive, recovery_construction
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.class_day_repair import repair_class_days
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

    assert not candidate.unplaced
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


# Review of S11: each test below failed before its fix.


def _clock(minutes: int) -> time:
    return time(minutes // 60, minutes % 60)


def _starts(lesson) -> int:
    return lesson.period.start_local.hour * 60 + lesson.period.start_local.minute


def _lesson(identity, period, *, number, position=0, room=None) -> ScheduledLesson:
    """A one-hour lesson; ``position`` is its place among the module's hours."""
    class_id = identity // 100
    return ScheduledLesson(
        lesson_id=number,
        assignment_id=identity,
        period=period,
        room_id=room or 300 + class_id,
        credit_minutes=60,
        slices=(ModuleSlice(number, identity, position * 60, 60),),
    )


def _at(periods, offset: int, start: int, building: int = 1):
    day = MONDAY + timedelta(days=offset)
    return next(
        row
        for row in periods
        if row.school_date == day
        and row.building_id == building
        and row.start_local.hour * 60 + row.start_local.minute == start
    )


def _teacher_only(snapshot, periods, teacher, keep) -> PlanningSnapshot:
    """The teacher may only teach the periods ``keep`` accepts."""
    closed = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for period in periods
        if not keep(period)
    )
    return replace(snapshot, unavailable=(*snapshot.unavailable, *closed))


def _short_minutes(snapshot, candidate, class_id) -> int:
    return sum(
        row.minutes
        for row in schedule_exceptions(snapshot, candidate)
        if (row.kind, row.class_id) == ("SHORT_BLOCK", class_id)
    )


@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
def test_a_module_with_given_minutes_keeps_its_module_order_with_blocks(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 6)]}, None, weeks=1)
    identity = snapshot.assignments[0].assignment_id
    modules = (ModuleRequirement(1, 1, 180), ModuleRequirement(2, 2, 180))
    snapshot = replace(
        snapshot,
        assignments=(replace(snapshot.assignments[0], modules=modules),),
        executed_minutes={identity: {1: 180}},
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, block_min=2), (), periods)
    updated = snapshot
    if build is _recovery:
        updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
        candidate = construct_recovery(
            updated, periods, allow_partial=True, deadline=monotonic() + 120
        )
    else:
        candidate = construct_schedule(
            snapshot, periods, allow_partial=True, deadline=monotonic() + 120
        )

    assert candidate is not None
    assert validate_candidate(updated, candidate).violations == ()
    assert {row.module_id for lesson in candidate.lessons for row in lesson.slices} == {2}


@ROUTES
def test_a_block_preference_never_costs_hours(build) -> None:
    """One free hour a day, six hours and a minimum of two: all six are given."""
    snapshot, periods = _school({1: [(SHARED, 6)]}, None, weeks=2)
    snapshot = _teacher_only(snapshot, periods, SHARED, lambda row: _starts_at(row) == 540)
    snapshot = _ruled(snapshot, _shapes(snapshot, block_min=2), (), periods)

    candidate = build(snapshot, periods)

    assert not candidate.unplaced
    assert _short_minutes(snapshot, candidate, 1) == 360


def _starts_at(period) -> int:
    return period.start_local.hour * 60 + period.start_local.minute


@pytest.mark.parametrize(
    ("indexes", "maximum", "hours"),
    [((0, 1, 4, 5), 2, 20), ((0, 2), 1, 10)],
    ids=["two-runs", "split-by-a-free-hour"],
)
def test_the_weekly_cap_reads_each_run_of_the_day(indexes, maximum, hours) -> None:
    snapshot, periods = _school({1: [(SHARED, hours)]}, None, weeks=1)
    open_starts = {STARTS[1][index] for index in indexes}
    snapshot = _teacher_only(snapshot, periods, SHARED, lambda row: _starts_at(row) in open_starts)
    snapshot = _ruled(snapshot, _shapes(snapshot, block_max=maximum), (), periods)

    candidate = _solve(snapshot, periods)

    assert not candidate.unplaced


@pytest.mark.parametrize(("hours", "distributed"), [(24, True), (25, False)])
def test_the_weekly_cap_knows_the_single_shift(hours, distributed) -> None:
    """The larger side of the 12:30 turn holds five hours a day, four on the short one."""
    lunch = ClassHourRules(lunch_turns=((1, ((750, 810),)),))
    snapshot, periods = _school({1: [(SHARED, hours)]}, None, weeks=1)
    snapshot = _ruled(snapshot, _shapes(snapshot, single_shift=True), (), periods, hours=lunch)

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)

    assert (plan.distribution is not None) is distributed


@ROUTES
def test_a_residue_of_a_concentrated_class_does_not_break_up_the_next(build) -> None:
    """The first class ends on a single hour; the second still gets whole blocks."""
    snapshot, periods = _school({1: [(SHARED, 5)], 3: [(SHARED, 6)]}, None, weeks=3)
    snapshot = _teacher_only(
        snapshot,
        periods,
        SHARED,
        lambda row: (
            _starts_at(row) == 540 or (_starts_at(row) == 610 and row.school_date.weekday() != 0)
        ),
    )
    shapes = _shapes(snapshot, block_min=2, block_max=2, day_max=2, concentrated=True)
    snapshot = _ruled(snapshot, shapes, (), periods)

    candidate = build(snapshot, periods)

    assert not candidate.unplaced
    assert _short_minutes(snapshot, candidate, 3) == 0


def test_an_update_keeps_the_published_lessons_of_the_next_concentrated_class() -> None:
    """One lost lesson of the first class does not send the second class elsewhere."""
    snapshot, periods = _school({1: [(SHARED, 2)], 3: [(SHARED, 3)]}, None, weeks=1)
    first, second = 100 + SHARED, 300 + SHARED
    published = (
        _lesson(first, _at(periods, 0, 540), number=101, position=0),
        _lesson(first, _at(periods, 0, 610), number=102, position=1),
        _lesson(second, _at(periods, 1, 540), number=201, position=0),
        _lesson(second, _at(periods, 1, 610), number=202, position=1),
        _lesson(second, _at(periods, 2, 540), number=203, position=2),
    )
    lost = Unavailability(UnavailableResource.CLASS, 1, _at(periods, 0, 610))
    snapshot = replace(
        snapshot, baseline_lessons=published, unavailable=(*snapshot.unavailable, lost)
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, concentrated=True), (), periods)

    candidate = _recovery(snapshot, periods)

    assert not candidate.unplaced
    assert {row.period for row in candidate.lessons if row.assignment_id == second} == {
        row.period for row in published if row.assignment_id == second
    }


def test_a_block_does_not_take_an_evitar_hour() -> None:
    snapshot, periods = _school({1: [(SHARED, 2)]}, None, weeks=1)
    avoided = _at(periods, 0, 610)
    snapshot = replace(
        snapshot,
        soft_unavailable=(Unavailability(UnavailableResource.TEACHER, SHARED, avoided),),
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, block_min=2, block_max=2), (), periods)

    candidate = _recovery(snapshot, periods)

    assert not candidate.unplaced
    assert avoided not in {row.period for row in candidate.lessons}


@pytest.mark.parametrize("minimum", [30, 60, 120])
def test_a_block_continuation_cannot_add_a_class_gap_the_lunch_check_admits(minimum) -> None:
    """Every class day: the lesson after an admitted one is admitted or takes the lunch."""
    slots = tuple(GridSlot(0, _clock(start), _clock(start + 60)) for start in STARTS[1])
    hours = [(start, start + 60) for start in STARTS[1]]
    lunch = LunchRule(_clock(690), _clock(900), minimum)

    def worsens(booked, hour) -> bool:
        return class_day_gap_worsened((booked,), hour, slots, lunch)

    for size in range(6):
        for booked in combinations(hours, size):
            for first, second in pairwise(hours):
                day = (*booked, first)
                if first in booked or second in booked or worsens(booked, first):
                    continue
                if continuous_break_minutes((*day, second), lunch) >= minimum:
                    assert not worsens(day, second), (booked, first)


@pytest.mark.parametrize(
    ("values", "minimum"),
    [({"block_min": 6}, 4), ({"day_max": 1}, 1)],
    ids=["only-a-minimum", "only-a-day-maximum"],
)
def test_an_exception_never_leaves_the_minimum_above_a_maximum(values, minimum) -> None:
    rules = BlockRules(
        (AssignmentShape(1, **TECHNOLOGICAL),), (BlockException(1, (MONDAY,), **values),)
    )

    assert rules.limits_on(1, MONDAY).block_min == minimum


def _joint_turns_school():
    """A joint lesson whose classes resolve to different lunch turns."""
    snapshot, periods = _school({1: [(OWN, 3)]}, None, weeks=1)
    joint = Assignment(
        assignment_id=190,
        class_ids=(1, 3),
        subject_id=50,
        teacher_id=SHARED,
        eligible_room_ids=frozenset({301}),
        modules=(ModuleRequirement(190, 1, 120),),
    )
    snapshot = replace(
        snapshot, assignments=(*snapshot.assignments, joint), class_building_ids={1: 1}
    )
    turns = ClassHourRules(lunch_turns=((1, ((750, 810),)), (None, ((610, 680),))))
    shapes = (AssignmentShape(190, single_shift=True),)
    return _ruled(snapshot, shapes, (), periods, hours=turns), periods


def _joint(periods, offset, start, *, number, position=0) -> ScheduledLesson:
    return _lesson(190, _at(periods, offset, start), number=number, position=position, room=301)


def test_single_shift_of_a_joint_lesson_follows_every_class() -> None:
    snapshot, periods = _joint_turns_school()
    lessons = (_joint(periods, 0, 540, number=1), _joint(periods, 0, 680, number=2, position=1))

    report = validate_candidate(snapshot, CandidateSchedule(lessons=lessons))

    assert ValidationViolationCode.BLOCK_SHAPE in {row.code for row in report.violations}


def test_the_day_repair_moves_a_joint_lesson_within_every_turn() -> None:
    snapshot, periods = _joint_turns_school()
    own = 100 + OWN
    lessons = (
        _joint(periods, 0, 540, number=1),
        _lesson(own, _at(periods, 1, 540), number=3),
        _lesson(own, _at(periods, 2, 960), number=4, position=1),
        _lesson(own, _at(periods, 2, 1030), number=5, position=2),
        _joint(periods, 0, 750, number=2, position=1),
    )

    candidate = repair_class_days(snapshot, periods, CandidateSchedule(lessons=lessons))

    assert _at(periods, 0, 750) not in {row.period for row in candidate.lessons}
    assert len(candidate.lessons) == len(lessons)
    assert validate_candidate(snapshot, candidate).violations == ()


def test_the_day_repair_borrows_the_lesson_that_leaves_no_short_block() -> None:
    hours = ClassHourRules(short_day=SHORT)
    snapshot, periods = _school({1: [(SHARED, 4), (OWN, 4), (11, 2)]}, hours, weeks=1)
    snapshot = _teacher_only(snapshot, periods, 11, lambda row: row.school_date == MONDAY)
    snapshot = _ruled(snapshot, _shapes(snapshot, block_min=2), (), periods, hours=hours)
    four, pairs, monday = 100 + SHARED, 100 + OWN, 111
    lessons = (
        _lesson(monday, _at(periods, 0, 540), number=1),
        _lesson(monday, _at(periods, 0, 610), number=2, position=1),
        *(
            _lesson(four, _at(periods, 1, start), number=10 + index, position=index)
            for index, start in enumerate(STARTS[1][:4])
        ),
        *(
            _lesson(pairs, _at(periods, 2, start), number=20 + index, position=index)
            for index, start in enumerate((540, 610, 750, 820))
        ),
    )

    candidate = repair_class_days(snapshot, periods, CandidateSchedule(lessons=lessons))

    wednesday = WEDNESDAY
    assert sorted(
        _starts(row) for row in candidate.lessons if row.period.school_date == wednesday
    ) == [540, 610, 750, 820]


def test_a_future_protected_lesson_does_not_start_a_concentrated_class() -> None:
    """A lesson the stability window holds is not taught yet: the order cannot move with time."""
    snapshot, periods = _school({1: [(SHARED, 9)], 3: [(SHARED, 6)]}, None, weeks=2)
    first, second = 300 + SHARED, 100 + SHARED
    protected = _lesson(second, _at(periods, 1, 540), number=1)
    before = protected.period.start_utc - timedelta(hours=1)
    snapshot = _ruled(
        replace(snapshot, protected_lessons=(protected,), now_utc=before),
        _shapes(snapshot, concentrated=True),
        (),
        periods,
    )

    assert concentration_chains(snapshot) == ((first, second),)
    started = replace(snapshot, now_utc=protected.period.start_utc)
    assert concentration_chains(started) == ((second, first),)


def test_the_block_cause_needs_every_free_hour_to_be_refused() -> None:
    snapshot, periods = _school({1: [(SHARED, 2)]}, None, weeks=1)
    snapshot = _ruled(snapshot, _shapes(snapshot, day_max=1), (), periods)
    identity = 100 + SHARED
    one = CandidateSchedule(
        lessons=(_lesson(identity, _at(periods, 0, 540), number=1),),
        unplaced=(UnplacedModule(identity, identity, 60),),
    )

    causes = unplaced_cause_map(snapshot, one, periods)

    assert set(causes.values()) == {DiagnosisCode.INSUFFICIENT_INTERSECTION}


def test_an_update_in_the_middle_of_the_year_turns_concentration_on() -> None:
    """Published hours that break blocks and order stay where they are facts."""
    snapshot, periods = _school({1: [(SHARED, 9)], 3: [(SHARED, 9)]}, None, weeks=3)
    first, second = 100 + SHARED, 300 + SHARED
    published = tuple(
        _lesson(
            identity,
            _at(periods, day, start),
            number=identity * 10 + day * 2 + index,
            position=day * 2 + index,
        )
        for identity, starts in ((first, (540, 610)), (second, (680, 750)))
        for day in (0, 1, 2, 3, 4)
        for index, start in enumerate(starts)
        if (day, index) != (4, 1)
    )
    started = tuple(row for row in published if row.period.school_date == MONDAY)
    window = tuple(row for row in published if row.period.school_date == MONDAY + timedelta(days=1))
    snapshot = replace(
        snapshot,
        baseline_lessons=published,
        protected_lessons=(*started, *window),
        now_utc=_at(periods, 0, 1030).start_utc,
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, block_max=1, concentrated=True), (), periods)

    candidate = _recovery(snapshot, periods)

    assert not candidate.unplaced
    assert {(row.lesson_id, row.period) for row in (*started, *window)} <= {
        (row.lesson_id, row.period) for row in candidate.lessons
    }


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
def test_seeded_hours_left_unplaced_match_the_best_possible(build, seed) -> None:
    """One class and teacher: each run of free hours holds ``n - n // (max + 1)`` lessons."""
    random_ = random.Random(seed)
    maximum = random_.randrange(1, 5)
    day_max = random_.randrange(maximum, maximum + 3)
    open_hours = {(day, start) for day in range(5) for start in STARTS[1] if random_.random() < 0.6}
    hours = random_.randrange(5, 30)
    best = 0
    for day in range(5):
        run, held = 0, 0
        for start in (*STARTS[1], None):
            if start is not None and (day, start) in open_hours:
                run += 1
                continue
            held, run = held + run - run // (maximum + 1), 0
        best += min(held, day_max)
    snapshot, periods = _school({1: [(OWN, hours)]}, None, weeks=1)
    snapshot = _teacher_only(
        snapshot,
        periods,
        OWN,
        lambda row: (row.school_date.weekday(), _starts_at(row)) in open_hours,
    )
    shapes = _shapes(
        snapshot,
        block_min=random_.randrange(1, maximum + 1),
        block_max=maximum,
        day_max=day_max,
    )
    snapshot = _ruled(snapshot, shapes, (), periods)

    candidate = build(snapshot, periods)

    assert sum(row.minutes for row in candidate.unplaced) == max(0, hours - best) * 60


# Speed at full size: a later block walk costs what can still gain, not the whole school.


def _spy_walks(monkeypatch) -> list[bool]:
    """Whether each block walk started, in order, asks for whole blocks."""
    walks: list[bool] = []
    real = BlockGate.start_walk

    def start_walk(self, strict, *, last):
        walks.append(strict)
        real(self, strict, last=last)

    monkeypatch.setattr(BlockGate, "start_walk", start_walk)
    return walks


def _two_teacher_school():
    """SHARED fills whole blocks; OWN has one free hour a day, so blocks hold it back."""
    snapshot, periods = _school({1: [(SHARED, 4)], 3: [(OWN, 4)]}, None, weeks=2)
    snapshot = _teacher_only(snapshot, periods, OWN, lambda row: _starts_at(row) == 540)
    return _ruled(snapshot, _shapes(snapshot, block_min=2), (), periods), periods


@pytest.mark.parametrize(
    ("module", "name", "build"),
    [
        (constructive, "_ConstructionPass", _constructive),
        (recovery_construction, "_RecoveryPass", _recovery),
    ],
    ids=["constructive", "recovery"],
)
def test_a_later_walk_visits_only_what_a_block_held_back(monkeypatch, module, name, build):
    snapshot, periods = _two_teacher_school()
    walks = _spy_walks(monkeypatch)
    later: set = set()
    cls = getattr(module, name)
    real = cls.period_options

    def period_options(self, period, served=None):
        if len(walks) > 1:
            later.add(period)
        return real(self, period, served)

    monkeypatch.setattr(cls, "period_options", period_options)

    candidate = build(snapshot, periods)

    assert not candidate.unplaced
    assert later
    assert {_starts_at(period) for period in later} == {540}


@pytest.mark.parametrize(
    ("module", "name", "build"),
    [
        (constructive, "_ConstructionPass", _constructive),
        (recovery_construction, "_RecoveryPass", _recovery),
    ],
    ids=["constructive", "recovery"],
)
def test_a_pass_that_can_never_finish_gives_up_early_with_blocks(
    monkeypatch, module, name, build
) -> None:
    """More hours than the class has: after a refusal only the partial pass goes on."""
    snapshot, periods = _school({1: [(SHARED, 60)], 2: [(OWN, 1)]}, None, weeks=1)
    first = min(periods, key=lambda row: row.start_utc)
    snapshot = replace(
        snapshot,
        soft_unavailable=(Unavailability(UnavailableResource.TEACHER, OWN, first),),
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, {SHARED}, block_min=2), (), periods)
    visited: list[bool] = []
    cls = getattr(module, name)
    real = cls.period_options

    def period_options(self, period, served=None):
        visited.append(self.allow_partial)
        return real(self, period, served)

    monkeypatch.setattr(cls, "period_options", period_options)

    candidate = build(snapshot, periods)

    assert candidate.unplaced
    assert visited.count(False) == 1


@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
def test_a_lesson_that_waits_for_a_held_back_one_keeps_its_hours(build) -> None:
    """SHARED must end before OWN starts, and has one free hour a day, so it waits."""
    snapshot, periods = _school({1: [(SHARED, 3), (OWN, 3)]}, None, weeks=4)
    snapshot = _teacher_only(snapshot, periods, SHARED, lambda row: _starts_at(row) == 540)
    ids = {row.teacher_id: row.assignment_id for row in snapshot.assignments}
    snapshot = replace(snapshot, precedences=((ids[SHARED], ids[OWN]),))
    snapshot = _ruled(snapshot, _shapes(snapshot, {SHARED}, block_min=2), (), periods)

    assert not build(snapshot, periods).unplaced


@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
@pytest.mark.parametrize("hours", [(3, 3, 7), (3, 3, 3, 3, 3)], ids=["three", "five"])
def test_every_class_of_a_chain_places_its_odd_hour(build, hours) -> None:
    """Blocks of exactly two leave one hour per class, before the next class starts."""
    classes = dict(zip((1, 2, 3, 4, 5), hours, strict=False))
    snapshot, periods = _school(
        {row: [(SHARED, value)] for row, value in classes.items()}, None, weeks=1
    )
    shapes = _shapes(snapshot, block_min=2, block_max=2, day_max=4, concentrated=True)

    assert not build(_ruled(snapshot, shapes, (), periods), periods).unplaced


@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
def test_a_minimum_never_keeps_the_next_class_of_a_chain_from_its_hours(build) -> None:
    """Waiting for two free hours in a row until Friday would leave no day for the next class."""
    snapshot, periods = _school({1: [(SHARED, 2)], 3: [(SHARED, 3)]}, None, weeks=1)
    friday = (540, 610)
    snapshot = _teacher_only(
        snapshot,
        periods,
        SHARED,
        lambda row: (
            _starts_at(row) == 540 or (row.school_date.weekday() == 4 and _starts_at(row) in friday)
        ),
    )
    shapes = _shapes(snapshot, block_min=2, block_max=2, concentrated=True)

    assert not build(_ruled(snapshot, shapes, (), periods), periods).unplaced


@pytest.mark.parametrize("build", [_constructive, _recovery], ids=["constructive", "recovery"])
def test_a_chain_without_its_minimum_still_obeys_the_exceptions(build) -> None:
    """The subject only asks for a minimum; the maximum comes from an exception."""
    snapshot, periods = _school({1: [(SHARED, 4)], 3: [(SHARED, 4)]}, None, weeks=1)
    snapshot = _teacher_only(
        snapshot,
        periods,
        SHARED,
        lambda row: row.school_date.weekday() < 2 and _starts_at(row) < 840,
    )
    snapshot = _ruled(
        snapshot,
        _shapes(snapshot, block_min=2, concentrated=True),
        (_exception({"block_max": 2, "block_day_max": 2}, teachers=(SHARED,)),),
        periods,
    )

    candidate = build(snapshot, periods)

    assert candidate.unplaced
    assert max(sum(row) for row in _runs(candidate).values()) <= 2


def test_an_update_moves_a_late_lesson_of_the_first_class_of_a_chain() -> None:
    """Published before the subject was concentrated: the first class ends on Friday."""
    snapshot, periods = _school({1: [(SHARED, 2)], 3: [(SHARED, 3)]}, None, weeks=1)
    snapshot = _teacher_only(snapshot, periods, SHARED, lambda row: _starts_at(row) == 540)
    first, second = 100 + SHARED, 300 + SHARED
    owners = (first, second, second, second, first)
    snapshot = replace(
        snapshot,
        baseline_lessons=tuple(
            _lesson(owner, _at(periods, day, 540), number=200 + day)
            for day, owner in enumerate(owners)
        ),
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, concentrated=True), (), periods)

    assert not _recovery(snapshot, periods).unplaced


def test_an_update_that_moves_a_chain_leaves_no_day_with_two_gap_hours() -> None:
    """The first class loses its two middle lessons of Friday to an earlier day."""
    snapshot, periods = _school({1: [(SHARED, 4), (OWN, 4)], 3: [(SHARED, 6)]}, None, weeks=1)
    middle = (680, 750)
    snapshot = _teacher_only(snapshot, periods, SHARED, lambda row: _starts_at(row) in middle)
    first, second, own = 100 + SHARED, 300 + SHARED, 100 + OWN
    published = [
        *((first, day, minute) for day in (0, 4) for minute in middle),
        *((second, day, minute) for day in (1, 2, 3) for minute in middle),
        *((own, 4, minute) for minute in (540, 610, 820, 890)),
    ]
    places = Counter()
    lessons = []
    for number, (identity, day, minute) in enumerate(published, start=200):
        period = _at(periods, day, minute)
        lessons.append(_lesson(identity, period, number=number, position=places[identity]))
        places[identity] += 1
    snapshot = replace(snapshot, baseline_lessons=tuple(lessons))
    snapshot = _ruled(
        snapshot, _shapes(snapshot, subjects={SHARED}, concentrated=True), (), periods
    )
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)

    candidate = _valid(
        updated,
        construct_recovery(
            updated,
            periods,
            weights=PriorityWeights(dict(DEFAULT_LEVELS)),
            allow_partial=True,
            deadline=monotonic() + 120,
        ),
    )

    days = defaultdict(list)
    for lesson in candidate.lessons:
        if lesson.assignment_id in (first, own):
            days[lesson.period.school_date].append(_index(lesson))
    assert not candidate.unplaced
    assert all(max(row) - min(row) + 1 - len(row) <= 1 for row in days.values()), dict(days)


def test_an_update_moves_the_next_class_when_the_earlier_one_would_lose_an_hour() -> None:
    snapshot, periods = _school({1: [(SHARED, 2)], 3: [(SHARED, 2)]}, None, weeks=1)
    first, second = 100 + SHARED, 300 + SHARED
    slots = [_at(periods, day, minute) for day in (0, 1) for minute in (540, 610)]
    slots.append(_at(periods, 2, 540))
    snapshot = _teacher_only(snapshot, periods, SHARED, lambda row: row in slots)
    snapshot = replace(
        snapshot,
        baseline_lessons=(
            _lesson(first, slots[0], number=101),
            _lesson(first, slots[1], number=102, position=1),
            _lesson(second, slots[2], number=201),
            _lesson(second, slots[3], number=202, position=1),
        ),
        unavailable=(
            *snapshot.unavailable,
            Unavailability(UnavailableResource.CLASS, 1, slots[1]),
        ),
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, concentrated=True), (), periods)

    assert not _recovery(snapshot, periods).unplaced


def test_hours_held_back_by_blocks_do_not_cost_the_evitar_hours() -> None:
    """The first walk places little by design; that is not a pass that falls behind."""
    classes = (1, 3, 4, 5, 6)
    snapshot, periods = _school({row: [(10 + row, 30)] for row in classes}, None, weeks=10)
    for row in classes:
        snapshot = _teacher_only(snapshot, periods, 10 + row, lambda one: _starts_at(one) == 540)
    mondays = [row for row in periods if row.school_date.weekday() == 0]
    avoided = tuple(
        Unavailability(UnavailableResource.TEACHER, 10 + row, period)
        for row in classes
        for period in mondays
    )
    snapshot = replace(snapshot, soft_unavailable=(*snapshot.soft_unavailable, *avoided))
    snapshot = _ruled(snapshot, _shapes(snapshot, block_min=2), (), periods)

    candidate = _valid(
        snapshot,
        construct_schedule(
            snapshot,
            periods,
            deadline=monotonic() + 120,
            weights=school_priority_weights(None),
        ),
    )

    assert not candidate.unplaced
    assert not [row for row in candidate.lessons if row.period.school_date.weekday() == 0]


def test_a_complete_pass_stops_when_no_later_walk_can_help(monkeypatch) -> None:
    """Hours no block held back stay missing, so the pass does not walk again."""
    snapshot, periods = _school({1: [(SHARED, 4)], 2: [(OWN, 9)]}, None, weeks=1)
    snapshot = _teacher_only(snapshot, periods, OWN, lambda row: _starts_at(row) == 540)
    snapshot = _ruled(snapshot, _shapes(snapshot, block_min=1), (), periods)
    walks = _spy_walks(monkeypatch)

    assert construct_schedule(snapshot, periods, deadline=monotonic() + 120) is None
    assert walks and all(walks)


@pytest.mark.parametrize(
    ("module", "build"),
    [(constructive, _constructive), (recovery_construction, _recovery)],
    ids=["constructive", "recovery"],
)
def test_a_deadline_in_a_later_walk_keeps_the_partial_plan(monkeypatch, module, build) -> None:
    snapshot, periods = _school({1: [(SHARED, 6)]}, None, weeks=2)
    snapshot = _teacher_only(
        snapshot,
        periods,
        SHARED,
        lambda row: (
            _starts_at(row) == 540 or (row.school_date == MONDAY and _starts_at(row) == 610)
        ),
    )
    snapshot = _ruled(snapshot, _shapes(snapshot, block_min=2), (), periods)
    walks = _spy_walks(monkeypatch)
    monkeypatch.setattr(module, "_interrupted", lambda deadline, should_cancel: len(walks) > 1)

    candidate = build(snapshot, periods)

    assert len(candidate.lessons) == 2
    assert sum(row.minutes for row in candidate.unplaced) == 240
