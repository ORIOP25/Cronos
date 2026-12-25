"""Student group lessons: the short day (R43) and the maximum of teachers at once (S21).

Group lessons and the blocks they cause are built directly: choosing them is
another slice.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from itertools import combinations
from time import monotonic

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    ScheduledLesson,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    class_day_shape,
    day_violations,
    local_interval,
    simultaneous_limit_violations,
    validate_candidate,
)
from app.scheduler.domain.class_day_shape import (
    DayShape,
    ShortDay,
    compliant_day_possible,
    day_complies,
    day_reasons,
)
from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
from app.scheduler.domain.projection import ModuleSlice
from app.scheduler.domain.rule_primitives import (
    AssignmentBlock,
    ClassHourRules,
    GroupLesson,
    SchoolRuleSet,
    SimultaneousLimit,
)
from app.scheduler.domain.subject_gate import SubjectGate
from app.scheduler.infrastructure.annual_model import _lesson_minutes, plan_annual_quotas
from app.scheduler.infrastructure.class_day_compaction import _Compaction, compact_class_days
from app.scheduler.infrastructure.class_day_repair import _Shapes, repair_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import STATUS_COMPLETE, solve_placement
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    MONDAY,
    OWN,
    SHARED,
    SHORT,
    STARTS,
    TZ,
    _clock,
    _school,
)

RULES = ClassHourRules(short_day=SHORT)
GROUP_TEACHER = 50


def _period(day, building: int, index: int):
    start = STARTS[building][index]
    return normalize_period(day, _clock(start), _clock(start + 60), TZ, building_id=building)


def _with_group(snapshot, group_periods, class_ids=(1,), linked=()):
    """The group takes ``group_periods``; only ``linked`` assignments may share them."""
    lessons = tuple(
        GroupLesson(1, GROUP_TEACHER, 900, period, class_ids) for period in group_periods
    )
    blocks = tuple(
        AssignmentBlock(row.assignment_id, period)
        for row in snapshot.assignments
        if row.assignment_id not in linked and set(row.class_ids) & set(class_ids)
        for period in group_periods
    )
    return replace(
        snapshot,
        school_rules=SchoolRuleSet.of(
            blocks, snapshot.school_rules.class_hours, group_lessons=lessons
        ),
    )


def _lessons(*rows) -> list[ScheduledLesson]:
    return [
        ScheduledLesson(number, assignment_id, period, 300 + assignment_id // 100, 60, ())
        for number, (assignment_id, period) in enumerate(rows, start=1)
    ]


def _short_days(snapshot, lessons, class_id=1, day=MONDAY) -> list[str]:
    return [row.code.value for row in day_violations(snapshot, class_id, day, lessons)]


def _other_minutes(snapshot, candidate, class_id=1) -> dict:
    """Per day, the class minutes outside the group times."""
    total: dict = {}
    for lesson in candidate.lessons:
        day = lesson.period.school_date
        group = snapshot.school_rules.group_periods_on(class_id, day)
        if lesson.assignment_id // 100 != class_id or not group:
            continue
        other = not any(lesson.period.overlaps(row) for row in group)
        total[day] = total.get(day, 0) + other * lesson.period.duration_minutes
    return total


@pytest.mark.parametrize(("others", "expected"), [(2, ["SHORT_DAY"]), (3, [])])
def test_a_day_with_two_group_hours_needs_three_other_hours(others, expected) -> None:
    snapshot, _ = _school({1: [(OWN, 10)]}, RULES)
    snapshot = _with_group(snapshot, [_period(MONDAY, 1, 0), _period(MONDAY, 1, 1)])
    lessons = _lessons(*((110, _period(MONDAY, 1, 2 + index)) for index in range(others)))

    assert _short_days(snapshot, lessons) == expected


def test_a_linked_lesson_at_the_group_time_is_not_an_other_hour() -> None:
    snapshot, _ = _school({1: [(OWN, 10), (SHARED, 2)]}, RULES)
    linked = 100 + SHARED
    snapshot = _with_group(
        snapshot, [_period(MONDAY, 1, 0), _period(MONDAY, 1, 1)], linked={linked}
    )
    rows = [(linked, _period(MONDAY, 1, 0)), (linked, _period(MONDAY, 1, 1))]
    rows += [(110, _period(MONDAY, 1, index)) for index in (2, 3)]

    assert _short_days(snapshot, _lessons(*rows)) == ["SHORT_DAY"]
    assert _short_days(snapshot, _lessons(*rows, (110, _period(MONDAY, 1, 4)))) == []


@pytest.mark.parametrize(
    ("group_hours", "rules"), [(1, RULES), (2, ClassHourRules(max_day_minutes=420))]
)
def test_one_group_hour_or_no_short_day_rule_asks_nothing_more(group_hours, rules) -> None:
    snapshot, _ = _school({1: [(OWN, 10)]}, rules)
    snapshot = _with_group(snapshot, [_period(MONDAY, 1, index) for index in range(group_hours)])
    rows = [(110, _period(MONDAY, 1, index)) for index in (2, 3, 4)][: 4 - group_hours]

    assert "SHORT_DAY" not in _short_days(snapshot, _lessons(*rows))
    assert _short_days(snapshot, []) == []


def test_a_joint_lesson_is_judged_class_by_class_across_buildings() -> None:
    """Class 2 follows the other building's hours and has no group."""
    snapshot, _ = _school({1: [(SHARED, 10)], 2: [(SHARED, 10)]}, RULES)
    snapshot = _with_group(snapshot, [_period(MONDAY, 1, 0), _period(MONDAY, 1, 1)])
    joint = replace(snapshot.assignments[0], assignment_id=1, class_ids=(1, 2))
    snapshot = replace(snapshot, assignments=(joint,))
    lessons = _lessons(*((1, _period(MONDAY, 2, index)) for index in (4, 5, 6)))
    group = class_day_shape(snapshot, 1, MONDAY)[0].group

    assert group == ((540, 600), (610, 670))
    assert class_day_shape(snapshot, 2, MONDAY)[0].group == ()
    assert _short_days(snapshot, lessons[:2], class_id=1) == ["SHORT_DAY"]
    assert _short_days(snapshot, lessons, class_id=1) == []
    assert _short_days(snapshot, lessons, class_id=2) == []
    # 08:30-09:30 of the other building overlaps the 09:00 group.
    early = _lessons(*((1, _period(MONDAY, 2, index)) for index in (0, 4, 5)))
    assert _short_days(snapshot, early, class_id=1) == ["SHORT_DAY"]
    assert _short_days(snapshot, early, class_id=2) == []


LINKED = 100 + SHARED


def _group_week(hours: int):
    """Class 1 has a Monday group beside which only the shared teacher's subject fits.

    Its own teacher can only add 2 hours that Monday: with the 2 linked hours the
    day is long enough for the short day, and short for the group.
    """
    snapshot, periods = _school({1: [(OWN, hours), (SHARED, 2)], 2: [(SHARED, 6)]}, RULES, weeks=1)
    group = [_period(MONDAY, 1, 0), _period(MONDAY, 1, 1)]
    late = tuple(
        Unavailability(UnavailableResource.TEACHER, OWN, _period(MONDAY, 1, index))
        for index in range(4, 8)
    )
    snapshot = replace(snapshot, unavailable=snapshot.unavailable + late)
    return _with_group(snapshot, group, linked={LINKED}), periods


def _assert_group_days(snapshot, candidate) -> None:
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    assert all(minutes >= 180 for minutes in _other_minutes(snapshot, candidate).values())


@pytest.mark.parametrize("hours", [5, 8, 14])
def test_generation_leaves_out_what_would_make_a_short_group_day(hours) -> None:
    """The linked hours only fit on Monday, beside at most 2 other hours."""
    snapshot, periods = _group_week(hours)
    only_at_group_time = tuple(
        Unavailability(UnavailableResource.TEACHER, SHARED, period)
        for period in periods
        if period.building_id == 1 and period not in (_period(MONDAY, 1, 0), _period(MONDAY, 1, 1))
    )
    snapshot = replace(
        snapshot,
        # Without class 2, which would take the shared teacher away from the group time.
        assignments=tuple(row for row in snapshot.assignments if 1 in row.class_ids),
        unavailable=snapshot.unavailable + only_at_group_time,
    )

    candidate = construct_schedule(snapshot, periods, deadline=monotonic() + 60, allow_partial=True)

    assert candidate is not None
    _assert_group_days(snapshot, candidate)


def _monday_of_two_other_hours(extra_days: int = 1) -> list[ScheduledLesson]:
    rows = [(LINKED, _period(MONDAY, 1, index)) for index in (0, 1)]
    rows += [(100 + OWN, _period(MONDAY, 1, index)) for index in (2, 3)]
    for offset in range(1, extra_days + 1):
        day = MONDAY + timedelta(days=offset)
        rows += [(100 + OWN, _period(day, 1, index)) for index in (0, 1, 2)]
    return _lessons(*rows)


def test_update_keeps_three_other_hours_when_a_group_is_added() -> None:
    snapshot, periods = _group_week(5)
    given: Counter[int] = Counter()
    published = []
    for row in _monday_of_two_other_hours():
        slices = (ModuleSlice(row.lesson_id, row.assignment_id, given[row.assignment_id], 60),)
        published.append(replace(row, slices=slices))
        given[row.assignment_id] += 60
    updated = replace(
        snapshot,
        strategy=snapshot.strategy.ADAPTIVE_RECOVERY,
        baseline_lessons=tuple(published),
    )

    candidate = construct_recovery(updated, periods, deadline=monotonic() + 60)

    assert candidate is not None and not candidate.unplaced
    _assert_group_days(updated, candidate)


def test_repair_leaves_no_group_day_with_two_other_hours() -> None:
    snapshot, periods = _group_week(5)
    broken = CandidateSchedule(tuple(_monday_of_two_other_hours()))

    repaired = repair_class_days(snapshot, periods, broken)

    assert repaired is not broken
    assert all(minutes >= 180 for minutes in _other_minutes(snapshot, repaired).values())


def test_compaction_does_not_move_a_linked_lesson_into_the_group_time() -> None:
    """Closing the gap would be a move into the group time, leaving 2 other hours."""
    snapshot, _ = _school({1: [(OWN, 3)]}, RULES, weeks=1)
    rows = [(110, _period(MONDAY, 1, index)) for index in (0, 3, 4)]
    candidate = CandidateSchedule(
        tuple(replace(row, class_ids=(1,), credit_minutes=60) for row in _lessons(*rows))
    )
    group = [_period(MONDAY, 1, 1), _period(MONDAY, 1, 2)]
    grouped = _with_group(snapshot, group, linked={110})
    weights = PriorityWeights(dict(DEFAULT_LEVELS))

    compaction = _Compaction(grouped, candidate, weights, False)
    assert not compaction._lunch_kept("class", 1, candidate.lessons[0], local_interval(group[0]))
    assert compact_class_days(grouped, candidate, weights) is candidate


def test_every_pass_agrees_with_the_validator_on_random_days() -> None:
    rng = random.Random(21)
    snapshot, _ = _school({1: [(OWN, 40)], 2: [(SHARED, 6)]}, RULES, weeks=1)
    weights = PriorityWeights(dict(DEFAULT_LEVELS))
    for _ in range(150):
        building = rng.choice((1, 2))
        group = [_period(MONDAY, 1, index) for index in rng.sample(range(8), rng.randint(0, 3))]
        school = _with_group(snapshot, group, linked={110}) if group else snapshot
        hours = [
            _period(MONDAY, building, index)
            for index in sorted(rng.sample(range(8), rng.randint(1, 6)))
        ]
        lessons = _lessons(*((110, period) for period in hours))
        intervals = [local_interval(period) for period in hours]
        shape, slots = class_day_shape(school, 1, MONDAY)
        refused = "SHORT_DAY" in _short_days(school, lessons)
        candidate = CandidateSchedule(tuple(replace(row, class_ids=(1,)) for row in lessons))
        compaction = _Compaction(school, candidate, weights, False)

        assert bool(_Shapes(school).reasons(1, MONDAY, intervals)) == refused
        assert day_complies(intervals, slots, shape) is not refused
        assert compaction._lunch_kept("class", 1, candidate.lessons[0], intervals[0]) is not refused


@pytest.mark.parametrize("length", [50, 60])
@pytest.mark.parametrize("turns", [(), ((750, 810), (810, 870))], ids=["window", "turns"])
def test_a_possible_group_day_matches_every_subset(length, turns) -> None:
    rng = random.Random(length + len(turns))
    slots = tuple((540 + 70 * index, 540 + 70 * index + length) for index in range(8))
    for _ in range(150):
        shape = DayShape(
            turns=turns,
            lunch=(720, 870, 60),
            short_day=ShortDay(180, 120, 180),
            max_day=rng.choice((None, 360, 420)),
            group=tuple(sorted(rng.sample(slots, rng.randint(2, 3)))),
        )
        possible = rng.sample(slots, rng.randint(1, 8))
        expected = any(
            day_complies(subset, slots, shape)
            for size in range(1, len(possible) + 1)
            for subset in combinations(sorted(possible), size)
        )

        assert compliant_day_possible(possible, slots, shape) is expected


def test_the_nearest_hours_are_not_enough_on_a_group_day() -> None:
    slots = tuple((540 + 70 * index, 600 + 70 * index) for index in range(6))
    shape = DayShape(short_day=ShortDay(), group=slots[:2])

    assert compliant_day_possible(slots[:5], slots, shape)
    assert not compliant_day_possible(slots[:4], slots, shape)
    assert day_reasons(list(slots[2:5]), slots, shape) == ()


def _limited(given_building: int = 1):
    """Two assignments of one subject, at most 2 at a time, one group lesson at 09:00."""
    snapshot, _ = _school({1: [(OWN, 1)], 3: [(SHARED, 1)], 4: [(11, 1)]}, None, weeks=1)
    limit = SimultaneousLimit(
        tuple(row.assignment_id for row in snapshot.assignments),
        (MONDAY,),
        2,
        given=(_period(MONDAY, given_building, 0),),
    )
    return replace(snapshot, school_rules=SchoolRuleSet(simultaneous_limits=(limit,)))


@pytest.mark.parametrize("building", [1, 2], ids=["same hours", "half an hour earlier"])
def test_a_group_lesson_counts_in_the_maximum_at_the_same_time(building) -> None:
    snapshot = _limited(building)
    first, second = snapshot.assignments[0], snapshot.assignments[2]
    at_nine = _period(MONDAY, 1, 0)
    one = _lessons((first.assignment_id, at_nine))
    two = _lessons((first.assignment_id, at_nine), (second.assignment_id, at_nine))
    gate = SubjectGate.of(snapshot)

    assert not simultaneous_limit_violations(snapshot, one)
    assert simultaneous_limit_violations(snapshot, two)
    assert not gate.refuses(first, at_nine)
    gate.add(first.assignment_id, at_nine)
    assert gate.refuses(second, at_nine)
    assert not gate.refuses(second, _period(MONDAY, 1, 1))


@pytest.mark.parametrize("building", [1, 2], ids=["same hours", "half an hour earlier"])
def test_the_placement_model_leaves_room_for_the_group_lesson(building) -> None:
    snapshot = _limited(building)
    periods = (_period(MONDAY, 1, 0), _period(MONDAY, 1, 1))

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=20.0)
    outcome = solve_placement(
        snapshot, periods, distribution=plan.distribution, time_limit_seconds=30.0
    )

    assert outcome.status == STATUS_COMPLETE, outcome.message
    assert sorted(row.period.start_local.hour for row in outcome.candidate.lessons) == [9, 10, 10]


def test_the_weekly_bound_takes_the_group_minutes_and_never_goes_below_zero() -> None:
    rows = [(0, 60), (30, 90), (120, 180)]

    assert _lesson_minutes(rows, [], 2) == 2 * 150
    assert _lesson_minutes(rows, [(0, 60)], 2) == 2 * 150 - 60
    # Three facts over a maximum of 2 leave no room there, and take none elsewhere.
    assert _lesson_minutes(rows, [(0, 60)] * 3, 2) == 2 * 90
