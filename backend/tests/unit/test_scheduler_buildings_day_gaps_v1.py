"""F3-S19: gaps of a day are measured in the building of the lessons, the same everywhere."""

from __future__ import annotations

import random
from datetime import date, time, timedelta
from types import SimpleNamespace

import pytest
from ortools.sat.python import cp_model

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
    day_timeline,
)
from app.scheduler.domain.candidate_validation import ValidationViolationCode, validate_candidate
from app.scheduler.domain.priority_metrics import measure_priority_metrics
from app.scheduler.domain.priority_value import _gap_minutes, _gap_option_measure, _local_interval
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.quality import measure_initial_quality
from app.scheduler.infrastructure.construction_support import (
    _longest_presences,
    _presence_left_fits,
    _slots_by_day,
)
from app.scheduler.infrastructure.constructive import _ConstructionPass
from app.scheduler.infrastructure.placement_model import (
    _add_presence_segment,
    _resource_gap_terms,
    _sorted_slots,
    solve_placement,
)

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)
TEACHER = 201
CLASS_OF = {1: 10, 2: 20}
ROOM_OF = {1: 301, 2: 302}


def _clock(minute: int) -> time:
    return time(minute // 60, minute % 60)


def _period(start: int, building: int, day: date = MONDAY) -> Period:
    return normalize_period(day, _clock(start), _clock(start + 60), TZ, building_id=building)


def _school(
    grids: dict[int, list[int]],
    *,
    minutes: dict[int, int],
    order: list[tuple[int, int]] | None = None,
    max_gap: int | None = None,
    days: int = 1,
    unavailable: tuple[Unavailability, ...] = (),
) -> PlanningSnapshot:
    """One teacher; class 10 sits in building 1 and class 20 in building 2."""
    rows = order or [(building, start) for building, starts in grids.items() for start in starts]
    return PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MONDAY,
        preferred_end_date=MONDAY + timedelta(days=days - 1),
        hard_end_date=MONDAY + timedelta(days=days - 1),
        timezone_name=TZ,
        grid_slots=tuple(
            GridSlot(day, _clock(start), _clock(start + 60), building)
            for day in range(days)
            for building, start in rows
        ),
        assignments=tuple(
            Assignment(
                building,
                (CLASS_OF[building],),
                100 + building,
                TEACHER,
                frozenset({ROOM_OF[building]}),
                (ModuleRequirement(building, 1, total),),
            )
            for building, total in minutes.items()
        ),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=unavailable,
        class_building_ids={class_id: building for building, class_id in CLASS_OF.items()},
        room_building={room: building for building, room in ROOM_OF.items()},
        building_grid={1: 1, 2: 2},
        teacher_presence=(
            () if max_gap is None else (TeacherPresenceRule(TEACHER, False, 60, max_gap),)
        ),
    )


def _candidate(lessons: list[tuple[int, int]]) -> CandidateSchedule:
    done: dict[int, int] = {}
    rows = []
    for index, (building, start) in enumerate(lessons, start=1):
        offset = done.get(building, 0)
        done[building] = offset + 60
        rows.append(
            ScheduledLesson(
                lesson_id=index,
                assignment_id=building,
                period=_period(start, building),
                room_id=ROOM_OF[building],
                credit_minutes=60,
                slices=(ModuleSlice(index, building, offset, 60),),
            )
        )
    return CandidateSchedule(tuple(rows))


def _naive(grids: dict[int, list[int]], lessons: list[tuple[int, int]]) -> int:
    """Minutes, between the first and last lesson, of the hours no lesson overlaps."""
    used = {building for building, _start in lessons}
    holes = {
        minute
        for building in used
        for hour in grids[building]
        if all(abs(hour - start) >= 60 for _building, start in lessons)
        for minute in range(hour, hour + 60)
    }
    starts = [start for _building, start in lessons]
    return len({minute for minute in holes if min(starts) < minute < max(starts)})


def _presence_accepts(grids, lessons, minutes, max_gap: int, order) -> bool:
    snapshot = _school(grids, minutes=minutes, order=order, max_gap=max_gap)
    report = validate_candidate(snapshot, _candidate(lessons))
    return all(
        row.code != ValidationViolationCode.TEACHER_PRESENCE_VIOLATION for row in report.violations
    )


def _model_gap(snapshot: PlanningSnapshot, lessons: list[tuple[int, int]]) -> int:
    """The exact model's objective for the fixed day, which must have one value only."""
    slots = _sorted_slots(snapshot)[0]
    by_position = {
        index: [1]
        for index, slot in enumerate(slots)
        if (slot.building_id, slot.local_minutes[0]) in lessons
    }
    values = []
    for sense in ("Minimize", "Maximize"):
        model = cp_model.CpModel()
        state = SimpleNamespace(model=model, slots_by_day={0: slots}, snapshot=snapshot)
        terms = _resource_gap_terms(state, "teacher", TEACHER, MONDAY, by_position)
        getattr(model, sense)(sum(terms))
        solver = cp_model.CpSolver()
        assert solver.Solve(model) == cp_model.OPTIMAL
        values.append(int(solver.ObjectiveValue()) if terms else 0)
    assert values[0] == values[1]
    return values[0]


def _model_presence_accepts(snapshot, lessons, max_gap: int) -> bool:
    slots = _sorted_slots(snapshot)[0]
    model = cp_model.CpModel()
    editable = {
        index: [model.NewConstant(1)]
        for index, slot in enumerate(slots)
        if (slot.building_id, slot.local_minutes[0]) in lessons
    }
    _add_presence_segment(
        SimpleNamespace(model=model),
        TeacherPresenceRule(TEACHER, False, 60, max_gap),
        slots,
        range(len(slots)),
        editable,
        set(),
        tag="t",
        enforce=None,
    )
    return cp_model.CpSolver().Solve(model) == cp_model.OPTIMAL


def _random_grid(rng: random.Random) -> list[int]:
    starts = [480 + 10 * rng.randrange(10)]
    for _ in range(rng.randrange(3, 6)):
        starts.append(starts[-1] + 60 + 10 * rng.randrange(3))
    return starts


def _random_day(rng: random.Random, grids, travel: bool) -> list[tuple[int, int]]:
    """Non-overlapping lessons, in one building or (``travel``) in both."""
    pool = [(b, start) for b, starts in grids.items() for start in starts]
    if not travel:
        building = rng.choice((1, 2))
        pool = [row for row in pool if row[0] == building]
    rng.shuffle(pool)
    chosen: list[tuple[int, int]] = []
    for building, start in pool:
        if all(abs(start - other) >= 60 for _b, other in chosen):
            chosen.append((building, start))
    return sorted(chosen[: rng.randrange(1, len(chosen) + 1)], key=lambda row: row[1])


@pytest.mark.parametrize("seed", range(60))
def test_every_measure_equals_the_naive_count_of_the_lessons_buildings(seed: int) -> None:
    rng = random.Random(seed)
    grids = {1: _random_grid(rng), 2: _random_grid(rng)}
    lessons = _random_day(rng, grids, travel=seed % 3 == 0)
    minutes = {b: 60 * max(1, sum(1 for x, _s in lessons if x == b)) for b in (1, 2)}
    expected = _naive(grids, lessons)
    order = [(b, start) for b, starts in grids.items() for start in starts]
    for _ in range(3):
        snapshot = _school(grids, minutes=minutes, order=order)
        candidate = _candidate(lessons)
        booked = [_local_interval(row.period) for row in candidate.lessons]

        assert _gap_minutes(booked, snapshot.grid_slots) == expected
        assert (
            _gap_option_measure(booked[:-1], booked[-1], snapshot.grid_slots, credit=0)
            == _gap_minutes(booked[:-1], snapshot.grid_slots) - expected
        )
        assert measure_priority_metrics(snapshot, candidate)["teacher_gaps"] == expected
        assert measure_initial_quality(snapshot, candidate).teacher_gap_minutes == expected
        assert _model_gap(snapshot, lessons) == expected
        assert _presence_accepts(grids, lessons, minutes, expected, order)
        assert _model_presence_accepts(snapshot, lessons, expected)
        if expected:
            assert not _presence_accepts(grids, lessons, minutes, expected - 1, order)
            assert not _model_presence_accepts(snapshot, lessons, expected - 1)
        rng.shuffle(order)


@pytest.mark.parametrize("seed", range(20))
def test_one_building_day_is_the_plain_walk_of_its_slots(seed: int) -> None:
    rng = random.Random(seed)
    slots = [GridSlot(0, _clock(s), _clock(s + 60), 1) for s in _random_grid(rng)]
    booked = [slot.local_minutes for slot in rng.sample(slots, rng.randrange(2, len(slots)))]
    positions = [index for index, slot in enumerate(slots) if slot.local_minutes in booked]
    walked = 60 * (max(positions) - min(positions) + 1 - len(positions))
    shuffled = rng.sample(slots, len(slots))

    assert list(day_timeline(shuffled, booked)) == slots
    assert _gap_minutes(booked, shuffled) == walked


@pytest.mark.parametrize(
    ("grids", "lessons", "expected"),
    [
        # A day inside one building is not measured in a building whose hours contain it.
        ({2: [480, 540, 780], 1: [540, 600, 660, 720, 780]}, [(1, 540), (1, 780)], 180),
        ({1: [540, 600, 660], 2: [540, 660]}, [(2, 540), (2, 660)], 0),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_the_building_of_the_lessons_decides_the_day(grids, lessons, expected, reverse) -> None:
    order = [(b, start) for b, starts in grids.items() for start in starts]
    snapshot = _school(grids, minutes={1: 120, 2: 120}, order=order[::-1] if reverse else order)
    candidate = _candidate(lessons)

    assert measure_priority_metrics(snapshot, candidate)["teacher_gaps"] == expected
    assert measure_priority_metrics(snapshot, candidate)["class_gaps"] == expected
    booked = [_local_interval(row.period) for row in candidate.lessons]
    assert _gap_minutes(booked, snapshot.grid_slots) == expected


OFFSET = {1: [540, 610, 680], 2: [510, 580, 650]}


def _blocked(class_id: int, start: int, building: int, day: date) -> Unavailability:
    return Unavailability(UnavailableResource.CLASS, class_id, _period(start, building, day))


@pytest.mark.parametrize(("blocked_hour", "placed"), [(None, 4), (610, 0)])
def test_exact_model_with_both_buildings_never_offers_a_rejected_day(blocked_hour, placed) -> None:
    """Class 10 has only Monday; with its middle hour blocked, maximum gap 0 cannot be met."""
    tuesday = MONDAY + timedelta(days=1)
    blocked = [_blocked(10, start, 1, tuesday) for start in OFFSET[1]]
    if blocked_hour is not None:
        blocked.append(_blocked(10, blocked_hour, 1, MONDAY))
    snapshot = _school(
        OFFSET, minutes={1: 120, 2: 120}, max_gap=0, days=2, unavailable=tuple(blocked)
    )
    periods = tuple(
        _period(start, building, day)
        for day in (MONDAY, tuesday)
        for building in (1, 2)
        for start in OFFSET[building]
    )

    outcome = solve_placement(snapshot, periods, time_limit_seconds=10, num_workers=1)

    assert (0 if outcome.candidate is None else len(outcome.candidate.lessons)) == placed


def test_longest_presence_counts_the_time_two_buildings_share_once() -> None:
    snapshot = _school({1: [540, 600, 660], 2: [540, 600]}, minutes={1: 120, 2: 120}, max_gap=600)

    longest = _longest_presences(
        snapshot, {TEACHER: snapshot.teacher_presence[0]}, _slots_by_day(snapshot)
    )

    assert longest == {TEACHER: 180}


def test_a_travel_day_counts_no_break_the_other_building_teaches_through() -> None:
    """Two hours in a row in building 1, then one in building 2 after lunch."""
    grids = {1: [540, 610], 2: [580, 850]}
    lessons = [(1, 540), (1, 610), (2, 850)]
    snapshot = _school(grids, minutes={1: 120, 2: 60}, max_gap=0)
    booked = [_local_interval(row.period) for row in _candidate(lessons).lessons]

    assert _gap_minutes(booked[:2], snapshot.grid_slots) == 0
    assert _gap_minutes(booked, snapshot.grid_slots) == 0
    assert _model_gap(snapshot, lessons) == 0


@pytest.mark.parametrize(("max_gap", "accepted"), [(59, False), (60, True)])
def test_a_morning_presence_counts_the_hours_of_the_afternoons_building(max_gap, accepted) -> None:
    """The morning is all in building 1, yet the day also travels to building 2."""
    snapshot = _school({1: [540, 660], 2: [600, 850]}, minutes={1: 120, 2: 60})
    slots = _sorted_slots(snapshot)[0]
    model = cp_model.CpModel()
    editable = {
        index: [model.NewConstant(1)]
        for index, slot in enumerate(slots)
        if (slot.building_id, slot.local_minutes[0]) in [(1, 540), (1, 660), (2, 850)]
    }
    _add_presence_segment(
        SimpleNamespace(model=model),
        TeacherPresenceRule(TEACHER, True, 60, max_gap),
        slots,
        [index for index, slot in enumerate(slots) if slot.local_minutes[1] <= 780],
        editable,
        set(),
        tag="am",
        enforce=None,
    )

    assert (cp_model.CpSolver().Solve(model) == cp_model.OPTIMAL) is accepted


def test_a_presence_may_need_the_hours_of_both_buildings() -> None:
    snapshot = _school({1: [540, 600], 2: [690, 840]}, minutes={1: 120, 2: 120}, max_gap=600)
    rule = TeacherPresenceRule(TEACHER, False, 180, 600)

    longest = _longest_presences(snapshot, {TEACHER: rule}, _slots_by_day(snapshot))

    assert _presence_left_fits(180, rule, longest[TEACHER])


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_the_preceding_hour_is_the_one_of_the_same_building(order) -> None:
    """Both buildings teach at 9:00, after an hour that ends at 8:50 in 1 and at 8:00 in 2."""
    grids = {1: [470, 540], 2: [420, 540]}
    snapshot = _school({b: grids[b] for b in order}, minutes={1: 60, 2: 60})
    construction = SimpleNamespace(snapshot=snapshot, periods=())

    _ConstructionPass.initialize_calendar(construction)
    ends = [
        _ConstructionPass.preceding_end(construction, _period(540, building)) for building in (1, 2)
    ]

    assert ends == [530, 480]
