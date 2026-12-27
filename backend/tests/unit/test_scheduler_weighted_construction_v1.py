"""Weighted constructive behavior for schedule-priority risk cases."""

import hashlib
from dataclasses import replace
from datetime import date, time, timedelta
from fractions import Fraction
from types import SimpleNamespace

import pytest

from app.scheduler.domain.availability_priority import AvailabilityLedger
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    HomeRoom,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.priorities import (
    CRITERION_KEYS,
    DEFAULT_LEVELS,
    UNIT_COSTS,
    PriorityWeights,
)
from app.scheduler.domain.priority_value import WeeklyHistory, WeeklyReference, option_value
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.infrastructure import constructive
from app.scheduler.infrastructure.constructive import (
    _gap_minutes,
    _gap_option_measure,
    _joined_day_gain,
    _select_period,
    construct_schedule,
)
from app.scheduler.lab.typology import build_joint_typology_fixture

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 14)


def weights(**changes):
    levels = dict(DEFAULT_LEVELS)
    levels.update(changes)
    return PriorityWeights(levels)


def assignment(identity, teacher_id, class_id, minutes=60, room_id=None):
    return Assignment(
        identity,
        (class_id,),
        identity,
        teacher_id,
        frozenset({room_id or identity + 100}),
        (ModuleRequirement(identity * 10, 1, minutes),),
    )


def make_snapshot(assignments, periods, *, soft=(), unavailable=()):
    days = tuple(sorted({period.school_date for period in periods}))
    slots = tuple(
        sorted(
            {
                GridSlot(period.school_date.weekday(), period.start_local, period.end_local)
                for period in periods
            },
            key=lambda slot: (slot.day_of_week, slot.start_local),
        )
    )
    return PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=days[0],
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=slots,
        assignments=tuple(assignments),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=tuple(unavailable),
        soft_unavailable=tuple(soft),
    )


def period(day_offset, hour):
    day = MONDAY + timedelta(days=day_offset)
    return normalize_period(day, time(hour), time(hour + 1), TZ)


def test_option_value_combines_finish_and_teacher_gap_minutes_as_integer_costs():
    selected = weights(finish_early=1, teacher_gaps=4)

    value = option_value(selected, {"finish_early": 60, "teacher_gaps": -60})

    assert value == 1 * UNIT_COSTS["finish_early"] * 60 - 8 * UNIT_COSTS["teacher_gaps"] * 60
    assert option_value(selected, {"finish_early": 60, "teacher_gaps": 0}) == 60


def test_weighted_construction_reuses_rooms_for_per_assignment_and_period(monkeypatch):
    from app.scheduler.domain import capacity

    periods = (period(0, 9),)
    row = assignment(1, teacher_id=1, class_id=1, room_id=101)
    school = make_snapshot((row,), periods)
    real_capacity = capacity.rooms_for
    real_constructive = constructive.rooms_for
    calls = {}

    def counted_capacity(snapshot, assignment, period, *args, **kwargs):
        key = (assignment.assignment_id, period)
        calls[key] = calls.get(key, 0) + 1
        return real_capacity(snapshot, assignment, period, *args, **kwargs)

    def counted_constructive(snapshot, assignment, period, *args, **kwargs):
        key = (assignment.assignment_id, period)
        calls[key] = calls.get(key, 0) + 1
        return real_constructive(snapshot, assignment, period, *args, **kwargs)

    monkeypatch.setattr(capacity, "rooms_for", counted_capacity)
    monkeypatch.setattr(constructive, "rooms_for", counted_constructive)

    candidate = construct_schedule(school, periods, weights=weights())

    assert candidate is not None
    assert {(row.assignment_id, row.period, row.room_id) for row in candidate.lessons} == {
        (1, periods[0], 101)
    }
    assert calls[(1, periods[0])] == 3


def test_joint_assignment_weekly_score_counts_each_class_reference(monkeypatch):
    assignments = (
        assignment(1, teacher_id=1, class_id=1),
        assignment(2, teacher_id=2, class_id=2),
        replace(assignment(3, teacher_id=3, class_id=1), class_ids=(1, 2)),
    )
    periods = (period(7, 9), period(7, 10))
    # The origin includes the previous teaching day, as the metric's calendar does.
    school = replace(make_snapshot(assignments, periods), origin=MONDAY)
    # Class 1 kept assignment 1 at 9h the week before; class 2 had no lesson there.
    reference = CandidateSchedule(
        (ScheduledLesson(1, 1, period(0, 9), 101, 60, (ModuleSlice(10, 1, 0, 60),)),)
    )
    levels = dict.fromkeys(CRITERION_KEYS, 0)
    levels["weekly_stability"] = 4
    selected_weights = PriorityWeights(levels)
    captured = {}
    original_select = constructive._select_period

    def capture_scores(options, *, deadline, scores=None, fill_admitted=False):
        period_options = {row.assignment_id for row, _rooms in options}
        if not captured and 3 in period_options:
            captured.update(scores or {})
        return original_select(options, deadline=deadline, scores=scores)

    monkeypatch.setattr(constructive, "_select_period", capture_scores)

    candidate = construct_schedule(
        school,
        periods,
        weekly_reference=reference,
        weights=selected_weights,
    )

    assert candidate is not None
    # Class 1 kept another subject (no credit); class 2 had an empty hour (-credit).
    assert captured[(3, 103)][1] == option_value(selected_weights, {"weekly_stability": -60})


def test_joint_weekly_score_counts_a_match_and_ignores_a_different_lesson():
    periods = (period(0, 9),)
    row = replace(assignment(3, teacher_id=3, class_id=1), class_ids=(1, 2))
    school = make_snapshot((row,), periods)

    measures = constructive._option_measures(
        school,
        row,
        periods[0],
        credit=60,
        needed_evitar=frozenset(),
        occupancy={
            ("teacher", 3, MONDAY): [],
            ("class", 1, MONDAY): [],
            ("class", 2, MONDAY): [],
        },
        day_slots=school.grid_slots,
        counts_teacher_single_lessons=False,
        weekly_references=(3, 2),
        pace_lag=None,
    )

    assert measures["weekly_stability"] == 60


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        (3, 60),
        (2, 0),
        (WeeklyReference.EMPTY, -60),
        (WeeklyReference.NO_PREVIOUS_DAY, 0),
    ],
    ids=["same-lesson", "different-lesson", "empty-slot", "no-previous-day"],
)
def test_weekly_stability_measure_of_one_class_follows_its_previous_teaching_day(
    reference, expected
):
    periods = (period(0, 9),)
    row = assignment(3, teacher_id=3, class_id=1)
    school = make_snapshot((row,), periods)

    measures = constructive._option_measures(
        school,
        row,
        periods[0],
        credit=60,
        needed_evitar=frozenset(),
        occupancy={("teacher", 3, MONDAY): [], ("class", 1, MONDAY): []},
        day_slots=school.grid_slots,
        counts_teacher_single_lessons=False,
        weekly_references=(reference,),
        pace_lag=None,
    )

    assert measures.get("weekly_stability", 0) == expected


def test_weekly_history_compares_with_the_previous_teaching_day_not_an_older_lesson():
    """T06: an empty previous teaching day is a change, even when an older week taught the slot."""
    weeks = (period(0, 9), period(7, 9), period(14, 9))
    school = make_snapshot((assignment(2, teacher_id=2, class_id=1),), weeks)
    history = WeeklyHistory(school)
    week_one, week_two, week_three = (row.school_date for row in weeks)
    nine = weeks[0]
    history.record(1, week_one, nine.start_local, nine.end_local, 2)

    assert history.reference(1, week_two, nine.start_local, nine.end_local) == 2
    assert (
        history.reference(1, week_three, nine.start_local, nine.end_local) is WeeklyReference.EMPTY
    )


def test_weekly_history_skips_the_days_its_class_is_blocked_on():
    weeks = (period(0, 9), period(7, 9), period(14, 9))
    school = replace(
        make_snapshot((assignment(2, teacher_id=2, class_id=1),), weeks),
        class_blocked_dates={1: frozenset({weeks[1].school_date})},
    )
    history = WeeklyHistory(school)
    nine = weeks[0]
    history.record(1, weeks[0].school_date, nine.start_local, nine.end_local, 2)

    assert history.reference(1, weeks[2].school_date, nine.start_local, nine.end_local) == 2
    assert (
        history.reference(1, weeks[0].school_date, nine.start_local, nine.end_local)
        is WeeklyReference.NO_PREVIOUS_DAY
    )


def test_gap_priority_counts_empty_grid_slots_and_ignores_lunch_break_minutes():
    slots = (
        GridSlot(0, time(9), time(10)),
        GridSlot(0, time(10), time(11)),
        GridSlot(0, time(11), time(12)),
        GridSlot(0, time(14), time(15)),
        GridSlot(0, time(15), time(16)),
    )

    assert _gap_minutes(((11 * 60, 12 * 60), (14 * 60, 15 * 60)), slots) == 0
    assert _gap_minutes(((11 * 60, 12 * 60), (15 * 60, 16 * 60)), slots) == 60


def test_a_lesson_that_continues_its_neighbour_earns_its_credit_in_the_gap_measure():
    slots = (
        GridSlot(0, time(9), time(10)),
        GridSlot(0, time(10), time(11)),
        GridSlot(0, time(11), time(12)),
        GridSlot(0, time(14), time(15)),
    )
    nine = (9 * 60, 10 * 60)
    ten = (10 * 60, 11 * 60)
    afternoon = (14 * 60, 15 * 60)

    # T06: "aula seguida à anterior" is positive, so an adjacent lesson earns its credit.
    assert _gap_option_measure((nine,), ten, slots, credit=60) == 60
    # A lesson that leaves a gap keeps the gap delta alone (T06, I05).
    assert _gap_option_measure((nine,), afternoon, slots, credit=60) == -120


def test_teacher_gap_option_counts_the_last_lunch_slot_for_a_dispensed_teacher():
    from dataclasses import replace

    from app.scheduler.domain.candidate import TeacherPresenceRule

    grid_intervals = (
        (time(12, 30), time(12, 40)),
        (time(12, 40), time(12, 50)),
        (time(12, 50), time(13, 0)),
        (time(13, 0), time(13, 10)),
        (time(13, 10), time(13, 20)),
    )
    periods = tuple(normalize_period(MONDAY, start, end, TZ) for start, end in grid_intervals)
    row = assignment(1, teacher_id=1, class_id=1)
    school = replace(
        make_snapshot((row,), periods),
        lunch_rule=LunchRule(time(12, 30), time(13, 30), 30),
        teacher_presence=(TeacherPresenceRule(1, lunch_required=False),),
    )
    measures = constructive._option_measures(
        school,
        row,
        periods[2],
        credit=10,
        needed_evitar=frozenset(),
        occupancy={
            ("teacher", 1, MONDAY): [
                (start.hour * 60 + start.minute, end.hour * 60 + end.minute)
                for start, end in (grid_intervals[0], grid_intervals[-1])
            ],
            ("class", 1, MONDAY): [],
        },
        day_slots=school.grid_slots,
        counts_teacher_single_lessons=False,
        weekly_references=(),
        pace_lag=None,
    )

    assert measures["teacher_gaps"] == 10


def test_a_special_room_lesson_is_not_penalized_for_an_ineligible_home_room():
    periods = (period(0, 9), period(0, 10))
    row = replace(
        assignment(1, teacher_id=1, class_id=1),
        eligible_room_ids=frozenset({2}),
        needs_special_room=True,
    )
    school = replace(
        make_snapshot((row,), periods),
        home_rooms=(HomeRoom(1, 1),),
    )
    ignored_levels = dict.fromkeys(DEFAULT_LEVELS, 0)
    ignored_levels["finish_early"] = 1
    selected_levels = dict(ignored_levels, class_same_room=4)

    ignored = construct_schedule(school, periods, weights=PriorityWeights(ignored_levels))
    selected = construct_schedule(school, periods, weights=PriorityWeights(selected_levels))

    assert ignored is not None and selected is not None
    assert ignored.lessons[0].period == periods[0]
    assert selected.lessons[0].period == periods[0]


BREAK_GRID = tuple(
    GridSlot(0, time(hour, minute), time(hour + 1, minute))
    for hour, minute in ((9, 0), (10, 10), (11, 20), (12, 30), (13, 30), (14, 40))
)
PILOT_LUNCH = LunchRule(time(12, 30), time(14, 30), 60)


def minutes(hour, minute=0):
    return (hour * 60 + minute, hour * 60 + minute + 60)


def test_a_lesson_after_a_ten_minute_break_still_continues_its_neighbour():
    # A 10-minute break between grid slots does not make the next lesson a new start.
    assert _gap_option_measure((minutes(9),), minutes(10, 10), BREAK_GRID, credit=60) == 60


def test_the_lunch_hour_inside_the_window_is_not_a_free_period():
    morning, afternoon = minutes(11, 20), minutes(14, 40)

    # 12:30 and 13:30 are empty: one hour is lunch, the other is a free period.
    assert _gap_minutes((morning, afternoon), BREAK_GRID, PILOT_LUNCH) == 60
    # With 13:30 taught, the empty 12:30 is the lunch hour itself.
    assert _gap_minutes((morning, minutes(13, 30), afternoon), BREAK_GRID, PILOT_LUNCH) == 0
    # Without a lunch rule both empty hours are free periods, as before.
    assert _gap_minutes((morning, afternoon), BREAK_GRID) == 120


def test_constructive_gap_does_not_discount_lunch_fragments_separated_by_a_lesson():
    grid = tuple(
        GridSlot(0, time(start_hour, start_minute), time(end_hour, end_minute))
        for start_hour, start_minute, end_hour, end_minute in (
            (11, 20, 12, 0),
            (12, 0, 12, 40),
            (12, 40, 12, 50),
            (12, 50, 13, 30),
            (13, 30, 14, 30),
        )
    )
    intervals = (
        (11 * 60 + 20, 12 * 60),
        (12 * 60 + 40, 12 * 60 + 50),
        (13 * 60 + 30, 14 * 60 + 30),
    )

    assert _gap_minutes(intervals, grid, LunchRule(time(12), time(14), 60)) == 80


def test_joining_a_single_lesson_day_is_rewarded_and_opening_one_is_not_penalised():
    nine = (9 * 60, 10 * 60)
    ten = (10 * 60, 11 * 60)
    afternoon = (15 * 60, 16 * 60)

    assert _joined_day_gain((), nine) == 0
    assert _joined_day_gain((nine,), ten) == 1
    # An afternoon lesson joins the morning one: the day no longer has a single lesson.
    assert _joined_day_gain((nine,), afternoon) == 1
    assert _joined_day_gain((nine, ten), afternoon) == 0


def test_finish_early_priority_uses_first_two_weeks():
    dates = (0, 7, 14, 21)
    periods = tuple(period(offset, 9) for offset in dates)
    row = assignment(1, teacher_id=1, class_id=1, minutes=120)
    selected = weights(
        finish_early=4, **{key: 0 for key in DEFAULT_LEVELS if key != "finish_early"}
    )

    result = construct_schedule(make_snapshot((row,), periods), periods, weights=selected)

    assert [lesson.period.school_date for lesson in result.lessons] == [
        periods[0].school_date,
        periods[1].school_date,
    ]


def test_necessity_uses_a_strict_pacing_inequality():
    periods = tuple(period(offset, 9) for offset in (0, 7, 14, 21))
    row = assignment(1, teacher_id=1, class_id=1, minutes=120)
    snapshot = make_snapshot((row,), periods)
    ledger = AvailabilityLedger.build(snapshot, {1: periods}, {1: 120})

    assert ledger.is_necessary(row, periods[0]) is False
    assert ledger.is_necessary(row, periods[1]) is True
    ledger.place(row, 60)
    assert ledger.is_necessary(row, periods[2]) is False
    assert ledger.is_necessary(row, periods[3]) is True


def test_teacher_avoid_prefers_the_empty_hour_when_enabled_but_is_ignored_at_zero():
    periods = (period(0, 9), period(0, 10))
    row = assignment(1, teacher_id=1, class_id=1)
    avoid = (Unavailability(UnavailableResource.TEACHER, 1, periods[0]),)
    selected = weights(finish_early=1, teacher_preferences=4)
    ignored = weights(finish_early=1, teacher_preferences=0)

    preferred_result = construct_schedule(
        make_snapshot((row,), periods, soft=avoid), periods, weights=selected
    )
    ignored_result = construct_schedule(
        make_snapshot((row,), periods, soft=avoid), periods, weights=ignored
    )

    assert preferred_result.lessons[0].period == periods[1]
    assert ignored_result.lessons[0].period == periods[0]


def test_necessary_option_is_not_penalized_for_teacher_avoid():
    periods = tuple(period(day, hour) for day in range(5) for hour in (9, 10))
    row = assignment(1, teacher_id=1, class_id=1)
    avoid = tuple(
        Unavailability(UnavailableResource.TEACHER, 1, periods[day * 2]) for day in range(5)
    )
    impossible = tuple(
        Unavailability(UnavailableResource.TEACHER, 1, periods[day * 2 + 1]) for day in range(5)
    )
    selected = weights(finish_early=1, teacher_preferences=4)

    result = construct_schedule(
        make_snapshot((row,), periods, soft=avoid, unavailable=impossible),
        periods,
        weights=selected,
    )

    assert result.lessons[0].period == periods[0]


def test_period_selection_keeps_necessary_option_ahead_of_higher_value_option():
    periods = (period(0, 9), period(0, 10))
    necessary = assignment(1, teacher_id=1, class_id=1)
    optional = assignment(2, teacher_id=1, class_id=2)
    unavailable = (Unavailability(UnavailableResource.CLASS, 1, periods[1]),)
    selected = weights(finish_early=0, teacher_gaps=0, class_gaps=0)

    result = construct_schedule(
        make_snapshot((necessary, optional), periods, unavailable=unavailable),
        periods,
        weights=selected,
    )

    assert (
        next(lesson for lesson in result.lessons if lesson.period == periods[0]).assignment_id == 1
    )


def test_period_selection_prioritizes_necessary_options_before_value():
    necessary = assignment(1, teacher_id=1, class_id=1)
    optional = assignment(2, teacher_id=1, class_id=2)

    selected = _select_period(
        [(necessary, (101,)), (optional, (102,))],
        deadline=None,
        scores={(1, 101): (True, -10, 10), (2, 102): (False, 50, 1)},
    )

    assert [row.assignment_id for row, _room in selected] == [1]


def test_period_selection_uses_value_when_no_option_is_necessary():
    lower_value = assignment(1, teacher_id=1, class_id=1)
    higher_value = assignment(2, teacher_id=1, class_id=2)

    selected = _select_period(
        [(lower_value, (101,)), (higher_value, (102,))],
        deadline=None,
        scores={(1, 101): (False, -10, 1), (2, 102): (False, 50, 100)},
    )

    assert [row.assignment_id for row, _room in selected] == [2]


def test_period_repair_is_bounded_by_deterministic_time_so_the_schedule_repeats(monkeypatch):
    """I03: the repair solve must not stop on wall-clock time, or runs under load differ."""
    recorded = []
    solver_class = constructive.cp_model.CpSolver

    class RecordingSolver(solver_class):
        def Solve(self, model):
            recorded.append(
                (self.parameters.max_time_in_seconds, self.parameters.max_deterministic_time)
            )
            return super().Solve(model)

    monkeypatch.setattr(constructive.cp_model, "CpSolver", RecordingSolver)
    first = assignment(1, teacher_id=1, class_id=1)
    second = assignment(2, teacher_id=1, class_id=2)

    _select_period(
        [(first, (101,)), (second, (102,))],
        deadline=None,
        scores={(1, 101): (False, 5, 1), (2, 102): (False, 5, 1)},
    )

    assert len(recorded) == 1
    wall_limit, deterministic_limit = recorded[0]
    assert wall_limit == float("inf")
    assert deterministic_limit == constructive.PERIOD_REPAIR_DETERMINISTIC_TIME


def test_unweighted_period_repair_keeps_its_wall_clock_limit(monkeypatch):
    """I02: without weights the repair solve keeps the 0.1 s limit it had before priorities."""
    recorded = []
    solver_class = constructive.cp_model.CpSolver

    class RecordingSolver(solver_class):
        def Solve(self, model):
            recorded.append(
                (self.parameters.max_time_in_seconds, self.parameters.max_deterministic_time)
            )
            return super().Solve(model)

    monkeypatch.setattr(constructive.cp_model, "CpSolver", RecordingSolver)
    joint = Assignment(1, (1, 2), 1, 1, frozenset({101}), (ModuleRequirement(10, 1, 60),))
    first = assignment(2, teacher_id=2, class_id=1)
    second = assignment(3, teacher_id=3, class_id=2)

    _select_period([(joint, (101,)), (first, (102,)), (second, (103,))], deadline=None)

    assert recorded == [(0.1, float("inf"))]


def test_weighted_joint_construction_repeats_the_same_schedule():
    """I03: the weighted period repair stops on deterministic time, so runs repeat."""
    fixture = build_joint_typology_fixture(12)
    weights = PriorityWeights(DEFAULT_LEVELS)

    first = construct_schedule(fixture.snapshot, fixture.periods, weights=weights)
    second = construct_schedule(fixture.snapshot, fixture.periods, weights=weights)

    assert first is not None
    assert repr(first.lessons) == repr(second.lessons)


def test_urgency_order_survives_capacities_too_large_for_raw_minute_coefficients():
    """The objective ranks urgencies, so huge capacities cannot overflow the model."""
    # Raw minutes give coefficients near 4e18 each: their sum leaves int64 and CP-SAT
    # rejects the model, so the greedy fill would keep the less urgent option 1.
    later = assignment(1, teacher_id=1, class_id=1)
    earlier = assignment(2, teacher_id=1, class_id=2)
    other = assignment(3, teacher_id=3, class_id=3)
    huge = 22 * 10**13

    selected = _select_period(
        [(later, (101,)), (earlier, (102,)), (other, (103,))],
        deadline=None,
        scores={
            (1, 101): (True, 1000, huge),
            (2, 102): (True, 1000, 1),
            (3, 103): (True, 1000, huge),
        },
    )

    assert sorted(row.assignment_id for row, _room in selected) == [2, 3]


def test_availability_order_precedes_value_only_for_necessary_options():
    later = assignment(1, teacher_id=1, class_id=1)
    earlier = assignment(2, teacher_id=1, class_id=2)

    selected = _select_period(
        [(later, (101,)), (earlier, (102,))],
        deadline=None,
        scores={(1, 101): (True, 40, 20), (2, 102): (True, -10, 10)},
    )

    assert [row.assignment_id for row, _room in selected] == [2]


def test_a_fill_pass_follows_the_priorities_when_empty_hours_left_both_passes_short(
    monkeypatch,
):
    """T11: before giving up the priorities, one pass fills every teachable hour."""
    calls = []
    built = object()

    def fake_pass(*_args, strict, fill=False, **_kwargs):
        calls.append((strict, fill))
        return (built if fill else None), 1, False

    monkeypatch.setattr(constructive, "_construct_pass", fake_pass)
    no_rules = SimpleNamespace(school_rules=None)
    result = construct_schedule(no_rules, (), weights=PriorityWeights(DEFAULT_LEVELS))

    assert result is built
    assert calls == [(True, False), (False, False), (False, True)]
    # Without weights there is no fill pass: the legacy flow stays as it was (I02).
    calls.clear()
    assert construct_schedule(no_rules, ()) is None
    assert calls == [(True, False), (False, False)]


def test_the_fill_pass_teaches_an_option_whatever_its_value():
    assert constructive._fills_hour(-500, 0, strict=True) is False
    assert constructive._fills_hour(-500, 0, strict=False, fill=True) is True


def test_weekly_stability_follows_the_previous_week_not_the_first_one():
    # Three Mondays, 9h and 10h. Week 1 is forced to A-B and week 2 to B-A by the
    # teachers' Impossível hours; week 3 is free. Repeating the previous week (B-A)
    # changes nothing from week 2 to week 3, as the weekly-stability metric counts.
    mondays = (0, 7, 14)
    periods = tuple(period(day, hour) for day in mondays for hour in (9, 10))
    first = assignment(1, teacher_id=1, class_id=1, minutes=180, room_id=100)
    second = assignment(2, teacher_id=2, class_id=1, minutes=180, room_id=100)
    blocked = (
        Unavailability(UnavailableResource.TEACHER, 2, period(0, 9)),
        Unavailability(UnavailableResource.TEACHER, 1, period(7, 9)),
    )
    school = make_snapshot((first, second), periods, unavailable=blocked)

    result = construct_schedule(school, periods, weights=weights())

    assert result is not None
    week_three = {
        lesson.period.start_local.hour: lesson.assignment_id
        for lesson in result.lessons
        if lesson.period.school_date == period(14, 9).school_date
    }
    assert week_three == {9: 2, 10: 1}


def test_the_relaxed_and_fill_passes_teach_an_admitted_option_with_a_negative_value():
    """T07, T11: an option the pass admits fills its hour even when its value is negative."""
    row = assignment(1, teacher_id=1, class_id=1)

    # The strict pass never admits it, so the repair keeps the hour empty.
    assert _select_period([(row, (101,))], deadline=None, scores={(1, 101): (False, -10, 1)}) == []
    assert _select_period(
        [(row, (101,))], deadline=None, scores={(1, 101): (False, -10, 1)}, fill_admitted=True
    ) == [(row, 101)]


def test_admitted_options_fill_the_most_hours_before_comparing_values():
    # Teacher 1 can teach class 1 (value -5) or class 2 (value 40); teacher 2 can only
    # teach class 1 (value -30). Filling both hours beats the single best value.
    first = assignment(1, teacher_id=1, class_id=1)
    second = assignment(2, teacher_id=1, class_id=2)
    third = assignment(3, teacher_id=2, class_id=1)
    scores = {(1, 101): (False, -5, 1), (2, 102): (False, 40, 1), (3, 103): (False, -30, 1)}

    selected = _select_period(
        [(first, (101,)), (second, (102,)), (third, (103,))],
        deadline=None,
        scores=scores,
        fill_admitted=True,
    )

    assert sorted(row.assignment_id for row, _room in selected) == [2, 3]


def test_weighted_strict_pass_never_dodges_an_evitar_hour_by_teaching_after_the_preferred_end():
    """T09: the strict pass stays in the window; the relaxed pass teaches the Evitar hour."""
    in_window = period(0, 9)
    after_window = period(1, 9)
    periods = (in_window, after_window)
    # Only an update (ADAPTIVE_RECOVERY) reaches past the preferred end; the window must bind there.
    school = replace(
        make_snapshot(
            (assignment(1, teacher_id=1, class_id=1),),
            periods,
            soft=(Unavailability(UnavailableResource.TEACHER, 1, in_window),),
        ),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        preferred_end_date=MONDAY,
    )

    result = construct_schedule(
        school, periods, weights=weights(finish_early=1, teacher_preferences=4)
    )

    assert result is not None
    assert [row.period for row in result.lessons] == [in_window]


def scarce_class_pass(day_slots: int, minutes: int):
    """One class with an option at each hour of a Monday; the previous Monday's 9h is empty.

    That empty slot makes the weekly reference EMPTY, so the 9h option starts at -480
    (weekly stability at level 1, unit cost 8, 60 minutes). Scarcity adds up to 32 x credit.
    """
    unavailable = (Unavailability(UnavailableResource.CLASS, 1, period(0, 9)),)
    periods = (period(0, 9), *(period(7, 9 + hour) for hour in range(day_slots)))
    row = assignment(1, teacher_id=1, class_id=1, minutes=minutes)
    school = make_snapshot((row,), periods, unavailable=unavailable)
    levels = dict.fromkeys(CRITERION_KEYS, 0)
    levels["finish_early"] = 1
    levels["weekly_stability"] = 1
    candidate, _refused, _paced_out = constructive._construct_pass(
        school,
        periods,
        deadline=None,
        should_cancel=None,
        weekly_reference=None,
        weights=PriorityWeights(levels),
        strict=False,
    )
    return candidate


def first_taught_start(candidate):
    return min(lesson.period.start_utc for lesson in candidate.lessons)


def test_a_fully_booked_class_teaches_its_option():
    """T07: a class with no room left is taught, whatever the school's other levels are."""
    booked = scarce_class_pass(day_slots=2, minutes=120)

    assert booked is not None
    assert first_taught_start(booked) == period(7, 9).start_utc


def test_scarcity_is_the_tightness_times_the_unit_cost_with_no_spread():
    """T07: the push to teach is the tightness times the unit cost. No level spreads lessons."""
    # 180 minutes in 240 of capacity is tightness 3/4.
    periods = tuple(period(7, 9 + hour) for hour in range(4))
    row = assignment(1, teacher_id=1, class_id=1, minutes=180)
    school = make_snapshot((row,), periods)
    ledger = AvailabilityLedger.build(school, {1: periods}, {1: 180})

    assert constructive._scarcity(ledger, row, periods[0], 60) == round(32 * 60 * Fraction(3, 4))


def test_scarcity_teaches_a_tight_class_its_negative_option_now_and_leaves_an_ample_one_empty():
    """T07: an empty hour in a tight calendar is not free, so the scarcity term admits it."""
    # Tight: 120 minutes in 240 minutes of capacity, not necessary: teach 9h now.
    tight = scarce_class_pass(day_slots=4, minutes=120)
    # Ample: 60 minutes in 480 minutes of capacity: 9h stays empty, the pace teaches 10h.
    ample = scarce_class_pass(day_slots=8, minutes=60)

    assert tight is not None
    assert first_taught_start(tight) == period(7, 9).start_utc
    assert ample is not None
    assert first_taught_start(ample) == period(7, 10).start_utc


def _repair_model_digests(monkeypatch):
    """Digests of the serialized repair models, in the order the period repair solves them."""
    digests = []
    solver_class = constructive.cp_model.CpSolver

    class RecordingSolver(solver_class):
        def Solve(self, model):
            digests.append(hashlib.sha256(str(model.Proto()).encode()).hexdigest()[:16])
            return super().Solve(model)

    monkeypatch.setattr(constructive.cp_model, "CpSolver", RecordingSolver)
    return digests


def test_period_repair_models_keep_their_variables_hints_and_objective(monkeypatch):
    """The repair model is built faster, but it stays the same model (perf, schedules unchanged)."""
    digests = _repair_model_digests(monkeypatch)
    first = assignment(1, teacher_id=1, class_id=1)
    second = assignment(2, teacher_id=2, class_id=2)
    third = assignment(3, teacher_id=1, class_id=3)
    weighted = [(first, (101, 102)), (second, (102, 103)), (third, (103,))]
    scores = {
        (1, 101): (True, 5, 2),
        (1, 102): (False, 3, 0),
        (2, 102): (False, -4, 0),
        (2, 103): (False, 0, 1),
        (3, 103): (False, 0, 0),
    }
    joint = Assignment(1, (1, 2), 1, 1, frozenset({101}), (ModuleRequirement(10, 1, 60),))
    unweighted = [
        (joint, (101,)),
        (assignment(2, teacher_id=2, class_id=1), (102,)),
        (assignment(3, teacher_id=3, class_id=2), (103,)),
    ]

    _select_period(weighted, deadline=None, scores=scores)
    _select_period(weighted, deadline=None, scores=scores, fill_admitted=True)
    _select_period(unweighted, deadline=None)
    _select_period([], deadline=None, scores={})

    assert digests == [
        "0c8c1ffb6149da58",
        "aec05e7976e8e8af",
        "c88676210ce40157",
        "ac0f6fa4c831f375",
    ]


def run_pass(school, periods, *, weights_value, strict):
    return constructive._construct_pass(
        school,
        periods,
        deadline=None,
        should_cancel=None,
        weekly_reference=None,
        weights=weights_value,
        strict=strict,
    )


def pace_school(*, evitar: bool):
    """Five teachers, each with a 10 h class of 600 min, over three weeks of 10 hours.

    With ``evitar`` every teacher's Evitar covers weeks one and two, so the strict pass
    refuses those hours and falls behind the linear pace; without it the pass stays on pace.
    """
    periods = tuple(
        period(7 * week + day, hour) for week in range(3) for day in range(5) for hour in (9, 10)
    )
    rows = tuple(
        assignment(identity, teacher_id=identity, class_id=identity, minutes=600)
        for identity in range(1, 6)
    )
    soft = (
        tuple(
            Unavailability(UnavailableResource.TEACHER, identity, slot)
            for identity in range(1, 6)
            for slot in periods[:20]
        )
        if evitar
        else ()
    )
    return make_snapshot(rows, periods, soft=soft), periods


def test_a_strict_pass_behind_pace_for_two_weeks_gives_up_and_the_relaxed_pass_follows():
    """Schedule priorities T07, pace abort: the strict pass stops early and the relaxed pass runs."""
    school, periods = pace_school(evitar=True)

    candidate, refused, paced_out = run_pass(school, periods, weights_value=weights(), strict=True)
    relaxed, _refused, _paced = run_pass(school, periods, weights_value=weights(), strict=False)

    assert candidate is None
    assert paced_out is True
    assert refused > 0
    assert relaxed is not None
    assert construct_schedule(school, periods, weights=weights()) == relaxed


def test_a_strict_pass_on_pace_does_not_give_up():
    school, periods = pace_school(evitar=False)

    candidate, _refused, paced_out = run_pass(school, periods, weights_value=weights(), strict=True)

    assert candidate is not None
    assert paced_out is False


def test_an_unweighted_strict_pass_never_gives_up_on_pace():
    """I02: the pace abort is for weighted passes only."""
    school, periods = pace_school(evitar=True)

    _candidate, _refused, paced_out = run_pass(school, periods, weights_value=None, strict=True)

    assert paced_out is False
