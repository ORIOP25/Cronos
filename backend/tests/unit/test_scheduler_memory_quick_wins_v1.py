"""Scheduler memory quick wins: name-free solves and lazy room continuity pairs."""

from dataclasses import replace
from datetime import time
from time import monotonic

import pytest
from ortools.sat.python import cp_model

from app.scheduler.domain.candidate import (
    CandidateSchedule,
    ScheduledLesson,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.projection import ModuleSlice
from app.scheduler.domain.quality import measure_initial_quality
from app.scheduler.infrastructure import placement_model
from app.scheduler.infrastructure.annual_model import STATUS_FEASIBLE, plan_annual_quotas
from app.scheduler.infrastructure.placement_model import (
    _build_scope_state,
    _optimize_rooms,
    _room_continuity_expression,
    _unrestricted_scope,
    solve_placement,
)
from tests.unit import test_scheduler_annual_planning_v1 as annual_planning
from tests.unit.test_scheduler_w04_w05_regressions_v1 import period, snapshot


def lesson(identity, assignment, when, room, credit=None, offset=0):
    minutes = when.duration_minutes if credit is None else credit
    return ScheduledLesson(
        identity,
        assignment,
        when,
        room,
        minutes,
        (ModuleSlice(identity, assignment, offset, minutes),),
    )


def assert_name_free(proto):
    assert proto.name == ""
    assert all(variable.name == "" for variable in proto.variables)
    assert all(constraint.name == "" for constraint in proto.constraints)


def record_solves(monkeypatch):
    protos = []
    original = cp_model.CpSolver.Solve

    def recording(self, model, *args, **kwargs):
        protos.append(model.Proto())
        return original(self, model, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, "Solve", recording)
    return protos


def two_room_target():
    periods = (period(0), period(1))
    target = snapshot(periods, minutes=120)
    target = replace(
        target,
        assignments=(replace(target.assignments[0], eligible_room_ids=frozenset({1, 2})),),
    )
    return target, periods


@pytest.mark.parametrize("stop_at_first_complete", [False, True], ids=["quality", "first-complete"])
@pytest.mark.parametrize("cancellable", [False, True], ids=["direct", "threaded"])
def test_placement_models_reach_every_solve_without_names(
    monkeypatch, stop_at_first_complete, cancellable
):
    target, periods = two_room_target()
    protos = record_solves(monkeypatch)
    outcome = solve_placement(
        target,
        periods,
        time_limit_seconds=10,
        stop_at_first_complete=stop_at_first_complete,
        should_cancel=(lambda: False) if cancellable else None,
    )

    assert outcome.status == placement_model.STATUS_COMPLETE
    assert outcome.candidate is not None
    assert validate_candidate(target, outcome.candidate).valid
    assert protos
    if stop_at_first_complete:
        assert len(protos) == 1
    else:
        # A later subordinate solve must also see the names removed after its
        # expressions were built.
        assert len(protos) >= 2
    for proto in protos:
        assert_name_free(proto)


@pytest.mark.parametrize("stop_at_first_complete", [False, True], ids=["quality", "first-complete"])
def test_annual_models_reach_every_solve_without_names(monkeypatch, stop_at_first_complete):
    target = annual_planning._snapshot(module_minutes=(100,))
    periods = annual_planning._periods(
        (annual_planning.ORIGIN, time(9), time(10)),
        (annual_planning.ORIGIN, time(10), time(11)),
    )
    protos = record_solves(monkeypatch)

    plan = plan_annual_quotas(
        target,
        periods,
        stop_at_first_complete=stop_at_first_complete,
        time_limit_seconds=5,
    )

    assert plan.status == STATUS_FEASIBLE
    assert plan.latest_week == 0
    assert plan.distribution.total_physical_minutes() - plan.waste_minutes == 100
    assert all(week == 0 for _, week, _ in plan.distribution.counts)
    if stop_at_first_complete:
        assert len(protos) == 1
    else:
        assert len(protos) >= 2
    for proto in protos:
        assert_name_free(proto)


def test_room_optimization_reaches_solve_without_names(monkeypatch):
    target, periods = two_room_target()
    candidate = CandidateSchedule(
        (
            lesson(1, 1, periods[0], 1),
            lesson(2, 1, periods[1], 2, offset=60),
        )
    )
    protos = record_solves(monkeypatch)

    optimized, record = _optimize_rooms(
        target,
        candidate,
        deadline=monotonic() + 5,
        num_workers=1,
        random_seed=1,
    )

    assert protos
    for proto in protos:
        assert_name_free(proto)
    assert validate_candidate(target, optimized).valid
    quality = measure_initial_quality(target, optimized)
    assert quality.room_change_cost == 0
    assert record.stage == placement_model.STAGE_ROOM_CHANGES
    assert record.proven


def test_scope_state_does_not_retain_a_room_pairs_index():
    target, periods = two_room_target()
    scope = _unrestricted_scope(target, periods)
    state = _build_scope_state(target, scope)

    assert not hasattr(state, "room_pairs")
    assert state.room_choice
    assert state.rooms_of
    for (assignment_id, when), rooms in state.rooms_of.items():
        for room_id in rooms:
            assert (assignment_id, when, room_id) in state.room_choice


def test_room_continuity_expression_counts_rooms_from_built_variables():
    target, periods = two_room_target()
    scope = _unrestricted_scope(target, periods)

    def objective_for(rooms_by_period):
        state = _build_scope_state(target, scope)
        model = state.model
        for when in periods:
            model.Add(state.x[(1, when)] == 1)
        for when, room_id in rooms_by_period:
            model.Add(state.room_choice[(1, when, room_id)] == 1)
        model.Minimize(_room_continuity_expression(state))
        solver = cp_model.CpSolver()
        status = solver.Solve(model)
        assert status == cp_model.OPTIMAL
        return int(round(solver.ObjectiveValue()))

    assert objective_for(((periods[0], 1), (periods[1], 2))) == 1
    assert objective_for(((periods[0], 1), (periods[1], 1))) == 0
    assert objective_for(((periods[0], 2), (periods[1], 2))) == 0


@pytest.mark.parametrize(
    ("stop_at_first_complete", "expected_calls"),
    [(False, 1), (True, 0)],
    ids=["continuity", "first-complete"],
)
def test_continuity_expression_is_built_only_when_room_continuity_runs(
    monkeypatch, stop_at_first_complete, expected_calls
):
    target, periods = two_room_target()
    calls = []
    original = placement_model._room_continuity_expression

    def spy(state):
        calls.append(state)
        return original(state)

    monkeypatch.setattr(placement_model, "_room_continuity_expression", spy)

    outcome = solve_placement(
        target,
        periods,
        stop_at_first_complete=stop_at_first_complete,
        time_limit_seconds=10,
    )

    assert outcome.status == placement_model.STATUS_COMPLETE
    assert len(calls) == expected_calls


def test_continuity_semantics_match_the_audited_single_window_optimum():
    periods = (period(0), period(0, start_min=30, end_min=30), period(1))
    target = snapshot(periods, minutes=120)
    target = replace(
        target,
        assignments=(replace(target.assignments[0], eligible_room_ids=frozenset({1, 2})),),
        unavailable=(
            Unavailability(UnavailableResource.ROOM, 2, period(0, end=9, end_min=30)),
            Unavailability(UnavailableResource.ROOM, 1, period(0, start=10, end=10, end_min=30)),
            Unavailability(UnavailableResource.ROOM, 2, periods[2]),
        ),
    )

    outcome = solve_placement(target, periods, time_limit_seconds=10)

    assert outcome.status == placement_model.STATUS_COMPLETE
    assert outcome.candidate is not None
    assert validate_candidate(target, outcome.candidate).valid
    assert measure_initial_quality(target, outcome.candidate).room_change_cost == 0
    assert any(
        stage.stage == placement_model.STAGE_ROOM_CHANGES for stage in outcome.evidence.stages
    )
