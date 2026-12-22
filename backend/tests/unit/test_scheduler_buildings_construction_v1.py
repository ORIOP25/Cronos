"""F3-R01..R06, F3-R27 and F3-I08 in constructors, compaction, rooms and exact model (W17, W18)."""

from __future__ import annotations

from datetime import date, time, timedelta
from time import monotonic

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    ClassBuildingDayRule,
    GridSlot,
    HomeRoom,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.diagnostics import (
    DiagnosisCode,
    diagnose_partial,
    unplaced_cause_map,
)
from app.scheduler.domain.home_rooms import home_room_misses
from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
from app.scheduler.domain.priority_value import _room_value
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import _lunch_cache_salt, solve_placement
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.room_assignment import assign_rooms_by_period

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
PREFERRED = date(2026, 10, 2)  # Friday
HARD = date(2026, 10, 9)
MONDAY = ORIGIN
WEDNESDAY = date(2026, 9, 23)
CUTOFF_WEDNESDAY = date(2026, 9, 30)


def _period(day: date, start: time, end: time, *, building_id: int | None = None):
    return normalize_period(day, start, end, TZ, building_id=building_id)


def _assignment(
    assignment_id: int = 1,
    *,
    class_ids: tuple[int, ...] = (10,),
    teacher_id: int = 201,
    room_ids: frozenset[int] = frozenset({301}),
    subject_id: int = 101,
    module_id: int = 1,
    minutes: int = 60,
) -> Assignment:
    return Assignment(
        assignment_id=assignment_id,
        class_ids=class_ids,
        subject_id=subject_id,
        teacher_id=teacher_id,
        eligible_room_ids=room_ids,
        modules=(ModuleRequirement(module_id, 1, minutes),),
    )


def _lesson(
    lesson_id: int,
    assignment_id: int,
    when,
    *,
    room_id: int = 301,
    module_id: int = 1,
) -> ScheduledLesson:
    minutes = when.duration_minutes
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=when,
        room_id=room_id,
        credit_minutes=minutes,
        slices=(ModuleSlice(lesson_id, module_id, 0, minutes),),
    )


def _slots(*periods) -> tuple[GridSlot, ...]:
    seen: list[tuple] = []
    slots: list[GridSlot] = []
    for period in periods:
        key = (
            period.school_date.weekday(),
            period.start_local,
            period.end_local,
            period.building_id,
        )
        if key in seen:
            continue
        seen.append(key)
        slots.append(
            GridSlot(
                period.school_date.weekday(),
                period.start_local,
                period.end_local,
                period.building_id,
            )
        )
    return tuple(slots)


def _snapshot(assignments, *, slots, **changes) -> PlanningSnapshot:
    values = {
        "strategy": SchedulingStrategy.COMPLETE_GENERATION,
        "origin": ORIGIN,
        "preferred_end_date": PREFERRED,
        "hard_end_date": HARD,
        "timezone_name": TZ,
        "grid_slots": tuple(slots),
        "assignments": tuple(assignments),
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": (),
    }
    values.update(changes)
    return PlanningSnapshot(**values)


def _two_building_assignments():
    return (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), module_id=1),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=201,
            room_ids=frozenset({302}),
            subject_id=102,
            module_id=2,
        ),
    )


def _building_maps(**changes):
    values = {
        "class_building_ids": {10: 1, 11: 2},
        "room_building": {301: 1, 302: 2},
        "building_grid": {1: 1, 2: 2},
    }
    values.update(changes)
    return values


def _exact(snapshot, periods):
    return solve_placement(
        snapshot,
        periods,
        time_limit_seconds=10,
        num_workers=1,
        random_seed=1,
        stop_at_first_complete=True,
    )


def _lesson_starts(candidate):
    return sorted((row.assignment_id, row.period.start_local) for row in candidate.lessons)


def _teacher_intervals(candidate, snapshot):
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    rows = sorted(
        (
            (row.period.start_utc, row.period.end_utc)
            for row in candidate.lessons
            if (row.teacher_id or assignments[row.assignment_id].teacher_id) == 201
        ),
    )
    return rows


def _assert_no_overlap(intervals):
    for (_, previous_end), (start, _) in zip(intervals, intervals[1:], strict=False):
        assert start >= previous_end


def _assert_single_switch(candidate, snapshot):
    from app.scheduler.domain.travel import building_switches

    assignments = {row.assignment_id: row for row in snapshot.assignments}
    by_teacher_day = {}
    for row in candidate.lessons:
        teacher_id = row.teacher_id or assignments[row.assignment_id].teacher_id
        day = (teacher_id, row.period.school_date)
        by_teacher_day.setdefault(day, []).append(row)
    for rows in by_teacher_day.values():
        assert len(building_switches(snapshot, rows)) <= 1


# ---------------------------------------------------------------------------
# F3-R01: lessons in different buildings that overlap in real minutes
# ---------------------------------------------------------------------------


def test_f3_r01_construction_never_overlaps_lessons_in_different_buildings() -> None:
    b2_early = _period(MONDAY, time(8, 30), time(9, 30), building_id=2)
    b1_early = _period(MONDAY, time(9), time(10), building_id=1)
    b1_late = _period(MONDAY, time(10, 30), time(11, 30), building_id=1)
    b2_late = _period(MONDAY, time(10, 30), time(11, 30), building_id=2)
    periods = (b2_early, b1_early, b1_late, b2_late)
    snapshot = _snapshot(
        _two_building_assignments(),
        slots=_slots(*periods),
        **_building_maps(),
    )

    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert _lesson_starts(candidate) == [(1, time(10, 30)), (2, time(8, 30))]
    intervals = _teacher_intervals(candidate, snapshot)
    _assert_no_overlap(intervals)


def test_f3_r01_exact_model_never_overlaps_lessons_in_different_buildings() -> None:
    b2_early = _period(MONDAY, time(8, 30), time(9, 30), building_id=2)
    b1_early = _period(MONDAY, time(9), time(10), building_id=1)
    b1_late = _period(MONDAY, time(10, 30), time(11, 30), building_id=1)
    b2_late = _period(MONDAY, time(10, 30), time(11, 30), building_id=2)
    periods = (b2_early, b1_early, b1_late, b2_late)
    snapshot = _snapshot(
        _two_building_assignments(),
        slots=_slots(*periods),
        **_building_maps(),
    )

    outcome = _exact(snapshot, periods)

    assert outcome.status == "COMPLETE"
    candidate = outcome.candidate
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert len(candidate.lessons) == 2
    _assert_no_overlap(_teacher_intervals(candidate, snapshot))


# ---------------------------------------------------------------------------
# F3-R02: short travel between buildings
# ---------------------------------------------------------------------------


def _r02_periods(*, with_on_time: bool):
    morning = _period(MONDAY, time(11, 25), time(12, 25), building_id=1)
    too_soon = _period(MONDAY, time(12, 30), time(13, 30), building_id=2)
    if not with_on_time:
        return morning, too_soon, (morning, too_soon)
    on_time = _period(MONDAY, time(13), time(14), building_id=2)
    return morning, on_time, (morning, too_soon, on_time)


def test_f3_r02_construction_picks_the_period_after_the_travel_gap() -> None:
    morning, on_time, periods = _r02_periods(with_on_time=True)
    snapshot = _snapshot(_two_building_assignments(), slots=_slots(*periods), **_building_maps())

    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert _lesson_starts(candidate) == [(1, time(11, 25)), (2, time(13))]


def test_f3_r02_exact_model_picks_the_period_after_the_travel_gap() -> None:
    morning, on_time, periods = _r02_periods(with_on_time=True)
    snapshot = _snapshot(_two_building_assignments(), slots=_slots(*periods), **_building_maps())

    outcome = _exact(snapshot, periods)

    assert outcome.status == "COMPLETE"
    candidate = outcome.candidate
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert _lesson_starts(candidate) == [(1, time(11, 25)), (2, time(13))]


def test_f3_r02_unplaced_hours_when_only_the_too_soon_period_exists() -> None:
    morning, too_soon, periods = _r02_periods(with_on_time=False)
    snapshot = _snapshot(_two_building_assignments(), slots=_slots(*periods), **_building_maps())

    candidate = construct_schedule(snapshot, periods, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert _lesson_starts(candidate) == [(1, time(11, 25))]
    assert [(row.assignment_id, row.module_id) for row in candidate.unplaced] == [(2, 2)]
    causes = unplaced_cause_map(snapshot, candidate, periods)
    assert causes[(2, 2)] is DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS
    diagnoses = diagnose_partial(snapshot, candidate, periods)
    travel = [row for row in diagnoses if row.code is DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS]
    assert travel
    assert travel[0].affected_teacher_ids == (201,)


def test_f3_r02_exact_model_is_infeasible_when_only_the_too_soon_period_exists() -> None:
    morning, too_soon, periods = _r02_periods(with_on_time=False)
    snapshot = _snapshot(_two_building_assignments(), slots=_slots(*periods), **_building_maps())

    outcome = _exact(snapshot, periods)

    assert outcome.status == "INFEASIBLE"
    assert outcome.candidate is None


# ---------------------------------------------------------------------------
# F3-R03: travel time does not count as lunch break
# ---------------------------------------------------------------------------


def _r03_setup():
    rule = LunchRule(window_start=time(12), window_end=time(14, 30), minimum_minutes=60)
    morning = _period(MONDAY, time(11, 25), time(12, 25), building_id=1)
    too_early = _period(MONDAY, time(13, 30), time(14, 30), building_id=2)
    on_time = _period(MONDAY, time(13, 55), time(14, 55), building_id=2)
    periods = (morning, too_early, on_time)
    snapshot = _snapshot(
        _two_building_assignments(),
        slots=_slots(*periods),
        lunch_rule=rule,
        **_building_maps(),
    )
    return snapshot, periods


def test_f3_r03_construction_keeps_lunch_free_of_travel_time() -> None:
    snapshot, periods = _r03_setup()

    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert _lesson_starts(candidate) == [(1, time(11, 25)), (2, time(13, 55))]


def test_f3_r03_exact_model_keeps_lunch_free_of_travel_time() -> None:
    snapshot, periods = _r03_setup()

    outcome = _exact(snapshot, periods)

    assert outcome.status == "COMPLETE"
    candidate = outcome.candidate
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert _lesson_starts(candidate) == [(1, time(11, 25)), (2, time(13, 55))]


# ---------------------------------------------------------------------------
# F3-R04: returning to the first building or visiting three buildings
# ---------------------------------------------------------------------------


def _r04_setup(buildings: tuple[int, int, int]):
    first_building, second_building, third_building = buildings
    periods = (
        _period(MONDAY, time(9), time(10), building_id=first_building),
        _period(MONDAY, time(11), time(12), building_id=second_building),
        _period(MONDAY, time(14), time(15), building_id=third_building),
    )
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1),
        _assignment(2, class_ids=(11,), room_ids=frozenset({302}), subject_id=102, module_id=2),
        _assignment(3, class_ids=(12,), room_ids=frozenset({303}), subject_id=103, module_id=3),
    )
    snapshot = _snapshot(
        assignments,
        slots=_slots(*periods),
        class_building_ids={10: first_building, 11: second_building, 12: third_building},
        room_building={301: first_building, 302: second_building, 303: third_building},
        building_grid={building: building for building in set(buildings)},
    )
    return snapshot, periods


def test_f3_r04_construction_never_returns_to_the_first_building() -> None:
    snapshot, periods = _r04_setup((1, 2, 1))

    candidate = construct_schedule(snapshot, periods, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert all(
        violation.code.value != "TRAVEL_VIOLATION"
        for violation in validate_candidate(snapshot, candidate).violations
    )
    _assert_single_switch(candidate, snapshot)
    assert [row.assignment_id for row in candidate.lessons] == [1, 2]
    assert [(row.assignment_id, row.module_id) for row in candidate.unplaced] == [(3, 3)]


def test_f3_r04_construction_never_visits_three_buildings() -> None:
    snapshot, periods = _r04_setup((1, 2, 3))

    candidate = construct_schedule(snapshot, periods, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    _assert_single_switch(candidate, snapshot)
    assert [row.assignment_id for row in candidate.lessons] == [1, 2]


def test_f3_r04_exact_model_forbids_two_switches_or_three_buildings() -> None:
    for buildings in ((1, 2, 1), (1, 2, 3)):
        snapshot, periods = _r04_setup(buildings)

        outcome = _exact(snapshot, periods)

        assert outcome.status == "INFEASIBLE"
        assert outcome.candidate is None


def test_f3_r04_recovery_never_returns_to_the_first_building() -> None:
    snapshot, periods = _r04_setup((1, 2, 1))
    baseline = (
        _lesson(1, 1, periods[0], room_id=301, module_id=1),
        _lesson(2, 2, periods[1], room_id=302, module_id=2),
    )
    target = PlanningSnapshot(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        origin=snapshot.origin,
        preferred_end_date=snapshot.preferred_end_date,
        hard_end_date=snapshot.hard_end_date,
        timezone_name=snapshot.timezone_name,
        grid_slots=snapshot.grid_slots,
        assignments=snapshot.assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        baseline_lessons=baseline,
        class_building_ids=snapshot.class_building_ids,
        room_building=snapshot.room_building,
        building_grid=snapshot.building_grid,
    )

    candidate = construct_recovery(target, periods, deadline=monotonic() + 10, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(target, candidate).valid
    _assert_single_switch(candidate, target)
    assert [row.assignment_id for row in candidate.lessons] == [1, 2]
    assert [(row.assignment_id, row.module_id) for row in candidate.unplaced] == [(3, 3)]


def _compaction_snapshot():
    hours = (9, 10, 11, 15)
    period = {hour: normalize_period(MONDAY, time(hour), time(hour + 1), TZ) for hour in hours}
    assignments = (
        _assignment(1, class_ids=(1,), teacher_id=201, room_ids=frozenset({101}), module_id=1),
        _assignment(
            2,
            class_ids=(1,),
            teacher_id=202,
            room_ids=frozenset({102}),
            subject_id=102,
            module_id=2,
        ),
        _assignment(
            3,
            class_ids=(2,),
            teacher_id=201,
            room_ids=frozenset({202}),
            subject_id=103,
            module_id=3,
        ),
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MONDAY,
        preferred_end_date=MONDAY,
        hard_end_date=MONDAY,
        timezone_name=TZ,
        grid_slots=tuple(GridSlot(0, time(hour), time(hour + 1)) for hour in hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(Unavailability(UnavailableResource.ROOM, 102, period[11]),),
        class_building_ids={1: 1, 2: 2},
        room_building={101: 1, 102: 1, 202: 2},
        building_grid={1: 1, 2: 2},
    )
    candidate = CandidateSchedule(
        (
            _lesson(1, 2, period[9], room_id=102, module_id=2),
            _lesson(2, 3, period[11], room_id=202, module_id=3),
            _lesson(3, 1, period[15], room_id=101, module_id=1),
        )
    )
    return snapshot, candidate


def test_f3_r04_compaction_never_creates_a_second_building_switch() -> None:
    snapshot, candidate = _compaction_snapshot()
    assert validate_candidate(snapshot, candidate).valid

    result = compact_class_days(snapshot, candidate, PriorityWeights(dict(DEFAULT_LEVELS)))

    assert validate_candidate(snapshot, result).valid
    _assert_single_switch(result, snapshot)
    by_id = {row.lesson_id: row for row in result.lessons}
    assert by_id[3].period.start_local == time(15)
    assert by_id[1].period.start_local == time(10)


# ---------------------------------------------------------------------------
# F3-R05: a class attends another building on some weekdays after a cutoff
# ---------------------------------------------------------------------------


def _r05_setup(**changes):
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301, 302}), minutes=120)
    pre_polo = _period(WEDNESDAY, time(9), time(10), building_id=1)
    pre_sede = _period(WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    post_polo = _period(CUTOFF_WEDNESDAY, time(9), time(10), building_id=1)
    post_sede = _period(CUTOFF_WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    periods = (pre_polo, pre_sede, post_polo, post_sede)
    snapshot = _snapshot(
        (assignment,),
        slots=_slots(*periods),
        class_building_ids={10: 1},
        class_building_days=(ClassBuildingDayRule(10, 2, 2, valid_from=CUTOFF_WEDNESDAY),),
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
        **changes,
    )
    return snapshot, periods, (pre_polo, post_sede)


def test_f3_r05_construction_uses_each_dates_building_rooms_and_hours() -> None:
    snapshot, periods, (pre_polo, post_sede) = _r05_setup()

    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    placed = sorted(
        (row.period.school_date, row.period.start_local, row.period.building_id, row.room_id)
        for row in candidate.lessons
    )
    assert placed == [
        (WEDNESDAY, time(9), 1, 301),
        (CUTOFF_WEDNESDAY, time(8, 30), 2, 302),
    ]
    rearranged = assign_rooms_by_period(snapshot, candidate)
    assert validate_candidate(snapshot, rearranged).valid
    assert sorted(row.room_id for row in rearranged.lessons) == [301, 302]


def test_f3_r05_exact_model_uses_each_dates_building_rooms_and_hours() -> None:
    snapshot, periods, _ = _r05_setup()

    outcome = _exact(snapshot, periods)

    assert outcome.status == "COMPLETE"
    candidate = outcome.candidate
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    placed = sorted(
        (row.period.school_date, row.period.start_local, row.period.building_id, row.room_id)
        for row in candidate.lessons
    )
    assert placed == [
        (WEDNESDAY, time(9), 1, 301),
        (CUTOFF_WEDNESDAY, time(8, 30), 2, 302),
    ]


def test_f3_r05_home_room_measures_ignore_a_room_unusable_on_the_date() -> None:
    snapshot, _periods, (pre_polo, _sede) = _r05_setup(
        home_rooms=(HomeRoom(class_id=10, room_id=302),)
    )
    candidate = CandidateSchedule((_lesson(1, 1, pre_polo, room_id=301),))

    assert home_room_misses(snapshot, candidate) == 0


def test_f3_r05_option_room_value_uses_the_dates_rooms() -> None:
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301, 302}))
    homes = {10: 301}

    assert (
        _room_value(
            10,
            -60,
            assignment,
            302,
            homes,
            eligible_room_ids=frozenset({302}),
        )
        == 10
    )
    assert _room_value(10, -60, assignment, 302, homes) == -50


# ---------------------------------------------------------------------------
# F3-R06: a joint lesson needs all classes in the same building
# ---------------------------------------------------------------------------


def _r06_setup():
    assignment = _assignment(1, class_ids=(10, 11), room_ids=frozenset({301, 302}), minutes=60)
    pre_polo = _period(WEDNESDAY, time(9), time(10), building_id=1)
    pre_sede = _period(WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    post_polo = _period(CUTOFF_WEDNESDAY, time(9), time(10), building_id=1)
    post_sede = _period(CUTOFF_WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    periods = (pre_polo, pre_sede, post_polo, post_sede)
    snapshot = _snapshot(
        (assignment,),
        slots=_slots(*periods),
        class_building_ids={10: 1, 11: 1},
        class_building_days=(ClassBuildingDayRule(11, 2, 2, valid_from=CUTOFF_WEDNESDAY),),
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
    )
    return snapshot, periods, pre_polo


def test_f3_r06_construction_places_a_joint_lesson_only_on_a_shared_building_day() -> None:
    snapshot, periods, pre_polo = _r06_setup()

    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert [(row.period, row.room_id) for row in candidate.lessons] == [(pre_polo, 301)]


def test_f3_r06_exact_model_places_a_joint_lesson_only_on_a_shared_building_day() -> None:
    snapshot, periods, pre_polo = _r06_setup()

    outcome = _exact(snapshot, periods)

    assert outcome.status == "COMPLETE"
    candidate = outcome.candidate
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert [(row.period, row.room_id) for row in candidate.lessons] == [(pre_polo, 301)]


# ---------------------------------------------------------------------------
# F3-R27: an exterior venue uses the home grid and its own rooms and travel
# ---------------------------------------------------------------------------


def _r27_setup():
    home_rooms = _assignment(
        1, class_ids=(10,), room_ids=frozenset({301, 303}), module_id=1, minutes=120
    )
    home_teacher = _assignment(
        2,
        class_ids=(11,),
        room_ids=frozenset({304}),
        subject_id=102,
        module_id=2,
        minutes=60,
    )
    monday = _period(MONDAY, time(9), time(10), building_id=1)
    wednesday = _period(WEDNESDAY, time(9), time(10), building_id=1)
    wednesday_early = _period(WEDNESDAY, time(10, 15), time(11, 15), building_id=1)
    wednesday_on_time = _period(WEDNESDAY, time(10, 30), time(11, 30), building_id=1)
    periods = (monday, wednesday, wednesday_early, wednesday_on_time)
    snapshot = _snapshot(
        (home_rooms, home_teacher),
        slots=_slots(*periods),
        class_building_ids={10: 1, 11: 1},
        class_building_days=(ClassBuildingDayRule(10, 2, 3),),
        room_building={301: 1, 303: 3, 304: 1},
        building_grid={1: 1},
        class_blocked_dates={11: frozenset({MONDAY})},
        unavailable=(
            Unavailability(
                UnavailableResource.CLASS,
                11,
                normalize_period(WEDNESDAY, time(9), time(10), TZ),
            ),
        ),
    )
    return snapshot, periods, (monday, wednesday, wednesday_on_time)


def test_f3_r27_construction_uses_home_grid_exterior_room_and_travel() -> None:
    snapshot, periods, _ = _r27_setup()

    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert len(candidate.lessons) == 3
    wednesday_lessons = sorted(
        (row.assignment_id, row.period.start_local, row.room_id)
        for row in candidate.lessons
        if row.period.school_date == WEDNESDAY
    )
    assert wednesday_lessons == [(1, time(9), 303), (2, time(10, 30), 304)]
    monday_lessons = [row for row in candidate.lessons if row.period.school_date == MONDAY]
    assert [(row.assignment_id, row.room_id) for row in monday_lessons] == [(1, 301)]


def test_f3_r27_exact_model_uses_home_grid_exterior_room_and_travel() -> None:
    snapshot, periods, _ = _r27_setup()

    outcome = _exact(snapshot, periods)

    assert outcome.status == "COMPLETE"
    candidate = outcome.candidate
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    wednesday_lessons = sorted(
        (row.assignment_id, row.period.start_local, row.room_id)
        for row in candidate.lessons
        if row.period.school_date == WEDNESDAY
    )
    assert wednesday_lessons == [(1, time(9), 303), (2, time(10, 30), 304)]
    monday_lessons = [row for row in candidate.lessons if row.period.school_date == MONDAY]
    assert [(row.assignment_id, row.room_id) for row in monday_lessons] == [(1, 301)]


# ---------------------------------------------------------------------------
# F3-I08: legacy snapshot without buildings keeps its candidate digest
# ---------------------------------------------------------------------------


def _legacy_setup():
    monday = _period(MONDAY, time(9), time(10))
    tuesday = _period(MONDAY + timedelta(days=1), time(9), time(10))
    assignments = (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), module_id=1),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=202,
            room_ids=frozenset({302}),
            subject_id=102,
            module_id=2,
        ),
    )
    snapshot = _snapshot(
        assignments,
        slots=(GridSlot(0, time(9), time(10)), GridSlot(1, time(9), time(10))),
    )
    return snapshot, (monday, tuesday)


def test_f3_i08_legacy_snapshot_keeps_candidate_digest_and_zero_extra_constraints() -> None:
    snapshot, periods = _legacy_setup()

    constructed = construct_schedule(snapshot, periods)
    assert constructed is not None
    assert validate_candidate(snapshot, constructed).valid
    assert candidate_digest(constructed) == (
        "9860f4695a41593f83e13abc9ed8f8f9e3e44a209f8beafb4203f3fb38554675"
    )

    outcome = _exact(snapshot, periods)
    assert outcome.status == "COMPLETE"
    exact = outcome.candidate
    assert exact is not None
    assert validate_candidate(snapshot, exact).valid
    assert candidate_digest(exact) == (
        "8edb141ba31d59a88b4feb7531988ca1d386c32e30f71db86f0847c49f865791"
    )


# ---------------------------------------------------------------------------
# S8 review fixes: exact travel-lunch, own lunch, cache salt, lunch-then-travel
# ---------------------------------------------------------------------------


def test_exact_model_forbids_three_lessons_whose_travel_leaves_no_lunch() -> None:
    rule = LunchRule(time(12), time(14, 30), 60)
    first = _period(MONDAY, time(11), time(12), building_id=1)
    second = _period(MONDAY, time(13), time(13, 30), building_id=2)
    third = _period(MONDAY, time(14), time(14, 30), building_id=2)
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1, minutes=60),
        _assignment(
            2, class_ids=(11,), room_ids=frozenset({302}), subject_id=102, module_id=2, minutes=30
        ),
        _assignment(
            3, class_ids=(12,), room_ids=frozenset({303}), subject_id=103, module_id=3, minutes=30
        ),
    )
    periods = (first, second, third)
    snapshot = _snapshot(
        assignments,
        slots=_slots(*periods),
        lunch_rule=rule,
        class_building_ids={10: 1, 11: 2, 12: 2},
        room_building={301: 1, 302: 2, 303: 2},
        building_grid={1: 1, 2: 2},
    )

    outcome = _exact(snapshot, periods)

    assert outcome.status == "INFEASIBLE"
    assert outcome.candidate is None


def _own_lunch_setup(
    *, valid: bool, strategy: SchedulingStrategy = SchedulingStrategy.COMPLETE_GENERATION
):
    rule = LunchRule(time(12), time(14, 30), 60)
    morning = _period(MONDAY, time(11, 15), time(12, 15), building_id=1)
    afternoon = (
        _period(MONDAY, time(14), time(15), building_id=2)
        if valid
        else _period(MONDAY, time(13, 30), time(14, 30), building_id=2)
    )
    periods = (morning, afternoon)
    own_block = Unavailability(
        UnavailableResource.TEACHER,
        201,
        normalize_period(MONDAY, time(12, 30), time(13, 30), TZ),
    )
    snapshot = _snapshot(
        _two_building_assignments(),
        slots=_slots(*periods),
        strategy=strategy,
        lunch_rule=rule,
        teacher_lunch_days=frozenset({(201, MONDAY)}),
        teacher_lunch_blocks=(own_block,),
        **_building_maps(),
    )
    return snapshot, periods


def test_own_lunch_with_travel_is_rejected_by_every_path_and_lunch_then_travel_accepted() -> None:
    invalid_snapshot, invalid_periods = _own_lunch_setup(valid=False)

    outcome = _exact(invalid_snapshot, invalid_periods)
    assert outcome.status == "INFEASIBLE"
    assert outcome.candidate is None
    assert construct_schedule(invalid_snapshot, invalid_periods) is None
    partial = construct_schedule(invalid_snapshot, invalid_periods, allow_partial=True)
    assert partial is not None
    assert validate_candidate(invalid_snapshot, partial).valid
    assert _lesson_starts(partial) == [(1, time(11, 15))]
    recovery, recovery_periods = _own_lunch_setup(
        valid=False, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY
    )
    assert construct_recovery(recovery, recovery_periods, deadline=monotonic() + 10) is None

    valid_snapshot, valid_periods = _own_lunch_setup(valid=True)
    constructed = construct_schedule(valid_snapshot, valid_periods)
    assert constructed is not None
    assert validate_candidate(valid_snapshot, constructed).valid
    assert _lesson_starts(constructed) == [(1, time(11, 15)), (2, time(14))]
    exact = _exact(valid_snapshot, valid_periods)
    assert exact.status == "COMPLETE"
    assert exact.candidate is not None
    assert validate_candidate(valid_snapshot, exact.candidate).valid
    recovery_valid, recovery_valid_periods = _own_lunch_setup(
        valid=True, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY
    )
    recovered = construct_recovery(
        recovery_valid, recovery_valid_periods, deadline=monotonic() + 10
    )
    assert recovered is not None
    assert validate_candidate(recovery_valid, recovered).valid
    assert _lesson_starts(recovered) == [(1, time(11, 15)), (2, time(14))]


def _own_lunch_compaction_snapshot():
    hours = (9, 10, 11, 12, 13, 14, 15)
    period = {hour: normalize_period(MONDAY, time(hour), time(hour + 1), TZ) for hour in hours}
    assignments = (
        _assignment(1, class_ids=(1,), teacher_id=201, room_ids=frozenset({102}), module_id=1),
        _assignment(2, class_ids=(1,), teacher_id=202, room_ids=frozenset({101}), module_id=2),
        _assignment(3, class_ids=(2,), teacher_id=202, room_ids=frozenset({202}), module_id=3),
    )
    protected = _lesson(1, 1, period[15], room_id=102, module_id=1)
    candidate = CandidateSchedule(
        (
            protected,
            _lesson(2, 2, period[9], room_id=101, module_id=2),
            _lesson(3, 3, period[13], room_id=202, module_id=3),
        )
    )
    own_block = Unavailability(
        UnavailableResource.TEACHER,
        202,
        normalize_period(MONDAY, time(12), time(13), TZ),
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MONDAY,
        preferred_end_date=MONDAY,
        hard_end_date=MONDAY,
        timezone_name=TZ,
        grid_slots=tuple(GridSlot(0, time(hour), time(hour + 1)) for hour in hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        protected_lessons=(protected,),
        lunch_rule=LunchRule(time(12), time(14, 30), 60),
        teacher_lunch_days=frozenset({(202, MONDAY)}),
        teacher_lunch_blocks=(own_block,),
        class_building_ids={1: 1, 2: 2},
        room_building={101: 1, 102: 1, 202: 2},
        building_grid={1: 1, 2: 2},
    )
    return snapshot, candidate


def test_compaction_rejects_own_lunch_travel_move_and_accepts_valid_one() -> None:
    snapshot, candidate = _own_lunch_compaction_snapshot()
    assert validate_candidate(snapshot, candidate).valid

    result = compact_class_days(snapshot, candidate, PriorityWeights(dict(DEFAULT_LEVELS)))

    assert validate_candidate(snapshot, result).valid
    by_id = {row.lesson_id: row for row in result.lessons}
    assert by_id[2].period.start_local == time(10)
    assert by_id[1].period.start_local == time(15)


def _lunch_then_travel_setup(
    *, strategy: SchedulingStrategy = SchedulingStrategy.COMPLETE_GENERATION
):
    rule = LunchRule(time(12), time(13), 60)
    morning = _period(MONDAY, time(11), time(12), building_id=1)
    afternoon = _period(MONDAY, time(13, 30), time(14, 30), building_id=2)
    periods = (morning, afternoon)
    snapshot = _snapshot(
        _two_building_assignments(),
        slots=_slots(*periods),
        strategy=strategy,
        lunch_rule=rule,
        **_building_maps(),
    )
    return snapshot, periods


def test_lunch_then_travel_is_accepted_by_construction_recovery_and_exact() -> None:
    snapshot, periods = _lunch_then_travel_setup()

    constructed = construct_schedule(snapshot, periods)
    assert constructed is not None
    assert validate_candidate(snapshot, constructed).valid
    assert _lesson_starts(constructed) == [(1, time(11)), (2, time(13, 30))]
    outcome = _exact(snapshot, periods)
    assert outcome.status == "COMPLETE"
    assert outcome.candidate is not None
    assert validate_candidate(snapshot, outcome.candidate).valid
    assert _lesson_starts(outcome.candidate) == [(1, time(11)), (2, time(13, 30))]
    recovery_snapshot, recovery_periods = _lunch_then_travel_setup(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY
    )
    recovered = construct_recovery(recovery_snapshot, recovery_periods, deadline=monotonic() + 10)
    assert recovered is not None
    assert validate_candidate(recovery_snapshot, recovered).valid
    assert _lesson_starts(recovered) == [(1, time(11)), (2, time(13, 30))]


def _lunch_then_travel_compaction_snapshot():
    grid = tuple(GridSlot(0, time(hour), time(hour + 1)) for hour in (9, 10, 11, 12)) + (
        GridSlot(0, time(13, 30), time(14, 30)),
    )
    start = normalize_period(MONDAY, time(9), time(10), TZ)
    noon = normalize_period(MONDAY, time(13, 30), time(14, 30), TZ)
    assignments = (
        _assignment(1, class_ids=(1,), teacher_id=201, room_ids=frozenset({102}), module_id=1),
        _assignment(2, class_ids=(1,), teacher_id=202, room_ids=frozenset({101}), module_id=2),
        _assignment(3, class_ids=(2,), teacher_id=202, room_ids=frozenset({202}), module_id=3),
    )
    protected = _lesson(1, 1, noon, room_id=102, module_id=1)
    candidate = CandidateSchedule(
        (
            protected,
            _lesson(2, 2, start, room_id=101, module_id=2),
            _lesson(3, 3, noon, room_id=202, module_id=3),
        )
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MONDAY,
        preferred_end_date=MONDAY,
        hard_end_date=MONDAY,
        timezone_name=TZ,
        grid_slots=grid,
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        protected_lessons=(protected,),
        lunch_rule=LunchRule(time(12), time(13), 60),
        class_building_ids={1: 1, 2: 2},
        room_building={101: 1, 102: 1, 202: 2},
        building_grid={1: 1, 2: 2},
    )
    return snapshot, candidate


def test_compaction_accepts_lunch_then_travel_move() -> None:
    snapshot, candidate = _lunch_then_travel_compaction_snapshot()
    assert validate_candidate(snapshot, candidate).valid

    result = compact_class_days(snapshot, candidate, PriorityWeights(dict(DEFAULT_LEVELS)))

    assert validate_candidate(snapshot, result).valid
    by_id = {row.lesson_id: row for row in result.lessons}
    assert by_id[2].period.start_local == time(11)


def test_lunch_cache_salt_includes_class_building_days() -> None:
    when = _period(WEDNESDAY, time(9), time(10), building_id=1)
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301}))
    without = _snapshot(
        (assignment,),
        slots=_slots(when),
        class_building_ids={10: 1},
        room_building={301: 1},
        building_grid={1: 1},
    )
    with_rule = _snapshot(
        (assignment,),
        slots=_slots(when),
        class_building_ids={10: 1},
        class_building_days=(ClassBuildingDayRule(10, 2, 2, valid_from=CUTOFF_WEDNESDAY),),
        room_building={301: 1},
        building_grid={1: 1},
    )

    assert _lunch_cache_salt(without, "salt") != _lunch_cache_salt(with_rule, "salt")


def test_unplaced_cause_recognizes_travel_lunch_block() -> None:
    rule = LunchRule(time(12), time(14, 30), 60)
    morning = _period(MONDAY, time(11, 25), time(12, 25), building_id=1)
    afternoon = _period(MONDAY, time(13, 30), time(14, 30), building_id=2)
    periods = (morning, afternoon)
    snapshot = _snapshot(
        _two_building_assignments(),
        slots=_slots(*periods),
        lunch_rule=rule,
        **_building_maps(),
    )

    candidate = construct_schedule(snapshot, periods, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert _lesson_starts(candidate) == [(1, time(11, 25))]
    assert [(row.assignment_id, row.module_id) for row in candidate.unplaced] == [(2, 2)]
    causes = unplaced_cause_map(snapshot, candidate, periods)
    assert causes[(2, 2)] is DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS


def test_single_building_unplaced_module_is_not_a_travel_cause() -> None:
    when = _period(MONDAY, time(9), time(10))
    assignments = (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), module_id=1),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=201,
            room_ids=frozenset({302}),
            subject_id=102,
            module_id=2,
        ),
    )
    snapshot = _snapshot(assignments, slots=(GridSlot(0, time(9), time(10)),))

    candidate = construct_schedule(snapshot, (when,), allow_partial=True)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    causes = unplaced_cause_map(snapshot, candidate, (when,))
    assert DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS not in causes.values()


# F3-S19: the two grids have different hours and each teacher marked only some of them.
HOURS_POLO = (time(9), time(10))
HOURS_SEDE = (time(8, 30), time(9, 30))
MARKED_DAYS = {201: {1: range(5)}, 202: {2: range(5)}, 203: {1: (0, 1), 2: (3, 4)}}


def _marked_only_school():
    """201 marked only building 1, 202 only building 2, 203 both; blank cells are hard."""
    days = [ORIGIN + timedelta(days=week * 7 + day) for week in range(2) for day in range(5)]
    periods = tuple(
        _period(day, start, time(start.hour + 1, start.minute), building_id=building)
        for building, starts in ((1, HOURS_POLO), (2, HOURS_SEDE))
        for day in days
        for start in starts
    )
    blanks = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for teacher, marked in MARKED_DAYS.items()
        for period in periods
        if period.school_date.weekday() not in marked.get(period.building_id, ())
    )
    rows = (
        (1, 10, 201, 301, 360),
        (2, 11, 202, 302, 360),
        (3, 10, 203, 301, 120),
        (4, 11, 203, 302, 120),
    )
    assignments = tuple(
        _assignment(
            identity,
            class_ids=(class_id,),
            teacher_id=teacher,
            room_ids=frozenset({room}),
            subject_id=100 + identity,
            module_id=identity,
            minutes=minutes,
        )
        for identity, class_id, teacher, room, minutes in rows
    )
    snapshot = _snapshot(
        assignments,
        slots=_slots(*periods),
        unavailable=blanks,
        **_building_maps(),
    )
    return snapshot, periods


def _assert_every_teacher_gets_the_hours(snapshot, candidate) -> None:
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    minutes: dict[int, int] = {}
    for lesson in candidate.lessons:
        teacher = snapshot.assignment_for(lesson.assignment_id).teacher_id
        minutes[teacher] = minutes.get(teacher, 0) + lesson.credit_minutes
    assert minutes == {201: 360, 202: 360, 203: 240}


@pytest.mark.parametrize("allow_partial", [False, True])
def test_marks_of_one_building_do_not_block_construction_in_the_other(allow_partial) -> None:
    snapshot, periods = _marked_only_school()

    candidate = construct_schedule(snapshot, periods, allow_partial=allow_partial)

    _assert_every_teacher_gets_the_hours(snapshot, candidate)


def test_marks_of_one_building_do_not_block_the_exact_model() -> None:
    snapshot, periods = _marked_only_school()

    _assert_every_teacher_gets_the_hours(snapshot, _exact(snapshot, periods).candidate)


def test_marks_of_one_building_do_not_block_the_annual_model() -> None:
    snapshot, periods = _marked_only_school()

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=10, num_workers=1)

    assert plan.distribution is not None
