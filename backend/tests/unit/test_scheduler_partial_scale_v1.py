"""F2-R15: a pilot-shaped school generates a partial schedule within today's limits."""

from __future__ import annotations

import resource
from collections import defaultdict
from time import monotonic

import pytest

from app.config import settings
from app.scheduler.composition import generate_schedule
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.capacity import aggregate_capacity_check, residual_minutes
from app.scheduler.domain.results import OUTCOME_INFEASIBLE, OUTCOME_PARTIAL
from app.scheduler.infrastructure.placement_model import MAX_PLACEMENT_VARIABLES
from app.scheduler.lab.pilot_shape import PilotShape, build_pilot_shape

# Peak memory the pilot-shaped run may use: the production worker was OOM-killed at 8 GB
# (documentation/09_ops_observability/SERVER_MEMORY_AUDIT_2026-10-18.md, finding 1).
MEMORY_LIMIT_BYTES = 8 * 1024**3


def _generate(snapshot, periods, *, allow_partial: bool):
    return generate_schedule(
        snapshot,
        periods,
        allow_partial=allow_partial,
        time_limit_seconds=float(settings.SCHEDULER_V1_JOB_TIMEOUT_SECONDS),
        num_workers=int(settings.SCHEDULER_V1_NUM_WORKERS),
    )


def _class_minutes(shape: PilotShape) -> dict[int, int]:
    minutes: dict[int, int] = defaultdict(int)
    for assignment in shape.snapshot.assignments:
        for class_id in assignment.class_ids:
            minutes[class_id] += residual_minutes(shape.snapshot, assignment.assignment_id)
    return minutes


def _assert_partial_outcome(shape: PilotShape, result) -> None:
    snapshot = shape.snapshot
    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert validate_candidate(snapshot, result.candidate).valid is True
    placed: dict[int, int] = defaultdict(int)
    for lesson in result.candidate.lessons:
        for class_id in snapshot.assignment_for(lesson.assignment_id).class_ids:
            placed[class_id] += lesson.credit_minutes
    unplaced: dict[int, int] = defaultdict(int)
    for row in result.candidate.unplaced:
        for class_id in snapshot.assignment_for(row.assignment_id).class_ids:
            unplaced[class_id] += row.minutes
    required = _class_minutes(shape)
    assert set(unplaced) <= set(shape.overloaded_class_ids)
    assert set(unplaced) == set(shape.overloaded_class_ids)
    assert all(placed[class_id] + unplaced[class_id] == required[class_id] for class_id in required)
    assert result.completion.incomplete_class_ids == tuple(sorted(shape.overloaded_class_ids))


def test_the_pilot_shape_has_pairs_overloaded_classes_and_several_teachers_per_subject() -> None:
    shape = build_pilot_shape(36)
    snapshot = shape.snapshot
    minutes = _class_minutes(shape)
    window_days = len(
        {p.school_date for p in shape.periods if p.school_date <= snapshot.preferred_end_date}
    )
    window_minutes = window_days * (len(snapshot.grid_slots) // 5) * 60
    teachers = defaultdict(set)
    for assignment in snapshot.assignments:
        teachers[assignment.subject_id].add(assignment.teacher_id)

    assert len(minutes) == 36 and len(shape.joint_pairs) == 6
    assert {unit.class_ids for unit in snapshot.assignments if len(unit.class_ids) > 1} == set(
        shape.joint_pairs
    )
    assert len(shape.overloaded_class_ids) == 9
    assert all(minutes[c] > window_minutes for c in shape.overloaded_class_ids)
    assert all(minutes[c] <= window_minutes for c in minutes if c not in shape.overloaded_class_ids)
    assert all(len(rows) > 1 for rows in teachers.values())
    # The aggregate check alone proves the deficit of exactly the overloaded classes.
    deficits = aggregate_capacity_check(snapshot, shape.periods).class_deficits
    assert set(deficits) == set(shape.overloaded_class_ids)
    assert build_pilot_shape(36).snapshot == snapshot


def test_f2_r15_six_classes_return_partial_and_legacy_keeps_infeasible() -> None:
    shape = build_pilot_shape(6)

    partial = _generate(shape.snapshot, shape.periods, allow_partial=True)
    legacy = _generate(shape.snapshot, shape.periods, allow_partial=False)

    _assert_partial_outcome(shape, partial)
    assert legacy.outcome == OUTCOME_INFEASIBLE


@pytest.mark.slow_solver
def test_f2_r15_thirty_six_classes_return_partial_within_the_current_limits() -> None:
    shape = build_pilot_shape(36)

    started = monotonic()
    result = _generate(shape.snapshot, shape.periods, allow_partial=True)
    wall_seconds = monotonic() - started
    peak_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    evidence = result.evidence
    print(
        f"F2-R15 36 classes: {wall_seconds:.1f} s wall, {peak_bytes / 1024**2:.0f} MiB peak RSS, "
        f"{sum(row.minutes for row in result.candidate.unplaced)} unplaced minutes, "
        f"route {evidence.objective_scope}/{evidence.stop_reason}, "
        f"statistics {dict(result.statistics)} "
        f"(limits: {settings.SCHEDULER_V1_JOB_TIMEOUT_SECONDS} s, "
        f"{MEMORY_LIMIT_BYTES / 1024**2:.0f} MiB, {MAX_PLACEMENT_VARIABLES} placement variables)"
    )

    _assert_partial_outcome(shape, result)
    assert "MODEL_INVALID" not in f"{evidence} {dict(result.statistics)} {result.message}"
    assert wall_seconds < settings.SCHEDULER_V1_JOB_TIMEOUT_SECONDS
    assert peak_bytes < MEMORY_LIMIT_BYTES
