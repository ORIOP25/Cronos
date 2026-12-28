"""WBS 2.3.1/2.3.2: weekly preferences become hard and soft unavailability.

The pure conversion is exercised without a database; the class rows use the
same levels and names as the teachers (D01, D02).
"""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.scheduler.domain.candidate import (
    CandidateSchedule,
    GridSlot,
    HandCount,
    ScheduledLesson,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.quality import measure_initial_quality
from app.scheduler.infrastructure.snapshot import (
    _apply_operational_demand,
    _CalendarData,
    _preference_unavailability,
    _unit_hand_counts,
)
from tests.unit.test_scheduler_class_capacity_v1 import _snapshot, assignment
from tests.unit.test_scheduler_w04_w05_regressions_v1 import period


def _calendar(periods, signatures):
    by_signature = {}
    by_date = {}
    timeslots_by_signature = {}
    for row in periods:
        signature = (row.building_id, row.school_date.weekday(), row.start_local, row.end_local)
        by_signature.setdefault(signature, []).append(row)
        by_date.setdefault(row.school_date, []).append(row)
    for timeslot_id, signature in signatures.items():
        timeslots_by_signature.setdefault(signature, set()).add(timeslot_id)
    return _CalendarData(
        grid_slots=tuple(
            dict.fromkeys(
                GridSlot(row.school_date.weekday(), row.start_local, row.end_local)
                for row in periods
            )
        ),
        periods=tuple(periods),
        blocked_dates=frozenset(),
        class_blocked_dates={},
        periods_by_signature={key: tuple(value) for key, value in by_signature.items()},
        periods_by_date={key: tuple(value) for key, value in by_date.items()},
        signature_by_timeslot=dict(signatures),
        timeslots_by_signature={
            key: frozenset(value) for key, value in timeslots_by_signature.items()
        },
    )


MONDAY = (None, 0, period(0).start_local, period(0).end_local)
TUESDAY = (None, 1, period(1).start_local, period(1).end_local)
WEDNESDAY = (None, 2, period(2).start_local, period(2).end_local)
SIGNATURES = {10: MONDAY, 11: TUESDAY, 12: WEDNESDAY}


def test_a_blank_block_of_a_submitted_class_is_hard_for_every_matching_period():
    periods = (period(0), period(1))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
        UnavailableResource.CLASS, [(1, 11, 2, 1)], calendar, submitted={1: None}
    )

    assert [row.period for row in hard] == [periods[0]]
    assert all(row.resource_type is UnavailableResource.CLASS for row in hard)
    assert all(row.resource_id == 1 for row in hard)
    assert soft == []


def test_an_additional_block_is_soft_unavailability():
    periods = (period(0), period(1))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
        UnavailableResource.CLASS, [(1, 10, 0, 1), (1, 11, 2, 1)], calendar, submitted={1: None}
    )

    assert hard == []
    assert [row.period for row in soft] == [periods[0]]


def test_lessons_marks_cover_the_preferred_blocks_and_the_others_are_soft():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
        UnavailableResource.CLASS,
        [(1, 10, 2, 1), (1, 11, 0, 1), (1, 12, 0, 1)],
        calendar,
        submitted={1: None},
    )

    assert hard == []
    assert {row.period for row in soft} == {periods[1], periods[2]}


def test_an_unknown_timeslot_is_ignored():
    periods = (period(0),)
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
        UnavailableResource.CLASS, [(1, 99, 2, 1)], calendar, submitted={}
    )

    assert hard == []
    assert soft == []


def test_a_class_avoid_period_counts_as_a_preference_violation():
    periods = (period(0),)
    snapshot = replace(
        _snapshot(periods, (assignment(1, 1, 1, 1, 60),)),
        soft_unavailable=(Unavailability(UnavailableResource.CLASS, 1, periods[0]),),
    )
    lesson = ScheduledLesson(
        lesson_id=1,
        assignment_id=1,
        period=periods[0],
        room_id=1,
        credit_minutes=60,
        slices=(ModuleSlice(1, 1, 0, 60),),
    )

    quality = measure_initial_quality(snapshot, CandidateSchedule((lesson,)))

    assert quality.preference_cost_minutes == 60


@pytest.mark.parametrize(
    ("planned", "expected"),
    [
        pytest.param({1: 60}, {1: 120}, id="inside-the-module"),
        pytest.param({1: 180}, {1: 180, 2: 60}, id="what-is-left-goes-to-the-next-module"),
        pytest.param({1: 60, 2: 60}, {1: 120, 2: 60}, id="each-in-its-module"),
        pytest.param({1: 600}, {1: 180, 2: 120}, id="never-more-than-the-plan"),
        pytest.param({9: 60}, {1: 120}, id="a-module-that-left-the-plan"),
        pytest.param({2: 180}, {1: 120, 2: 120}, id="the-last-module-is-full"),
    ],
)
def test_the_hours_of_planned_substitutions_come_out_of_the_plan(planned, expected):
    modules = {5: (ModuleRequirement(2, 2, 120), ModuleRequirement(1, 1, 180))}

    assert _apply_operational_demand({5: {1: 60}}, modules, {5: planned}) == {5: expected}


def test_hours_set_by_hand_follow_the_class_that_is_ahead_and_the_minutes_of_today():
    early, late = datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 10, 2, tzinfo=UTC)
    joint = SimpleNamespace(assignment_id=9, class_ids=(1, 2), subject_id=10)
    by_module = {(1, 10, 5): HandCount(60, early), (2, 10, 5): HandCount(30, late)}

    ahead = _unit_hand_counts(by_module, [joint], {9: {5: 90, 6: 60}})
    annulled = _unit_hand_counts(by_module, [joint], {9: {5: 0}})

    assert ahead == {9: {5: HandCount(60, early)}}
    assert annulled == {9: {5: HandCount(0, early)}}
