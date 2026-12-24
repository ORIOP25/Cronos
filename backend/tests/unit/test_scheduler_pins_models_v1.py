"""Fixed-time lessons in the CP-SAT models and in "Regras não cumpridas" (S19 corrections)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta

import pytest

from app.scheduler.domain.candidate import (
    CandidateSchedule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.pins import pin_shortfalls
from app.scheduler.domain.rule_primitives import SchoolRuleSet
from app.scheduler.domain.rule_shortfalls import rule_shortfalls
from app.scheduler.infrastructure import diagnostics
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.placement_model import solve_placement
from tests.unit.test_scheduler_buildings_construction_v1 import (
    MARKED_DAYS,
    MONDAY,
    ORIGIN,
    _assignment,
    _building_maps,
    _period,
    _slots,
    _snapshot,
)
from tests.unit.test_scheduler_pins_v1 import (
    NINE,
    TEN,
    WEEK,
    _hours,
    _pin,
    _resolve,
    _rule,
    _school,
    _short_day_week,
    _with_pins,
)

LATE = WEEK[0] + timedelta(weeks=18)


def _two_classes():
    return (
        _assignment(1, minutes=480),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=202,
            room_ids=frozenset({302}),
            subject_id=102,
            module_id=2,
            minutes=480,
        ),
    )


def _weeks_of(plan) -> dict[int, dict[int, int]]:
    found: dict[int, dict[int, int]] = {}
    for (assignment_id, week, _duration), count in plan.distribution.counts.items():
        found.setdefault(assignment_id, {})[week] = count
    return found


@pytest.mark.parametrize("limit", [None, 0], ids=["first plan", "incumbent"])
def test_a_late_pin_keeps_everything_else_early(limit) -> None:
    snapshot, periods = _school(_pin(_hours(LATE, TEN)), assignments=_two_classes(), weeks=20)

    plan = plan_annual_quotas(snapshot, periods, latest_week_limit=limit, time_limit_seconds=30.0)

    assert plan.status == "FEASIBLE"
    assert plan.latest_week == 0
    assert _weeks_of(plan) == {1: {0: 7, 18: 1}, 2: {0: 8}}


def test_a_weekly_pin_all_year_does_not_delay_the_others() -> None:
    pins = [_pin(_hours(WEEK[0] + timedelta(weeks=number), TEN)) for number in range(20)]
    snapshot, periods = _school(*pins, assignments=_two_classes(), weeks=20)

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)

    weeks = _weeks_of(plan)
    assert plan.latest_week == 0
    assert weeks[2] == {0: 8}
    assert sorted(weeks[1].values()) == [1] * 8


@pytest.mark.parametrize(("lessons", "status"), [(21, "FEASIBLE"), (22, "INFEASIBLE")])
def test_what_exceeds_the_pin_counts_for_the_latest_week(lessons, status) -> None:
    """Twenty lessons fit in week 0; only the pinned one may be later."""
    snapshot, periods = _school(
        _pin(_hours(LATE, TEN)), assignments=(_assignment(minutes=60 * lessons),), weeks=20
    )

    plan = plan_annual_quotas(snapshot, periods, latest_week_limit=0, time_limit_seconds=30.0)

    assert plan.status == status


def test_without_pins_the_annual_model_is_the_one_from_before(monkeypatch) -> None:
    """The hash was recorded by running this school on commit 3d7dba4b."""
    days = [ORIGIN + timedelta(weeks=week, days=day) for week in range(3) for day in range(5)]
    periods = tuple(
        _period(day, time(hour), time(hour + 1)) for day in days for hour in (9, 10, 11)
    )
    snapshot = _snapshot(
        _two_classes(), slots=_slots(*periods), preferred_end_date=days[-1], hard_end_date=days[-1]
    )
    models: list[str] = []
    monkeypatch.setattr(
        diagnostics, "model_built", lambda phase, model: models.append(str(model.Proto()))
    )

    plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)

    assert hashlib.sha256(models[0].encode()).hexdigest() == (
        "4b4dfefef5f57312d3085788aa7652ecf59ce7122eecb7a2cf2e0f4b268e7015"
    )


# Two buildings with different hours; teacher 203 works in both, marked by day.
HOURS = {1: (time(9), time(10, 10)), 2: (time(8, 30), time(9, 40))}


def _different_hours_school(week=2):
    days = [ORIGIN + timedelta(weeks=week, days=day) for week in range(3) for day in range(5)]
    periods = tuple(
        _period(day, start, time(start.hour + 1, start.minute), building_id=building)
        for building, starts in HOURS.items()
        for day in days
        for start in starts
    )
    blanks = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for teacher, marked in MARKED_DAYS.items()
        for period in periods
        if period.school_date.weekday() not in marked.get(period.building_id, ())
    )
    assignments = (
        _assignment(1, minutes=360),
        _assignment(3, teacher_id=203, subject_id=103, module_id=3, minutes=120),
        _assignment(
            4,
            class_ids=(11,),
            teacher_id=203,
            room_ids=frozenset({302}),
            subject_id=104,
            module_id=4,
            minutes=120,
        ),
    )

    def at(day, building):
        later = day + timedelta(weeks=week)
        start = HOURS[building][1]
        return (_period(later, start, time(start.hour + 1, start.minute), building_id=building),)

    pins = (
        _pin(at(WEEK[0], 1), 3, rule_id=1),
        _pin(at(WEEK[4], 2), 4, rule_id=2),
        _pin(at(WEEK[1], 2), 4, rule_id=3),  # no mark in building two that day
    )
    snapshot = _snapshot(
        assignments,
        slots=_slots(*periods),
        unavailable=blanks,
        school_rules=SchoolRuleSet.of((), pins=pins),
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        **_building_maps(),
    )
    return snapshot, periods


def _missing_by_rule(snapshot, candidate) -> dict[int, int]:
    assert validate_candidate(snapshot, candidate).valid
    return {pin.rule_id: minutes for pin, minutes in pin_shortfalls(snapshot, candidate)}


def test_the_models_give_the_pins_in_buildings_with_different_hours() -> None:
    snapshot, periods = _different_hours_school()

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
    detailed = solve_placement(
        snapshot, periods, distribution=plan.distribution, time_limit_seconds=30.0
    )

    assert plan.latest_week == 0
    assert _missing_by_rule(snapshot, detailed.candidate) == {3: 60}


def test_the_exact_model_gives_the_pins_in_buildings_with_different_hours() -> None:
    """Pins of the first week: without quotas the exact model ranks finishing early first."""
    snapshot, periods = _different_hours_school(week=0)

    exact = solve_placement(snapshot, periods, time_limit_seconds=30.0)

    assert _missing_by_rule(snapshot, exact.candidate) == {3: 60}


def _orphan_rule_school(**changes):
    """The rule names teacher 201; teacher 202 has replaced them in the class."""
    assignments = (_assignment(teacher_id=202, minutes=300),)
    pins = _resolve(_rule(), assignments, _hours(MONDAY, NINE, TEN))
    return _with_pins(*pins, assignments=assignments, **changes)


def test_a_rule_that_matches_no_assignment_is_reported_with_what_it_asks() -> None:
    snapshot = _orphan_rule_school()
    plan = solve_placement(snapshot, _hours(MONDAY, NINE, TEN), time_limit_seconds=30.0)

    ((row), *others) = rule_shortfalls(snapshot, plan.candidate)

    assert not others
    assert (row.rule_id, row.missing_minutes) == (7, 120)


def test_a_rule_that_matches_no_assignment_is_silent_on_past_days() -> None:
    snapshot = _orphan_rule_school(now_utc=datetime(2026, 9, 22, 8, 0, tzinfo=UTC))

    assert rule_shortfalls(snapshot, CandidateSchedule(())) == ()


def test_a_rule_of_an_archived_teacher_is_reported_with_what_it_asks() -> None:
    snapshot = _with_pins(_pin(_hours(MONDAY, NINE)), assignments=(_assignment(minutes=60),))
    archived = replace(
        snapshot, inactive_teacher_ids=frozenset({snapshot.assignments[0].teacher_id})
    )

    (row,) = rule_shortfalls(archived, CandidateSchedule(()))

    assert row.missing_minutes == 60


@pytest.mark.parametrize("edited", [False, True], ids=["switched off", "edited"])
def test_a_published_short_day_of_a_pin_stays_valid_without_the_pin(edited) -> None:
    pinned, free, candidate, _ = _short_day_week()
    nine = candidate.lessons[0].period
    later = SchoolRuleSet.of(
        (), free.school_rules.class_hours, pins=(_pin(_hours(MONDAY, TEN)),) if edited else ()
    )
    published = replace(
        free,
        school_rules=later,
        protected_lessons=(candidate.lessons[0],),
        protected_dates=frozenset({nine.school_date}),
    )

    report = validate_candidate(published, candidate)

    assert report.valid, [row.message for row in report.violations]
    assert pinned.school_rules.pins
