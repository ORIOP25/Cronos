"""F3-S19: a resource day follows its own building's hours, not every building's slots."""

from __future__ import annotations

from datetime import date, time

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.priority_metrics import measure_priority_metrics
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.teacher_presence import PresenceSlot, teacher_can_have_presence
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import solve_placement

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)
# Lessons of one hour; the breaks of building 1 fall inside lessons of building 2.
STARTS = {1: (time(9), time(10, 10), time(11, 20)), 2: (time(8, 30), time(9, 40), time(10, 50))}


def _day(marked: str) -> list[PresenceSlot]:
    """``marked`` has one character per hour of each building: x possible, . blank."""
    slots = []
    for starts, flags in zip(((540, 600, 660), (510, 570, 630)), marked.split(), strict=True):
        slots.extend(
            PresenceSlot(start, start + 60, flag == "x")
            for start, flag in zip(starts, flags, strict=True)
        )
    return sorted(slots, key=lambda slot: (slot.start_minute, slot.end_minute))


def _identical_day(marked: str) -> list[PresenceSlot]:
    return sorted(
        (
            PresenceSlot(540 + index * 60, 600 + index * 60, flag == "x")
            for flags in marked.split()
            for index, flag in enumerate(flags)
        ),
        key=lambda slot: slot.start_minute,
    )


@pytest.mark.parametrize(
    ("slots", "minimum", "max_gap", "expected"),
    [
        (_day("xxx ..."), 120, 0, True),
        (_day("x.x ..."), 120, 60, True),
        (_day("xxx ..."), 180, 60, True),
        (_identical_day("xx. ..."), 120, 0, True),
        (_identical_day("x.x ..."), 120, 60, True),
        (_identical_day("x.. x.."), 120, 0, False),
        (_day("x.x ..."), 120, 0, False),
        (_day("... ..."), 60, 60, False),
    ],
)
def test_presence_pre_check_ignores_the_other_building_hours(
    slots, minimum, max_gap, expected
) -> None:
    rule = TeacherPresenceRule(201, False, minimum, max_gap)

    assert teacher_can_have_presence(rule, {0: slots}, lunch_rule=None) is expected


def _period(start: time, building: int):
    return normalize_period(
        MONDAY, start, time(start.hour + 1, start.minute), TZ, building_id=building
    )


def _school(*, presence: bool = True) -> tuple[PlanningSnapshot, tuple]:
    periods = tuple(_period(start, building) for building in (1, 2) for start in STARTS[building])
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MONDAY,
        preferred_end_date=MONDAY,
        hard_end_date=MONDAY,
        timezone_name=TZ,
        grid_slots=tuple(
            GridSlot(0, row.start_local, row.end_local, row.building_id) for row in periods
        ),
        assignments=(
            Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 180),)),
        ),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        class_building_ids={10: 1},
        room_building={301: 1},
        building_grid={1: 1, 2: 2},
        teacher_presence=(TeacherPresenceRule(201, False, 180, 0),) if presence else (),
    )
    return snapshot, periods


def _three_in_a_row() -> CandidateSchedule:
    return CandidateSchedule(
        tuple(
            ScheduledLesson(
                lesson_id=index,
                assignment_id=1,
                period=_period(start, 1),
                room_id=301,
                credit_minutes=60,
                slices=(ModuleSlice(index, 1, (index - 1) * 60, 60),),
            )
            for index, start in enumerate(STARTS[1], start=1)
        )
    )


def test_consecutive_lessons_of_one_building_leave_no_gap() -> None:
    snapshot, _periods = _school()
    candidate = _three_in_a_row()

    assert validate_candidate(snapshot, candidate).valid
    metrics = measure_priority_metrics(snapshot, candidate)
    assert (metrics["teacher_gaps"], metrics["class_gaps"]) == (0, 0)


def test_construction_fills_one_building_day_without_gaps() -> None:
    snapshot, periods = _school()

    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert len(candidate.lessons) == 3


def test_exact_model_counts_no_gap_in_one_building_day() -> None:
    snapshot, periods = _school()

    outcome = solve_placement(
        snapshot, periods, time_limit_seconds=10, num_workers=1, random_seed=1
    )

    assert outcome.candidate is not None
    assert len(outcome.candidate.lessons) == 3
