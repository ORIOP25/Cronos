"""Work shared by one diagnosis or one job, without changing any result."""

from __future__ import annotations

from dataclasses import replace
from datetime import time, timedelta
from types import SimpleNamespace

import pytest

from app import scheduler_v1_worker
from app.scheduler.application import publishing
from app.scheduler.application.generation import generate_complete
from app.scheduler.application.recovery import repair_schedule
from app.scheduler.domain import capacity, diagnostics
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.capacity import aggregate_capacity_check, eligible_periods
from app.scheduler.domain.diagnostics import (
    diagnose_partial,
    explain_unplaced,
    unplaced_cause_map,
    unplaced_room_causes,
    unplaced_rule_sentences,
)
from app.scheduler.domain.projection import UnplacedModule
from app.scheduler.domain.rule_shortfalls import ScheduleException
from app.scheduler.domain.school_rules import RuleKind, TargetKind
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.search import (
    search_adaptive_schedule,
    search_complete_schedule,
)
from tests.unit import test_scheduler_partial_orchestration_v1 as partial
from tests.unit import test_scheduler_room_rules_v1 as rooms

AZORES = "Atlantic/Azores"
B1, B2 = 1, 2
HOURS = {
    B1: ((time(9), time(10)), (time(10, 10), time(11, 10))),
    B2: ((time(8, 30), time(9, 30)), (time(9, 40), time(10, 40))),
}


def _two_building_school() -> tuple[PlanningSnapshot, tuple[Period, ...]]:
    day = rooms.day
    periods = [
        normalize_period(day(offset), start, end, rooms.TZ, building_id=building)
        for offset in (*range(5), *range(7, 12))
        for building, hours in HOURS.items()
        for start, end in hours
    ]
    outside_grid = (
        normalize_period(day(0), time(14), time(15), rooms.TZ, building_id=B1),
        normalize_period(day(5), time(9), time(10), rooms.TZ, building_id=B1),
    )
    other_zone = normalize_period(day(1), time(9), time(10), AZORES, building_id=B1)
    shared_teacher = 1
    assignments = (
        rooms._assignment(1, classes=(10, 11), teacher=shared_teacher, rooms=frozenset({100})),
        rooms._assignment(2, classes=(12,), teacher=shared_teacher, rooms=frozenset({200})),
        rooms._assignment(3, classes=(10,), teacher=2, subject=11, rooms=frozenset({101})),
        rooms._assignment(4, classes=(12,), teacher=3, subject=12, rooms=frozenset({200})),
    )
    protected = (
        partial._lesson(1, 3, day(2), time(9), time(10), 101, 1, 0),
        partial._lesson(2, 4, day(3), time(8, 30), time(9, 30), 200, 1, 0),
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=day(1),
        preferred_end_date=day(9),
        hard_end_date=day(10),
        timezone_name=rooms.TZ,
        grid_slots=tuple(
            GridSlot(weekday, start, end, building)
            for weekday in range(5)
            for building, hours in HOURS.items()
            for start, end in hours
        ),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset({day(4)}),
        class_blocked_dates={11: frozenset({day(7)})},
        unavailable=tuple(
            Unavailability.physical(UnavailableResource.TEACHER, shared_teacher, period)
            for period in periods
            if period.building_id == B1 and period.school_date == day(8)
        ),
        protected_lessons=protected,
        protected_dates=frozenset({day(9)}),
        now_utc=periods[4].start_utc,
        class_building_ids={10: B1, 11: B1, 12: B2},
        room_building={100: B1, 101: B1, 200: B2},
    )
    ordered = (*reversed(periods), *periods[:6], *outside_grid, other_zone)
    return snapshot, ordered


def _reference_eligible(snapshot, assignment, periods) -> tuple[Period, ...]:
    """The definition of an eligible period, written the plain way."""
    protected = [
        (lesson, snapshot.assignment_for(lesson.assignment_id))
        for lesson in snapshot.protected_lessons
    ]
    resources = [(UnavailableResource.TEACHER, assignment.teacher_id)]
    resources += [(UnavailableResource.CLASS, row) for row in assignment.class_ids]
    own_end = max(
        (
            lesson.period.end_utc
            for lesson, owner in protected
            if owner.assignment_id == assignment.assignment_id
        ),
        default=None,
    )
    unique = {(row.start_utc, row.end_utc, row.building_id or 0): row for row in periods}
    found = []
    for key in sorted(unique):
        period = unique[key]
        day = period.school_date
        buildings = {snapshot.class_building_ids[row] for row in assignment.class_ids}
        clashes = [
            lesson
            for lesson, owner in protected
            if owner.teacher_id == assignment.teacher_id
            or set(owner.class_ids) & set(assignment.class_ids)
        ]
        if (
            period.timezone_name != snapshot.timezone_name
            or not snapshot.origin <= day <= snapshot.assignment_end_date(assignment)
            or day in snapshot.protected_dates
            or (snapshot.now_utc is not None and period.start_utc <= snapshot.now_utc)
            or not any(slot.matches(period) for slot in snapshot.grid_slots)
            or any(snapshot.blocked_on(row, day) for row in assignment.class_ids)
            or buildings != {period.building_id}
            or any(
                row.overlaps(period)
                for resource_type, resource_id in resources
                for row in snapshot.hard_unavailable_on(resource_type, resource_id, day)
            )
            or any(period.overlaps(lesson.period) for lesson in clashes)
            or (own_end is not None and period.start_utc < own_end)
            or not any(
                capacity.room_free(snapshot, room_id, period)
                for room_id in capacity.rooms_for(snapshot, assignment, period)
            )
        ):
            continue
        found.append(period)
    return tuple(found)


def _assert_matches_reference(snapshot, periods) -> None:
    for assignment in snapshot.assignments:
        assert eligible_periods(snapshot, assignment, periods) == _reference_eligible(
            snapshot, assignment, periods
        ), assignment.assignment_id


def test_eligible_periods_match_the_plain_definition_and_follow_a_replaced_snapshot():
    snapshot, periods = _two_building_school()

    _assert_matches_reference(snapshot, periods)
    assert all(eligible_periods(snapshot, row, periods) for row in snapshot.assignments)

    day = rooms.day
    for change in (
        {"blocked_dates": frozenset({day(1), day(2)})},
        {"origin": day(3)},
        {"now_utc": None, "protected_dates": frozenset()},
        {"grid_slots": snapshot.grid_slots[::3]},
    ):
        changed = replace(snapshot, **change)
        _assert_matches_reference(changed, periods)
    _assert_matches_reference(snapshot, periods[:20])
    _assert_matches_reference(snapshot, periods)


@pytest.mark.parametrize("slot_building", (None, B1, B2))
@pytest.mark.parametrize("period_building", (None, B1, B2))
def test_a_grid_or_period_without_building_matches_as_the_slots_decide(
    slot_building, period_building
):
    snapshot, _periods = _two_building_school()
    start, end = HOURS[B1][0]
    snapshot = replace(snapshot, grid_slots=(GridSlot(0, start, end, slot_building),))
    for offset, first in ((0, start), (1, start), (0, time(8, 30))):
        period = normalize_period(
            rooms.day(offset), first, end, rooms.TZ, building_id=period_building
        )
        assert snapshot.on_grid(period) == snapshot.grid_slots[0].matches(period)


def test_the_grid_is_read_once_for_all_assignments(monkeypatch):
    snapshot, periods = _two_building_school()
    sorts, matches = [], []
    real_sort, real_matches = capacity.canonical_periods, GridSlot.matches
    monkeypatch.setattr(
        capacity, "canonical_periods", lambda rows: sorts.append(1) or real_sort(rows)
    )
    monkeypatch.setattr(
        GridSlot, "matches", lambda self, row: matches.append(1) or real_matches(self, row)
    )

    for _ in range(3):
        for assignment in snapshot.assignments:
            eligible_periods(snapshot, assignment, periods)

    assert len(sorts) == 1
    assert matches == []


# ------------------------------------------------------- one explanation per job


def _room_too_small():
    periods = tuple(rooms._slot(offset, start) for offset in range(2) for start in rooms.B1_STARTS)
    snapshot = rooms._snapshot(
        (
            rooms._assignment(1, classes=(10, 11), rooms=frozenset({100, 101})),
            rooms._assignment(2, classes=(12,), teacher=2, subject=11),
        ),
        periods,
    )
    target, _ = rooms._with_rules(
        snapshot,
        periods,
        rooms._rule(RuleKind.ROOM_REQUIRED, rooms=(102,), teachers=(1,)),
        names={(TargetKind.ROOM, 102): "Sala Pequena", (TargetKind.TEACHER, 1): "Professor A"},
        room_capacities={100: 50, 101: 50, 102: 20},
        class_sizes={10: 25, 11: 25, 12: 20},
    )
    return target, periods, construct_schedule(target, periods, allow_partial=True)


def _school_rule():
    periods = (rooms._slot(0, time(9)), rooms._slot(0, time(10)))
    window = rooms._rule(
        RuleKind.SUBJECT_WINDOW,
        subjects=(10,),
        start_time=time(9),
        end_time=time(10),
        dates=(rooms.day(0),),
    )
    target, _ = rooms._with_rules(
        rooms._snapshot((rooms._assignment(1, minutes=120),), periods),
        periods,
        window,
        names=rooms._sentence_names(),
    )
    return target, periods, construct_schedule(target, periods, allow_partial=True)


def _assignment_block(*, teacher_minutes=120):
    periods = tuple(rooms._slot(0, time(hour)) for hour in (9, 10, 11))
    assignments = (
        rooms._assignment(1, minutes=teacher_minutes),
        rooms._assignment(2, classes=(11,), subject=11, minutes=teacher_minutes),
    )
    rule = rooms._rule(RuleKind.NO_LESSONS, subjects=(10,), dates=(rooms.day(0),))
    target, _ = rooms._with_rules(
        rooms._snapshot(assignments, periods), periods, rule, names=rooms._sentence_names()
    )
    assert target.school_rules.assignment_blocks
    return target, periods, construct_schedule(target, periods, allow_partial=True)


def _no_rules():
    periods = (rooms._slot(0, time(9)),)
    snapshot = rooms._snapshot((rooms._assignment(1, minutes=120),), periods)
    return snapshot, periods, CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 120),))


SCENARIOS = {
    "no_rules": _no_rules,
    "room_rule": _room_too_small,
    "school_rule": _school_rule,
    "assignment_block": _assignment_block,
    "assignment_block_without_shortage": lambda: _assignment_block(teacher_minutes=60),
}


@pytest.mark.parametrize("build", SCENARIOS.values(), ids=SCENARIOS)
def test_the_shared_explanation_gives_the_same_diagnoses_and_payloads(build):
    snapshot, periods, candidate = build()
    assert candidate.unplaced
    check = aggregate_capacity_check(snapshot, periods)

    explanation = explain_unplaced(snapshot, candidate, periods, capacity=check)

    assert explanation.sentences == unplaced_rule_sentences(snapshot, candidate, periods)
    assert explanation.room_causes == unplaced_room_causes(snapshot, candidate, periods)
    assert explanation.causes == unplaced_cause_map(snapshot, candidate, periods)
    assert diagnose_partial(
        snapshot, candidate, periods, capacity=check, explanation=explanation
    ) == diagnose_partial(snapshot, candidate, periods)
    assert publishing._partial_metrics(
        snapshot, candidate, periods, None, explanation
    ) == publishing._partial_metrics(snapshot, candidate, periods, None)


def _count_cause_maps(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = diagnostics.unplaced_cause_map

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(diagnostics, "unplaced_cause_map", counted)
    return calls


EXTRA_LESSON = ScheduleException("EXTRA_LESSON", 1, partial.ORIGIN, 60, "Inglês")


def _payload(strategy, snapshot, periods, result):
    claim = SimpleNamespace(strategy=strategy)
    bundle = SimpleNamespace(
        snapshot=snapshot,
        periods=periods,
        warnings=(),
        extra_lessons=(EXTRA_LESSON,),
        published_groups=(),
    )
    return scheduler_v1_worker._build_payload(claim, bundle, result)


def _assert_one_explanation(strategy, snapshot, periods, result, calls) -> None:
    payload = _payload(strategy, snapshot, periods, result)

    assert len(calls) == 1
    recomputed = _payload(strategy, snapshot, periods, replace(result, explanation=None))
    assert payload == recomputed
    assert "explanation" not in payload.metrics
    assert "EXTRA_LESSON" in {row["kind"] for row in payload.metrics["exceptions"]}


def test_a_generation_job_computes_the_cause_map_once(monkeypatch):
    assignment = partial._assignment(1, (1,), 1, 1200)
    snapshot = partial._snapshot((assignment,), authorized_after_preferred=frozenset())
    periods = partial._periods(partial.ORIGIN, partial.PREFERRED)
    calls = _count_cause_maps(monkeypatch)

    result = generate_complete(
        snapshot, periods, search=search_complete_schedule, allow_partial=True
    )

    assert result.candidate.unplaced
    _assert_one_explanation(
        SchedulingStrategy.COMPLETE_GENERATION, snapshot, periods, result, calls
    )


def test_a_recovery_job_computes_the_cause_map_once(monkeypatch):
    baseline = CandidateSchedule(
        (partial._lesson(1, 1, partial.ORIGIN, time(9), time(10), 1, 1, 0),)
    )
    end = partial.ORIGIN + timedelta(days=4)
    snapshot = partial._snapshot(
        (partial._assignment(1, (1,), 1, 720),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        baseline_lessons=baseline.lessons,
        preferred=end,
        hard=end,
    )
    periods = partial._periods(partial.ORIGIN, end)
    calls = _count_cause_maps(monkeypatch)

    result = repair_schedule(
        snapshot,
        periods,
        baseline,
        search=search_adaptive_schedule,
        policy=partial.POLICY,
        allow_partial=True,
    )

    assert result.candidate.unplaced
    _assert_one_explanation(SchedulingStrategy.ADAPTIVE_RECOVERY, snapshot, periods, result, calls)
