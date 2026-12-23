"""Repair keeps a class day from two internal gap hours (owner rules, 23 Oct 2026).

The published week has class 1 lessons at 12h and 15h on Monday. Assignments 3 and 4 are missing.
Without the excess term the repair puts assignment 4 at 11h and assignment 3 at 9h, which leaves
13h and 14h empty: two internal gap hours. With the term, assignment 3 moves to 14h and the
class day keeps one gap hour. The Evitar hours of teachers 3 and 4 come from the same scenario.
"""

from dataclasses import replace
from datetime import date, time, timedelta
from time import monotonic

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
from app.scheduler.domain.priority_value import _gap_minutes, _local_interval
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 14)
DAYS = tuple(MONDAY + timedelta(days=offset) for offset in range(5))
HOURS = (9, 10, 11, 12, 13, 14, 15)
# (teacher, day of September 2026, hour) where the teacher wants no lesson (Evitar).
EVITAR = (
    (3, 14, 10),
    (3, 14, 11),
    (3, 14, 12),
    (3, 14, 13),
    (3, 14, 15),
    (3, 17, 12),
    (3, 18, 15),
    (4, 14, 10),
    (4, 14, 12),
    (4, 14, 13),
    (4, 14, 14),
    (4, 15, 9),
    (4, 15, 12),
    (4, 15, 14),
    (4, 16, 11),
    (4, 16, 15),
    (4, 18, 15),
)


def window(day, hour):
    return normalize_period(day, time(hour), time(hour + 1), TZ)


def published_lesson(lesson_id, hour):
    return ScheduledLesson(
        lesson_id,
        lesson_id,
        window(MONDAY, hour),
        100 + lesson_id,
        60,
        (ModuleSlice(lesson_id, lesson_id * 10, 0, 60),),
        teacher_id=None,
        class_ids=(1,),
    )


def school():
    assignments = tuple(
        Assignment(
            identity,
            (1,),
            identity,
            identity,
            frozenset({100 + identity}),
            (ModuleRequirement(identity * 10, 1, 60),),
        )
        for identity in range(1, 5)
    )
    evitar = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, window(date(2026, 9, day), hour))
        for teacher, day, hour in EVITAR
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        origin=MONDAY,
        preferred_end_date=DAYS[-1],
        hard_end_date=DAYS[-1],
        timezone_name=TZ,
        grid_slots=tuple(GridSlot(0, time(hour), time(hour + 1)) for hour in HOURS),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        soft_unavailable=evitar,
        lunch_rule=None,
        baseline_lessons=(published_lesson(1, 12), published_lesson(2, 15)),
    )
    periods = tuple(window(day, hour) for day in DAYS for hour in HOURS)
    return snapshot, periods


def monday_internal_gap_minutes(snapshot, candidate):
    intervals = [
        (row.period.start_local.hour * 60, row.period.end_local.hour * 60)
        for row in candidate.lessons
        if row.period.school_date == MONDAY
    ]
    return _gap_minutes(intervals, snapshot.grid_slots, None)


def test_repair_keeps_class_one_from_two_internal_gap_hours_on_monday():
    snapshot, periods = school()

    candidate = construct_recovery(
        snapshot,
        periods,
        deadline=monotonic() + 60,
        weights=PriorityWeights(dict(DEFAULT_LEVELS)),
    )

    assert candidate is not None
    assert monday_internal_gap_minutes(snapshot, candidate) <= 60


def necessary_afternoon_school():
    """Monday: class 1 keeps its lessons at 9h and 10h, and assignment 3 is missing.

    Teacher 3 is Evitar at 11h and free at 11h and 14h only. The Evitar skip refuses 11h in the
    strict pass, so the remaining hour is necessary at 14h. 14h would leave the class two gap
    hours; 11h is the valid position next to its lessons. Repair must keep the class day compact.
    """
    assignments = tuple(
        Assignment(
            identity,
            (1,),
            identity,
            identity,
            frozenset({100 + identity}),
            (ModuleRequirement(identity * 10, 1, 60),),
        )
        for identity in range(1, 4)
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        origin=MONDAY,
        preferred_end_date=MONDAY,
        hard_end_date=MONDAY,
        timezone_name=TZ,
        grid_slots=tuple(GridSlot(0, time(hour), time(hour + 1)) for hour in HOURS),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=tuple(
            Unavailability(UnavailableResource.TEACHER, 3, window(MONDAY, hour))
            for hour in (12, 13, 15)
        ),
        soft_unavailable=(Unavailability(UnavailableResource.TEACHER, 3, window(MONDAY, 11)),),
        lunch_rule=None,
        baseline_lessons=(published_lesson(1, 9), published_lesson(2, 10)),
    )
    periods = tuple(window(MONDAY, hour) for hour in HOURS)
    return snapshot, periods


def test_necessary_lesson_takes_the_valid_position_beside_class_lessons():
    snapshot, periods = necessary_afternoon_school()

    candidate = construct_recovery(
        snapshot,
        periods,
        deadline=monotonic() + 60,
        weights=PriorityWeights(dict(DEFAULT_LEVELS)),
    )

    assert candidate is not None
    hour_of = {row.assignment_id: row.period.start_local.hour for row in candidate.lessons}
    assert hour_of[3] == 11
    assert monday_internal_gap_minutes(snapshot, candidate) <= 60


def test_complete_generation_takes_the_valid_position_beside_class_lessons():
    snapshot, periods = necessary_afternoon_school()
    open_hours = {1: {9}, 2: {10}, 3: {11, 14}}
    snapshot = replace(
        snapshot,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        baseline_lessons=(),
        unavailable=tuple(
            Unavailability(UnavailableResource.TEACHER, teacher, period)
            for teacher, hours in open_hours.items()
            for period in periods
            if period.start_local.hour not in hours
        ),
    )

    candidate = construct_schedule(snapshot, periods, weights=default_weights())

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    hour_of = {row.assignment_id: row.period.start_local.hour for row in candidate.lessons}
    assert hour_of == {1: 9, 2: 10, 3: 11}


def default_weights():
    return PriorityWeights(dict(DEFAULT_LEVELS))


def _one_day_snapshot(assignments, hours, unavailable=(), **changes):
    values = dict(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MONDAY,
        preferred_end_date=MONDAY,
        hard_end_date=MONDAY,
        timezone_name=TZ,
        grid_slots=tuple(GridSlot(0, time(hour), time(hour + 1)) for hour in hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=tuple(unavailable),
        lunch_rule=None,
    )
    values.update(changes)
    periods = tuple(window(MONDAY, hour) for hour in hours)
    return PlanningSnapshot(**values), periods


def class_day_gap_minutes(snapshot, candidate, class_id, day):
    intervals = [
        _local_interval(row.period)
        for row in candidate.lessons
        if row.period.school_date == day
        and class_id in snapshot.assignment_for(row.assignment_id).class_ids
    ]
    return _gap_minutes(intervals, snapshot.day_grid(day.weekday()), snapshot.lunch_rule)


def overloaded_school():
    """Class 2 needs 7h in a 4h day; class 1's late lesson is only at 12h."""
    hours = (9, 10, 11, 12)
    periods = tuple(window(MONDAY, hour) for hour in hours)
    assignments = (
        Assignment(1, (1,), 1, 1, frozenset({101}), (ModuleRequirement(10, 1, 60),)),
        Assignment(2, (1,), 2, 2, frozenset({102}), (ModuleRequirement(20, 1, 60),)),
        Assignment(3, (2,), 3, 3, frozenset({103}), (ModuleRequirement(30, 1, 420),)),
    )
    unavailable = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for teacher, open_hour in ((1, 9), (2, 12))
        for period in periods
        if period.start_local.hour != open_hour
    )
    return _one_day_snapshot(assignments, hours, unavailable)


def test_generation_refuses_the_late_hour_when_hours_may_stay_unplaced():
    snapshot, periods = overloaded_school()

    candidate = construct_schedule(
        snapshot,
        periods,
        weights=default_weights(),
        allow_partial=True,
    )

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert class_day_gap_minutes(snapshot, candidate, 1, MONDAY) <= 60
    assert [(row.assignment_id, row.minutes) for row in candidate.unplaced] == [
        (2, 60),
        (3, 180),
    ]


def test_update_refuses_the_late_hour_when_hours_may_stay_unplaced():
    snapshot, periods = overloaded_school()
    snapshot = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)

    candidate = construct_recovery(
        snapshot,
        periods,
        deadline=monotonic() + 60,
        weights=default_weights(),
        allow_partial=True,
    )

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert class_day_gap_minutes(snapshot, candidate, 1, MONDAY) <= 60
    assert [(row.assignment_id, row.minutes) for row in candidate.unplaced] == [
        (2, 60),
        (3, 180),
    ]


def complete_two_gap_school():
    """Class 1 only fits with 9h and 12h on Monday: two internal gap hours."""
    hours = (9, 10, 11, 12)
    periods = tuple(window(MONDAY, hour) for hour in hours)
    assignments = (
        Assignment(1, (1,), 1, 1, frozenset({101}), (ModuleRequirement(10, 1, 60),)),
        Assignment(2, (1,), 2, 2, frozenset({102}), (ModuleRequirement(20, 1, 60),)),
    )
    unavailable = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for teacher, open_hour in ((1, 9), (2, 12))
        for period in periods
        if period.start_local.hour != open_hour
    )
    return _one_day_snapshot(assignments, hours, unavailable)


def test_complete_year_still_takes_a_two_gap_day():
    for update in (False, True):
        snapshot, periods = complete_two_gap_school()
        if update:
            snapshot = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
            candidate = construct_recovery(
                snapshot,
                periods,
                deadline=monotonic() + 60,
                weights=default_weights(),
                allow_partial=False,
            )
        else:
            candidate = construct_schedule(
                snapshot,
                periods,
                weights=default_weights(),
                allow_partial=False,
            )

        assert candidate is not None
        assert validate_candidate(snapshot, candidate).valid
        assert candidate.unplaced == ()
        assert class_day_gap_minutes(snapshot, candidate, 1, MONDAY) == 120


def presence_gap_school():
    """Teacher 2 needs 10h and 13h; the second lesson leaves two class gap hours."""
    hours = (9, 10, 11, 12, 13)
    periods = tuple(window(MONDAY, hour) for hour in hours)
    assignments = (
        Assignment(1, (1,), 1, 1, frozenset({101}), (ModuleRequirement(10, 1, 60),)),
        Assignment(2, (1,), 2, 2, frozenset({102}), (ModuleRequirement(20, 1, 120),)),
    )
    open_hours = {1: {9}, 2: {10, 13}}
    unavailable = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for teacher, hours_open in open_hours.items()
        for period in periods
        if period.start_local.hour not in hours_open
    )
    return _one_day_snapshot(
        assignments,
        hours,
        unavailable,
        teacher_presence=(TeacherPresenceRule(2, False, 120, 240),),
    )


def test_presence_run_does_not_book_a_lesson_that_opens_two_gap_hours():
    snapshot, periods = presence_gap_school()

    candidate = construct_schedule(
        snapshot,
        periods,
        weights=default_weights(),
        allow_partial=True,
    )

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert class_day_gap_minutes(snapshot, candidate, 1, MONDAY) <= 60
    assert all(row.assignment_id != 2 for row in candidate.lessons)
    assert [(row.assignment_id, row.minutes) for row in candidate.unplaced] == [(2, 120)]
