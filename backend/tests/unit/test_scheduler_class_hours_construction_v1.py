"""Generation and recovery build timetables that keep class hours and lunch turns (Phase 4 S7)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date, time, timedelta
from time import monotonic

import pytest
from ortools.sat.python import cp_model

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    ClassBuildingDayRule,
    GridSlot,
    ModuleSlice,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import accepted_short_days, validate_candidate
from app.scheduler.domain.class_day_shape import DayShape, ShortDay, day_reasons
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.rule_primitives import ClassHourRules, SchoolRuleSet
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.class_hour_model import _add_turns
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import STATUS_COMPLETE, solve_placement
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.lab.typology import build_typology_fixture

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)
WEDNESDAY = MONDAY + timedelta(days=2)
STARTS = {
    1: (540, 610, 680, 750, 820, 890, 960, 1030),  # 09:00, 10:10...
    2: (510, 580, 650, 720, 790, 860, 930, 1000),  # 08:30, 09:40...
}
TURNS = ((750, 810), (810, 870))  # 12:30-13:30 and 13:30-14:30
SHORT = ShortDay(180, 120, 180)
SHARED, OWN = 9, 10


def _clock(minute: int) -> time:
    return time(minute // 60, minute % 60)


def _school(
    hours: dict[int, list[tuple[int, int]]],
    rules: ClassHourRules | None,
    *,
    weeks: int = 3,
    origin: date = MONDAY,
    blocked_class_periods: dict[int, list[tuple[int, int]]] | None = None,
    wednesday_in_two: bool = False,
    **changes,
):
    """``hours[class]`` is ``[(teacher, hours)]``; class 2 is in building 2, the others in 1."""
    buildings = {class_id: 2 if class_id == 2 else 1 for class_id in hours}
    end = origin + timedelta(days=7 * weeks - 1)
    days = [origin + timedelta(days=i) for i in range((end - origin).days + 1)]
    days = [day for day in days if day.weekday() < 5]
    periods = tuple(
        normalize_period(day, _clock(start), _clock(start + 60), TZ, building_id=building)
        for building, starts in STARTS.items()
        for day in days
        for start in starts
    )
    assignments = tuple(
        Assignment(
            assignment_id=class_id * 100 + teacher,
            class_ids=(class_id,),
            subject_id=teacher,
            teacher_id=teacher,
            eligible_room_ids=frozenset({300 + class_id, 400 + class_id}),
            modules=(ModuleRequirement(class_id * 100 + teacher, 1, total * 60),),
        )
        for class_id, rows in sorted(hours.items())
        for teacher, total in rows
    )
    # The shared teacher teaches in both buildings and has marks in building 1 only.
    unavailable = [
        Unavailability(UnavailableResource.TEACHER, SHARED, period)
        for period in periods
        if period.building_id == 1
        and period.school_date.weekday() == 1
        and period.start_local == _clock(STARTS[1][7])
    ]
    for class_id, open_hours in (blocked_class_periods or {}).items():
        allowed = {(weekday, _clock(STARTS[1][index])) for weekday, index in open_hours}
        unavailable.extend(
            Unavailability(UnavailableResource.CLASS, class_id, period)
            for period in periods
            if period.building_id == 1
            and period.school_date.weekday() == 4
            and (4, period.start_local) not in allowed
        )
    values = {
        "strategy": SchedulingStrategy.COMPLETE_GENERATION,
        "origin": origin,
        "preferred_end_date": end,
        "hard_end_date": end,
        "timezone_name": TZ,
        "grid_slots": tuple(
            GridSlot(weekday, _clock(start), _clock(start + 60), building)
            for building, starts in STARTS.items()
            for weekday in range(5)
            for start in starts
        ),
        "assignments": assignments,
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": tuple(unavailable),
        "class_building_ids": buildings,
        "class_building_days": (ClassBuildingDayRule(1, 2, 2, None, None),)
        if wednesday_in_two
        else (),
        "room_building": {
            **{300 + class_id: building for class_id, building in buildings.items()},
            **{400 + class_id: 2 if wednesday_in_two else b for class_id, b in buildings.items()},
        },
        "building_grid": {1: 1, 2: 2},
        "travel_minutes": 30,
        "school_rules": SchoolRuleSet.of((), rules),
    }
    values.update(changes)
    return PlanningSnapshot(**values), periods


def _minutes(candidate: CandidateSchedule, class_id: int, key) -> dict:
    total: dict = defaultdict(int)
    for lesson in candidate.lessons:
        if lesson.assignment_id // 100 == class_id:
            total[key(lesson.period.school_date)] += lesson.period.duration_minutes
    return dict(total)


def _week(day: date) -> int:
    return day.isocalendar().week


def _generate(snapshot, periods) -> CandidateSchedule:
    candidate = construct_schedule(snapshot, periods, deadline=monotonic() + 120)
    assert candidate is not None
    return _checked(snapshot, candidate)


def _solve(snapshot, periods) -> CandidateSchedule:
    """The CP route: annual quotas, then the exact placement."""
    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
    assert plan.distribution is not None, plan.status
    outcome = solve_placement(
        snapshot, periods, distribution=plan.distribution, time_limit_seconds=60.0
    )
    assert outcome.status == STATUS_COMPLETE, outcome.message
    return _checked(snapshot, outcome.candidate)


def _checked(snapshot, candidate: CandidateSchedule) -> CandidateSchedule:
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    assert not candidate.unplaced
    return candidate


ROUTES = pytest.mark.parametrize("build", [_generate, _solve], ids=["constructive", "cp"])
WEEK_35 = ClassHourRules(max_week_minutes=2100)
TWO_CLASSES = {1: [(SHARED, 15), (OWN, 60)], 2: [(SHARED, 6)]}


@ROUTES
def test_r01_week_limit(build) -> None:
    snapshot, periods = _school(TWO_CLASSES, WEEK_35)

    candidate = build(snapshot, periods)

    weeks = _minutes(candidate, 1, _week)
    assert max(weeks.values()) == 2100
    assert sum(weeks.values()) == 75 * 60


def test_r02_day_limit() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 15), (OWN, 45)], 2: [(SHARED, 6)]},
        ClassHourRules(max_day_minutes=420),
        weeks=2,
    )

    candidate = _generate(snapshot, periods)

    assert max(_minutes(candidate, 1, lambda day: day).values()) == 420


@ROUTES
def test_r03_no_short_friday_when_the_hours_fit_elsewhere(build) -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 10), (OWN, 21)], 2: [(SHARED, 6)]},
        ClassHourRules(short_day=SHORT),
        weeks=1,
        blocked_class_periods={1: [(4, 0)]},
    )

    candidate = build(snapshot, periods)

    assert MONDAY + timedelta(days=4) not in _minutes(candidate, 1, lambda day: day)


def test_r04_last_two_hours_are_one_exception() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 10), (OWN, 32)], 2: [(SHARED, 6)]},
        ClassHourRules(short_day=SHORT),
        weeks=2,
    )

    candidate = _generate(snapshot, periods)

    assert [row for row in accepted_short_days(snapshot, candidate) if row[0] == 1] == [
        (1, MONDAY + timedelta(days=7), 120)
    ]


@ROUTES
def test_r05_two_turns_never_leave_one_hour_alone(build) -> None:
    rules = ClassHourRules(max_day_minutes=300, short_day=SHORT, lunch_turns=((1, TURNS),))
    snapshot, periods = _school({1: [(SHARED, 10), (OWN, 30)], 2: [(SHARED, 6)]}, rules, weeks=2)

    candidate = build(snapshot, periods)

    days: dict[date, list[int]] = defaultdict(list)
    for lesson in candidate.lessons:
        if lesson.assignment_id // 100 == 1:
            days[lesson.period.school_date].append(lesson.period.start_local.hour * 60)
    for starts in days.values():
        morning = sum(1 for start in starts if start < 780)
        afternoon = len(starts) - morning
        if morning and afternoon:
            assert min(morning, afternoon) >= 2, days
    assert sum(len(starts) for starts in days.values()) == 40


def test_r30_both_buildings_add_to_one_limit() -> None:
    rules = ClassHourRules(max_day_minutes=420, max_week_minutes=2100)
    snapshot, periods = _school(TWO_CLASSES, rules, wednesday_in_two=True)

    candidate = _generate(snapshot, periods)

    assert any(
        lesson.period.building_id == 2 and lesson.assignment_id // 100 == 1
        for lesson in candidate.lessons
    )
    assert max(_minutes(candidate, 1, lambda day: day).values()) <= 420
    assert max(_minutes(candidate, 1, _week).values()) == 2100


@ROUTES
def test_r32_iso_week_split_between_solver_windows(build) -> None:
    snapshot, periods = _school(TWO_CLASSES, WEEK_35, origin=WEDNESDAY, weeks=4)

    candidate = build(snapshot, periods)

    weeks = _minutes(candidate, 1, _week)
    assert max(weeks.values()) <= 2100
    assert sum(weeks.values()) == 75 * 60


def test_r42_no_rules_keeps_the_same_candidate() -> None:
    fixture = build_typology_fixture(6)

    candidate = construct_schedule(fixture.snapshot, fixture.periods)

    assert candidate_digest(candidate) == (
        "6672871fcd2ce65a59ca790ccd2fbcccd798a38dc672efab10f04815a5eec247"
    )


def test_recovery_applies_a_limit_switched_on_after_publishing() -> None:
    snapshot, periods = _school(TWO_CLASSES, None)
    published = _generate(snapshot, periods)
    protected = tuple(lesson for lesson in published.lessons if lesson.period.school_date == MONDAY)
    rules = ClassHourRules(max_day_minutes=420, short_day=SHORT)
    updated = replace(
        snapshot,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_lessons=protected,
        baseline_lessons=published.lessons,
        school_rules=SchoolRuleSet.of((), rules),
    )

    candidate = construct_recovery(updated, periods, deadline=monotonic() + 120)

    assert candidate is not None
    _checked(updated, candidate)
    positions = {(row.assignment_id, row.period, row.room_id) for row in candidate.lessons}
    assert all((row.assignment_id, row.period, row.room_id) in positions for row in protected)
    before = _days(published)
    after = _days(candidate)
    complying = [key for key, rows in before.items() if 3 <= len(rows) <= 7]
    assert complying
    assert all(before[key] <= after[key] for key in complying)


def _days(candidate: CandidateSchedule) -> dict:
    days: dict = defaultdict(set)
    for row in candidate.lessons:
        days[(row.assignment_id // 100, row.period.school_date)].add(
            (row.assignment_id, row.period.start_utc)
        )
    return days


def _class_maxima(candidate: CandidateSchedule) -> tuple[int, int]:
    return (
        max(_minutes(candidate, 1, lambda day: day).values()),
        max(_minutes(candidate, 1, _week).values()),
    )


def test_r02_day_limit_cp_route() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 15), (OWN, 45)], 2: [(SHARED, 6)]},
        ClassHourRules(max_day_minutes=420),
        weeks=2,
    )

    assert _class_maxima(_solve(snapshot, periods))[0] <= 420


def test_r30_both_buildings_add_to_one_limit_cp_route() -> None:
    rules = ClassHourRules(max_day_minutes=420, max_week_minutes=2100)
    snapshot, periods = _school(TWO_CLASSES, rules, wednesday_in_two=True)

    day, week = _class_maxima(_solve(snapshot, periods))

    assert day <= 420
    assert week <= 2100


@ROUTES
@pytest.mark.parametrize("weeks,own", [(4, 110), (3, 85)])
def test_r32_windows_sharing_an_iso_week_leave_room_for_the_later_one(build, weeks, own) -> None:
    hours = {1: [(SHARED, 20), (OWN, own)]}
    snapshot, periods = _school(hours, WEEK_35, origin=WEDNESDAY, weeks=weeks)

    candidate = build(snapshot, periods)

    per_week = _minutes(candidate, 1, _week)
    assert max(per_week.values()) <= 2100
    assert sum(per_week.values()) == (20 + own) * 60


def test_r42_cp_route_is_unchanged_without_class_hour_rules() -> None:
    results = []
    for school_rules in (None, SchoolRuleSet.of((), None)):
        snapshot, periods = _school(TWO_CLASSES, None, school_rules=school_rules)
        plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
        assert plan.distribution is not None
        outcome = solve_placement(
            snapshot, periods, distribution=plan.distribution, time_limit_seconds=60.0
        )
        results.append(
            (
                plan.statistics["variables"],
                plan.distribution.key(),
                outcome.statistics["variables"],
                candidate_digest(outcome.candidate),
            )
        )

    assert results[0] == results[1]


def test_annual_day_cap_loses_the_cheapest_turn() -> None:
    rules = ClassHourRules(lunch_turns=((1, TURNS),))
    snapshot, periods = _school({1: [(OWN, 36)], 2: [(SHARED, 6)]}, rules, weeks=1)

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)

    assert plan.distribution is None, "Five days of seven hours cannot hold 36 hours."


def _hours(*starts: int, minutes: int = 60) -> tuple[tuple[int, int], ...]:
    return tuple((start, start + minutes) for start in starts)


BREAK_GRID = _hours(510, 570, 630, 690, 810, 870)  # ..11:30-12:30, then 13:30
FIFTY_GRID = _hours(510, 560, 610, 660, 710, 760, 810, minutes=50)
MIXED_GRID = ((510, 560), (570, 630), (640, 690), (700, 760), (780, 830), (840, 900))
ONE_TURN = ((750, 810),)


@pytest.mark.parametrize("slots", [BREAK_GRID, FIFTY_GRID, MIXED_GRID], ids=["break", "50", "mix"])
@pytest.mark.parametrize("turns", [ONE_TURN, TURNS], ids=["one-turn", "two-turns"])
@pytest.mark.parametrize(
    "protected",
    [(), ((510, 560),), ((870, 930),), ((750, 870),), ((510, 560), (900, 960))],
    ids=["free", "early", "late", "takes-turns", "both-ends"],
)
def test_turn_clauses_accept_exactly_the_days_of_the_validator(slots, turns, protected) -> None:
    editable = [
        slot
        for slot in slots
        if not any(start < slot[1] and slot[0] < end for start, end in protected)
    ]
    for mask in range(2 ** len(editable)):
        model = cp_model.CpModel()
        variables = [model.NewBoolVar("") for _ in editable]
        rows = [*zip(editable, variables, strict=True), *((row, 1) for row in protected)]
        _add_turns(model, turns, slots, rows)
        assert len(model.Proto().constraints) <= 60
        for index, variable in enumerate(variables):
            model.Add(variable == (mask >> index & 1))
        accepted = cp_model.CpSolver().Solve(model) in (cp_model.OPTIMAL, cp_model.FEASIBLE)

        chosen = [slot for index, slot in enumerate(editable) if mask >> index & 1]
        valid = not chosen or not day_reasons([*chosen, *protected], slots, DayShape(turns=turns))
        assert accepted == valid, (chosen, protected)


LATE_GRID = (540, 610, 680, 750, 810, 880, 950, 1020)  # ..12:30, 13:30, 14:40, 15:50, 17:00


def _locked_afternoon(monkeypatch, **changes):
    """Class 1 has two turns and one protected lesson on Monday at 15:50."""
    monkeypatch.setitem(STARTS, 1, LATE_GRID)
    rules = ClassHourRules(lunch_turns=((1, TURNS),))
    # Assignment 111 only holds the lock, so module order does not push 110 behind it.
    hours = {1: [(OWN, 6), (11, 1)], 2: [(SHARED, 6)]}
    snapshot, periods = _school(hours, rules, weeks=1, **changes)
    monday = {
        period.start_local.hour * 60 + period.start_local.minute: period
        for period in periods
        if period.school_date == MONDAY and period.building_id == 1
    }
    return snapshot, periods, monday


def _lesson(identity: int, period, assignment: int = 110) -> ScheduledLesson:
    return ScheduledLesson(
        lesson_id=identity,
        assignment_id=assignment,
        period=period,
        room_id=301,
        credit_minutes=60,
        slices=(ModuleSlice(identity, assignment, 0, 60),),
    )


def test_recovery_keeps_a_complying_day_before_a_protected_lesson(monkeypatch) -> None:
    snapshot, periods, monday = _locked_afternoon(monkeypatch)
    baseline = tuple(
        _lesson(rank, monday[start]) for rank, start in enumerate((540, 610, 680, 750, 880), 1)
    )
    updated = replace(
        snapshot,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_lessons=(_lesson(9, monday[950], 111),),
        baseline_lessons=(*baseline, _lesson(9, monday[950], 111)),
    )

    candidate = construct_recovery(updated, periods, deadline=monotonic() + 120)

    assert candidate is not None
    _checked(updated, candidate)
    kept = {(row.assignment_id, row.period) for row in candidate.lessons}
    assert {(row.assignment_id, row.period) for row in baseline} <= kept


def test_construction_fills_the_morning_before_a_locked_lesson(monkeypatch) -> None:
    snapshot, periods, monday = _locked_afternoon(monkeypatch)
    locked = replace(snapshot, protected_lessons=(_lesson(9, monday[950], 111),))

    candidate = _generate(locked, periods)

    assert any(row.period == monday[540] and row.assignment_id == 110 for row in candidate.lessons)


def test_annual_day_cap_counts_the_lessons_that_are_already_fixed() -> None:
    """Two fixed hours on the only open day leave five of the seven hours, not six."""
    snapshot, periods = _school(
        {1: [(SHARED, 2), (OWN, 6)]}, ClassHourRules(max_day_minutes=420), weeks=1
    )
    monday = [row for row in periods if row.school_date == MONDAY and row.building_id == 1]
    assignment_id = 100 + SHARED
    snapshot = replace(
        snapshot,
        blocked_dates=frozenset(MONDAY + timedelta(days=offset) for offset in range(1, 5)),
        protected_lessons=tuple(
            ScheduledLesson(
                index + 1,
                assignment_id,
                monday[index],
                301,
                60,
                (ModuleSlice(index + 1, assignment_id, index * 60, 60),),
            )
            for index in (0, 1)
        ),
    )

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=20.0)

    assert plan.distribution is None, plan.distribution
