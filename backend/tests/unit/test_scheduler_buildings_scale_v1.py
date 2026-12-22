"""F3-R34: the two-building pilot shape and its scale proof.

ZERO real pilot data lives here (I06): classes, teachers, rooms and subjects
are generic identifiers derived from indexes, deterministic on every run.
"""

from __future__ import annotations

import multiprocessing
import resource
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import time
from time import monotonic

import pytest

from app.config import settings
from app.scheduler.composition import generate_schedule
from app.scheduler.domain.candidate import TeacherPresenceRule
from app.scheduler.domain.candidate_validation import ValidationViolationCode
from app.scheduler.domain.diagnostics import DiagnosisCode, unplaced_cause_map
from app.scheduler.domain.results import OUTCOME_COMPLETE, OUTCOME_PARTIAL
from app.scheduler.domain.teacher_presence import (
    PresenceLesson,
    _gap_minutes,
    teacher_day_complies,
)
from app.scheduler.domain.travel import day_travel_violation
from app.scheduler.lab.pilot_shape import (
    BUILDING_ONE_STARTS,
    BUILDING_TWO_STARTS,
    BuildingsPilotShape,
    build_buildings_pilot_shape,
)

MEMORY_LIMIT_BYTES = 1024**3
FAST_TIME_LIMIT_SECONDS = 60.0
# With class hour rules, the share of each class's weekly capacity that must be placed.
MINIMUM_PLACED_SHARE = 0.90
FORBIDDEN_CODES = {
    ValidationViolationCode.TRAVEL_VIOLATION,
    ValidationViolationCode.RESOURCE_CONFLICT,
    ValidationViolationCode.INELIGIBLE_ROOM,
    ValidationViolationCode.NOT_IN_GRID,
    ValidationViolationCode.RESOURCE_UNAVAILABLE,
    ValidationViolationCode.LUNCH_BREAK_VIOLATION,
}


def _measure(shape: BuildingsPilotShape) -> dict[str, object]:
    snapshot = shape.snapshot
    minutes: dict[int, int] = defaultdict(int)
    teacher_buildings: dict[int, set[int]] = defaultdict(set)
    for assignment in snapshot.assignments:
        total = sum(module.required_minutes for module in assignment.modules)
        for class_id in assignment.class_ids:
            minutes[class_id] += total
            teacher_buildings[assignment.teacher_id].add(snapshot.class_building_ids[class_id])
    shared = tuple(
        sorted(
            teacher_id for teacher_id, buildings in teacher_buildings.items() if buildings == {1, 2}
        )
    )
    starts = {
        building_id: min(
            slot.start_local for slot in snapshot.grid_slots if slot.building_id == building_id
        )
        for building_id in (1, 2)
    }
    classes_by_building: dict[int, int] = defaultdict(int)
    for building_id in snapshot.class_building_ids.values():
        classes_by_building[building_id] += 1
    return {
        "class_count": len(minutes),
        "min_hours": min(minutes.values()) / 60,
        "max_hours": max(minutes.values()) / 60,
        "shared_teacher_ids": shared,
        "starts": starts,
        "classes_by_building": dict(classes_by_building),
    }


def _assert_pilot_shape(
    shape: BuildingsPilotShape,
    *,
    expected_classes: int,
    expected_shared_teachers: int,
) -> None:
    metrics = _measure(shape)
    print(
        "F3-R34 pilot shape: classes="
        f"{metrics['class_count']} hours/class={metrics['min_hours']:.0f}-"
        f"{metrics['max_hours']:.0f} shared_teachers={len(metrics['shared_teacher_ids'])} "
        f"starts={metrics['starts']} travel_minutes={shape.snapshot.travel_minutes}"
    )
    assert metrics["class_count"] == expected_classes
    assert metrics["classes_by_building"] == {
        1: expected_classes - 2,
        2: 2,
    }
    assert 1040 <= metrics["min_hours"] <= metrics["max_hours"] <= 1060
    assert metrics["shared_teacher_ids"] == shape.shared_teacher_ids
    assert len(metrics["shared_teacher_ids"]) == expected_shared_teachers
    assert metrics["starts"] == {1: time(9, 0), 2: time(8, 30)}
    assert shape.snapshot.travel_minutes == 30
    assert shape.snapshot.class_building_days == ()
    assert shape.snapshot.building_grid == {1: 1, 2: 2}
    marked = _marked_buildings(shape)
    assert sum(len(buildings) == 1 for buildings in marked.values()) > len(marked) / 2


def _marked_buildings(shape: BuildingsPilotShape) -> dict[int, set[int]]:
    """Buildings where each teacher has at least one cell that is not blank."""
    blank = {(row.resource_id, row.period) for row in shape.snapshot.unavailable}
    teachers = {row.teacher_id for row in shape.snapshot.assignments}
    return {
        teacher_id: {
            period.building_id for period in shape.periods if (teacher_id, period) not in blank
        }
        for teacher_id in teachers
    }


def _f3_checks(snapshot, candidate) -> dict[str, object]:
    by_teacher_day: dict[tuple[int, object], list] = defaultdict(list)
    room_building_violations = 0
    for lesson in candidate.lessons:
        assignment = snapshot.assignment_for(lesson.assignment_id)
        if assignment is None:
            continue
        for class_id in assignment.class_ids:
            building = snapshot.class_building_on(class_id, lesson.period.school_date)
            if snapshot.room_building.get(lesson.room_id) != building:
                room_building_violations += 1
        teacher_id = lesson.teacher_id or assignment.teacher_id
        by_teacher_day[(teacher_id, lesson.period.school_date)].append(lesson)
    overlaps = 0
    travel_violations = 0
    for lessons in by_teacher_day.values():
        intervals = sorted((row.period.start_utc, row.period.end_utc) for row in lessons)
        for (_, previous_end), (start, _) in zip(intervals, intervals[1:], strict=False):
            if start < previous_end:
                overlaps += 1
        if day_travel_violation(snapshot, lessons) is not None:
            travel_violations += 1
    return {
        "room_building_violations": room_building_violations,
        "overlaps": overlaps,
        "travel_violations": travel_violations,
    }


def _idle_teachers(shape: BuildingsPilotShape, candidate) -> set[int]:
    """Teachers with demand and no lesson at all: their marks left them nowhere to teach."""
    assignments = {row.assignment_id: row for row in shape.snapshot.assignments}
    taught = {assignments[row.assignment_id].teacher_id for row in candidate.lessons}
    return {row.teacher_id for row in assignments.values()} - taught


def _class_capacity_minutes(shape: BuildingsPilotShape) -> dict[int, int]:
    """Minutes each class may receive: 420 a school day and 2100 an ISO week.

    Only up to the preferred end: no class of the shape is authorised to go past it.
    """
    snapshot = shape.snapshot
    capacity = {}
    for class_id, building_id in snapshot.class_building_ids.items():
        week_days: dict[tuple[int, int], int] = defaultdict(int)
        for day in {p.school_date for p in shape.periods if p.building_id == building_id}:
            if day <= snapshot.preferred_end_date and not snapshot.blocked_on(class_id, day):
                week_days[day.isocalendar()[:2]] += 1
        capacity[class_id] = sum(min(2100, 420 * days) for days in week_days.values())
    return capacity


def _class_shares(shape: BuildingsPilotShape, candidate) -> dict[int, float]:
    placed: dict[int, int] = defaultdict(int)
    for lesson in candidate.lessons:
        for class_id in shape.snapshot.assignment_for(lesson.assignment_id).class_ids:
            placed[class_id] += lesson.credit_minutes
    return {
        class_id: placed[class_id] / capacity
        for class_id, capacity in _class_capacity_minutes(shape).items()
    }


def _short_day_minutes(shape: BuildingsPilotShape, candidate) -> int:
    causes = unplaced_cause_map(shape.snapshot, candidate, shape.periods)
    return sum(
        entry.minutes
        for entry in candidate.unplaced
        if causes[(entry.assignment_id, entry.module_id)] is DiagnosisCode.SHORT_DAY
    )


def _generate_in_child(class_count: int, class_hour_rules: bool = False) -> dict[str, object]:
    shape = build_buildings_pilot_shape(class_count, class_hour_rules=class_hour_rules)
    started = monotonic()
    result = generate_schedule(
        shape.snapshot,
        shape.periods,
        allow_partial=True,
        time_limit_seconds=float(settings.SCHEDULER_V1_JOB_TIMEOUT_SECONDS),
        num_workers=int(settings.SCHEDULER_V1_NUM_WORKERS),
    )
    elapsed = monotonic() - started
    candidate = result.candidate
    summary: dict[str, object] = {
        "outcome": result.outcome,
        "elapsed_seconds": elapsed,
        "message": result.message,
        "report_valid": result.report is not None and result.report.valid,
        "violation_codes": [],
        "placed_minutes": 0,
        "unplaced_minutes": 0,
        "evidence": {
            "objective_scope": None if result.evidence is None else result.evidence.objective_scope,
            "stop_reason": None if result.evidence is None else result.evidence.stop_reason,
        },
        "statistics": dict(result.statistics),
        "room_building_violations": 0,
        "overlaps": 0,
        "travel_violations": 0,
    }
    if candidate is not None:
        summary["placed_minutes"] = sum(row.credit_minutes for row in candidate.lessons)
        summary["unplaced_minutes"] = sum(row.minutes for row in candidate.unplaced)
        if result.report is not None:
            summary["violation_codes"] = sorted(
                {
                    violation.code.value
                    for violation in result.report.violations
                    if violation.code in FORBIDDEN_CODES
                }
            )
        summary.update(_f3_checks(shape.snapshot, candidate))
        summary["idle_teachers"] = len(_idle_teachers(shape, candidate))
        if class_hour_rules:
            summary["class_shares"] = _class_shares(shape, candidate)
            summary["short_day_minutes"] = _short_day_minutes(shape, candidate)
    return summary


def test_multi_building_overlapping_grid_slots_do_not_double_count_presence_gap() -> None:
    lessons = (
        PresenceLesson(8 * 60, 9 * 60, False),
        PresenceLesson(10 * 60 + 30, 11 * 60 + 30, False),
    )
    rule = TeacherPresenceRule(
        teacher_id=1,
        lunch_required=False,
        minimum_minutes=120,
        max_gap_minutes=90,
    )
    overlapping_grid = ((9 * 60, 10 * 60), (9 * 60 + 30, 10 * 60 + 30))

    assert teacher_day_complies(
        lessons,
        rule,
        lunch_rule=None,
        grid_slots=overlapping_grid,
    )


def test_staggered_two_building_grids_keep_the_real_presence_gap() -> None:
    grid_slots = tuple(
        (start.hour * 60 + start.minute, start.hour * 60 + start.minute + 60)
        for starts in (BUILDING_ONE_STARTS, BUILDING_TWO_STARTS)
        for start in starts
    )
    lessons = (
        PresenceLesson(8 * 60 + 30, 9 * 60 + 30, False),
        PresenceLesson(17 * 60 + 10, 18 * 60 + 10, False),
    )
    rule = TeacherPresenceRule(
        teacher_id=1,
        lunch_required=False,
        minimum_minutes=120,
        max_gap_minutes=90,
    )

    assert _gap_minutes(lessons, grid_slots) == 460
    assert not teacher_day_complies(
        lessons,
        rule,
        lunch_rule=None,
        grid_slots=grid_slots,
    )


def test_f3_r34_pilot_shape_has_two_buildings_shared_teachers_and_1050_hours() -> None:
    shape = build_buildings_pilot_shape(36)

    _assert_pilot_shape(shape, expected_classes=36, expected_shared_teachers=8)


def test_mini_buildings_pilot_shape_generates_a_valid_multi_building_schedule() -> None:
    shape = build_buildings_pilot_shape(4)

    _assert_pilot_shape(shape, expected_classes=4, expected_shared_teachers=3)

    result = generate_schedule(
        shape.snapshot,
        shape.periods,
        allow_partial=True,
        time_limit_seconds=FAST_TIME_LIMIT_SECONDS,
        num_workers=int(settings.SCHEDULER_V1_NUM_WORKERS),
    )

    assert result.outcome in (OUTCOME_PARTIAL, OUTCOME_COMPLETE), result.message
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    forbidden = {
        violation.code.value
        for violation in result.report.violations
        if violation.code in FORBIDDEN_CODES
    }
    assert forbidden == set()
    assert _idle_teachers(shape, result.candidate) == set()
    placed = sum(row.credit_minutes for row in result.candidate.lessons)
    print(
        f"mini: outcome={result.outcome} placed={placed / 60:.1f} h "
        f"unplaced={sum(row.minutes for row in result.candidate.unplaced) / 60:.1f} h"
    )
    checks = _f3_checks(shape.snapshot, result.candidate)
    assert checks == {
        "room_building_violations": 0,
        "overlaps": 0,
        "travel_violations": 0,
    }


@pytest.mark.slow_solver
def test_f3_r34_thirty_six_class_buildings_pilot_shape_proves_scale(record_property) -> None:
    _prove_scale(record_property, class_hour_rules=False)


@pytest.mark.slow_solver
def test_f4_r28_thirty_six_classes_with_class_hour_rules_prove_scale(record_property) -> None:
    _prove_scale(record_property, class_hour_rules=True)


def _prove_scale(record_property, *, class_hour_rules: bool) -> None:
    shape = build_buildings_pilot_shape(36, class_hour_rules=class_hour_rules)

    _assert_pilot_shape(shape, expected_classes=36, expected_shared_teachers=8)

    # A spawned child isolates the peak memory from the other tests in this process.
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        summary = pool.submit(_generate_in_child, 36, class_hour_rules).result()
    peak_bytes = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
    placed_hours = summary["placed_minutes"] / 60
    unplaced_hours = summary["unplaced_minutes"] / 60
    elapsed = summary["elapsed_seconds"]
    record_property("outcome", summary["outcome"])
    record_property("elapsed_seconds", round(elapsed, 1))
    record_property("peak_mib", round(peak_bytes / 1024**2))
    record_property("placed_hours", round(placed_hours, 1))
    record_property("unplaced_hours", round(unplaced_hours, 1))
    if class_hour_rules:
        shares = summary["class_shares"]
        record_property(
            "class_placed_share", {key: round(value, 3) for key, value in shares.items()}
        )
        record_property("minimum_class_placed_share", round(min(shares.values()), 3))
        record_property("short_day_unplaced_hours", round(summary["short_day_minutes"] / 60, 1))
        print(
            f"class hour rules: minimum class share={min(shares.values()):.3f} "
            f"SHORT_DAY unplaced={summary['short_day_minutes'] / 60:.1f} h"
        )
    print(
        f"F3-R34 scale proof: outcome={summary['outcome']} placed={placed_hours:.1f} h "
        f"unplaced={unplaced_hours:.1f} h elapsed={elapsed:.1f} s "
        f"peak_rss={peak_bytes / 1024**2:.0f} MiB "
        f"evidence={summary['evidence']} statistics={summary['statistics']} "
        f"(limits: {settings.SCHEDULER_V1_JOB_TIMEOUT_SECONDS} s, "
        f"{MEMORY_LIMIT_BYTES / 1024**2:.0f} MiB)"
    )

    assert summary["elapsed_seconds"] <= settings.SCHEDULER_V1_JOB_TIMEOUT_SECONDS
    assert summary["outcome"] in (OUTCOME_PARTIAL, OUTCOME_COMPLETE), summary["message"]
    assert summary["placed_minutes"] > 0
    assert summary["idle_teachers"] == 0
    assert summary["report_valid"] is True
    assert summary["violation_codes"] == []
    assert summary["room_building_violations"] == 0
    assert summary["overlaps"] == 0
    assert summary["travel_violations"] == 0
    assert peak_bytes <= MEMORY_LIMIT_BYTES
    if class_hour_rules:
        assert min(summary["class_shares"].values()) >= MINIMUM_PLACED_SHARE
