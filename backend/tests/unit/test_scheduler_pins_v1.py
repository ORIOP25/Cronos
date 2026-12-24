"""Lessons at a fixed time, "Aula em hora marcada" (Phase 4 S19): a request, never an invariant.

This covers the domain, the resolution of the rule, the validator and both constructors.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from time import monotonic

import pytest

from app.scheduler.domain.candidate import (
    CandidateSchedule,
    GridSlot,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
    UnplacedModule,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    accepted_short_days,
    validate_candidate,
)
from app.scheduler.domain.class_day_gaps import class_day_excess_minutes
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.pins import (
    booked_intervals,
    is_pinned,
    open_pins,
    pin_shortfalls,
    pins_at,
)
from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
from app.scheduler.domain.priority_value import _gap_minutes
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.rule_primitives import (
    ClassHourRules,
    ClassOrder,
    ModuleHold,
    Pin,
    SchoolRuleSet,
    SimultaneousLimit,
)
from app.scheduler.domain.rule_shortfalls import rule_shortfalls
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleTarget,
    SchoolRule,
    SchoolRuleError,
    TargetKind,
    rule_sentence,
    validate_rule,
)
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure.annual_model import plan_annual_quotas, week_index
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.class_day_repair import repair_class_days
from app.scheduler.infrastructure.construction_support import _better, keep_every_hour
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import solve_placement
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from tests.unit.test_scheduler_buildings_construction_v1 import (
    MONDAY,
    ORIGIN,
    TZ,
    _assignment,
    _lesson,
    _marked_only_school,
    _period,
    _slots,
    _snapshot,
)
from tests.unit.test_scheduler_class_day_compaction_v1 import (
    tdes_day,
    times_by_lesson,
    weights,
    window,
)

TUESDAY = ORIGIN + timedelta(days=1)
NEXT_MONDAY = ORIGIN + timedelta(days=7)
NINE, TEN, ELEVEN, TWELVE = time(9), time(10), time(11), time(12)


def _hours(day, *starts, building=None):
    return tuple(
        _period(day, start, time(start.hour + 1, start.minute), building_id=building)
        for start in starts
    )


def _pin(periods, *assignment_ids, lessons=None, rule_id=7, sentence="Pedido") -> Pin:
    return Pin(
        assignment_ids or (1,),
        tuple(periods),
        len(periods) if lessons is None else lessons,
        rule_id,
        sentence,
    )


def _with_pins(*pins, assignments=None, **changes):
    assignments = assignments or (_assignment(minutes=300),)
    periods = (*_hours(MONDAY, NINE, TEN, ELEVEN), *_hours(TUESDAY, NINE, TEN, ELEVEN))
    rules = SchoolRuleSet.of((), pins=pins, **changes.pop("rules", {}))
    return _snapshot(assignments, slots=_slots(*periods), school_rules=rules, **changes)


def _unplaced(assignment_id=1, module_id=1, minutes=60):
    return (UnplacedModule(assignment_id, module_id, minutes),)


# ------------------------------------------------------------------ serialization


def test_no_rules_stay_as_before() -> None:
    """F4-R42: no pin, no key and no change of the digest."""
    assert SchoolRuleSet.of((), pins=()) is None
    hours = ClassHourRules(max_day_minutes=300)
    plain = SchoolRuleSet.of((), hours)

    assert "pins" not in plain.to_dict()
    assert SchoolRuleSet.of((), hours, pins=()).cache_text() == plain.cache_text()


def test_pins_round_trip_change_the_digest_and_drop_duplicates() -> None:
    periods = _hours(MONDAY, TEN, NINE, building=2)
    rules = SchoolRuleSet.of((), pins=(_pin(periods, 3, 1, rule_id=9), _pin(periods, 3, 1)))

    (only,) = rules.pins
    assert only.assignment_ids == (3, 1)
    assert [row.start_local for row in only.periods] == [NINE, TEN]
    assert only.rule_id == 7
    restored = SchoolRuleSet.from_dict(rules.to_dict())
    assert restored == rules and restored.cache_text() == rules.cache_text()
    assert (
        rules.cache_text()
        != SchoolRuleSet.of((), pins=(_pin(periods, 3, 1, lessons=1),)).cache_text()
    )


# ------------------------------------------------------------------ open pins


def test_past_and_window_days_are_neither_planned_nor_judged() -> None:
    now = datetime(2026, 9, 21, 9, 30, tzinfo=UTC)  # Monday 10:30 in Lisbon
    today = _pin(_hours(MONDAY, NINE, TEN, ELEVEN))
    frozen = _pin(_hours(TUESDAY, NINE))
    later = _pin(_hours(NEXT_MONDAY, NINE))
    snapshot = _with_pins(today, frozen, later, now_utc=now, protected_dates=frozenset({TUESDAY}))

    first, second = open_pins(snapshot)
    assert [row.start_local for row in first.periods] == [ELEVEN]
    assert first.lessons == 1
    assert second.periods == later.periods
    empty = CandidateSchedule((), _unplaced())
    assert [minutes for _pin_, minutes in pin_shortfalls(snapshot, empty)] == [60, 60]


def test_protected_lessons_count_against_the_pin() -> None:
    nine, ten = _hours(MONDAY, NINE, TEN)
    snapshot = _with_pins(
        _pin((nine, ten)),
        now_utc=datetime(2026, 9, 21, 8, 30, tzinfo=UTC),
        protected_lessons=(_lesson(1, 1, nine),),
        executed_minutes={},
    )

    (pin,) = open_pins(snapshot)
    assert (pin.periods, pin.lessons) == ((ten,), 1)


@pytest.mark.parametrize(
    "changes",
    [
        {"class_blocked_dates": {10: frozenset({MONDAY})}},
        {"inactive_teacher_ids": frozenset({201})},
        {"preferred_end_date": MONDAY - timedelta(days=0), "origin": MONDAY},
    ],
)
def test_a_pin_that_nobody_can_plan_is_closed(changes) -> None:
    day = NEXT_MONDAY if "preferred_end_date" in changes else MONDAY
    snapshot = _with_pins(_pin(_hours(day, NINE)), **changes)

    assert open_pins(snapshot) == ()


def test_a_school_without_pins_answers_nothing() -> None:
    snapshot = _snapshot((_assignment(),), slots=_slots(*_hours(MONDAY, NINE)))
    (nine,) = _hours(MONDAY, NINE)

    assert open_pins(snapshot) == ()
    assert pins_at(snapshot, nine) == ()
    assert not is_pinned(snapshot, {}, 1, nine)
    assert pin_shortfalls(snapshot, CandidateSchedule(())) == ()


def test_pins_at_a_period_and_pinned_lessons() -> None:
    nine, ten, eleven = _hours(MONDAY, NINE, TEN, ELEVEN)
    pin = _pin((nine, ten), 1, lessons=1)
    snapshot = _with_pins(pin)

    assert pins_at(snapshot, nine) == pins_at(snapshot, ten) == (pin,)
    assert pins_at(snapshot, eleven) == ()
    one = booked_intervals((_lesson(1, 1, ten),))
    assert is_pinned(snapshot, one, 1, ten)
    assert not is_pinned(snapshot, one, 2, ten) and not is_pinned(snapshot, one, 1, eleven)
    # Two given where one is asked: each of them can go, so neither is pinned.
    both = booked_intervals((_lesson(1, 1, nine), _lesson(2, 1, ten)))
    assert not is_pinned(snapshot, both, 1, nine) and not is_pinned(snapshot, both, 1, ten)


# ------------------------------------------------------------------ shortfalls and validator


def test_shortfalls_have_the_exact_minutes_and_keep_the_proposal_valid() -> None:
    """F4-R35: one row per rule; the request never makes the proposal invalid."""
    nine, ten = _hours(MONDAY, NINE, TEN)
    snapshot = _with_pins(
        _pin((nine, ten)),
        _pin(_hours(TUESDAY, NINE)),
        assignments=(_assignment(minutes=120),),
    )
    candidate = CandidateSchedule((_lesson(1, 1, nine),), _unplaced())

    assert [minutes for _pin_, minutes in pin_shortfalls(snapshot, candidate)] == [60, 60]
    (row,) = rule_shortfalls(snapshot, candidate)
    assert (row.rule_id, row.sentence, row.missing_minutes) == (7, "Pedido", 120)
    assert validate_candidate(snapshot, candidate).valid


def test_asking_more_lessons_than_the_window_holds_is_a_shortfall() -> None:
    nine, ten = _hours(MONDAY, NINE, TEN)
    snapshot = _with_pins(_pin((nine, ten), lessons=3))
    candidate = CandidateSchedule((_lesson(1, 1, nine), _lesson(2, 1, ten)), _unplaced())

    assert [minutes for _pin_, minutes in pin_shortfalls(snapshot, candidate)] == [60]


def test_a_pin_after_the_last_lesson_of_hours_all_given_is_not_judged() -> None:
    nine, ten = _hours(MONDAY, NINE, TEN)
    snapshot = _with_pins(
        _pin(_hours(TUESDAY, NINE)),
        _pin(_hours(NEXT_MONDAY, NINE)),
        assignments=(_assignment(minutes=120),),
    )
    complete = CandidateSchedule((_lesson(1, 1, nine), _lesson(2, 1, ten)))

    assert pin_shortfalls(snapshot, complete) == ()
    pending = CandidateSchedule((_lesson(1, 1, nine),), _unplaced())
    assert [minutes for _pin_, minutes in pin_shortfalls(snapshot, pending)] == [60, 60]


def test_any_alternative_assignment_of_the_teacher_gives_the_pin() -> None:
    nine, ten = _hours(MONDAY, NINE, TEN)
    assignments = (_assignment(1, minutes=60), _assignment(2, module_id=2, minutes=60))
    snapshot = _with_pins(_pin((nine, ten), 1, 2), assignments=assignments)
    candidate = CandidateSchedule(
        (_lesson(1, 1, nine), _lesson(2, 2, ten, module_id=2)),
    )

    assert pin_shortfalls(snapshot, candidate) == ()


def test_a_joint_lesson_gives_the_pin_of_either_class() -> None:
    (nine,) = _hours(MONDAY, NINE)
    assignments = (_assignment(class_ids=(10, 11), minutes=120),)
    snapshot = _with_pins(_pin((nine,)), assignments=assignments)

    assert pin_shortfalls(snapshot, CandidateSchedule((_lesson(1, 1, nine),), _unplaced())) == ()
    assert is_pinned(snapshot, booked_intervals((_lesson(1, 1, nine),)), 1, nine)
    blocked = replace(snapshot, class_blocked_dates={11: frozenset({MONDAY})})
    assert open_pins(blocked) == ()


def _short_day_week():
    (nine,) = _hours(MONDAY, NINE)
    hours = {"class_hours": ClassHourRules(short_day=ShortDay(180, 120, 180))}
    later = _hours(NEXT_MONDAY, NINE, TEN, ELEVEN)
    assignments = (_assignment(minutes=240),)
    lessons = [_lesson(i, 1, row) for i, row in enumerate((nine, *later), start=1)]
    candidate = CandidateSchedule(
        tuple(
            replace(row, slices=(replace(row.slices[0], offset_minutes=60 * index),))
            for index, row in enumerate(lessons)
        )
    )
    pinned = _with_pins(_pin((nine,)), assignments=assignments, rules=hours)
    free = _with_pins(assignments=assignments, rules=hours)

    periods = (nine, *later)
    return pinned, free, candidate, periods


def test_a_short_day_is_accepted_only_with_a_pinned_lesson() -> None:
    """Decision W10 (c)."""
    pinned, free, candidate, _ = _short_day_week()
    nine = candidate.lessons[0].period

    assert accepted_short_days(pinned, candidate) == [(10, nine.school_date, 60)]
    assert validate_candidate(pinned, candidate).valid
    refused = validate_candidate(free, candidate)
    assert [row.code for row in refused.violations] == [ValidationViolationCode.SHORT_DAY]


# ------------------------------------------------------------------ resolution


def _rule(subject=None, *, start=NINE, end=TWELVE, lessons=None, **when) -> SchoolRule:
    targets = [RuleTarget(TargetKind.TEACHER, 201), RuleTarget(TargetKind.CLASS, 10)]
    if subject:
        targets.append(RuleTarget(TargetKind.SUBJECT, subject))
    return SchoolRule(
        RuleKind.FIXED_LESSON,
        tuple(targets),
        len(targets),
        start_time=start,
        end_time=end,
        params={} if lessons is None else {"lessons": lessons},
        id=7,
        **{"weekdays": (0,), **when},
    )


def _resolve(rule, assignments, periods, *, grids=None, precedences=()):
    by_date = {}
    for period in periods:
        by_date.setdefault(period.school_date, []).append(period)
    scope = RuleScope(
        timezone_name=TZ,
        dates=tuple(sorted(by_date)),
        assignments=assignments,
        building_on=lambda class_id, day: None,
        has_buildings=bool(grids),
        periods_by_date=by_date,
        grid_building_on=lambda class_id, day: (grids or {}).get(class_id),
        precedences=precedences,
    )
    rules = translate_rules((rule,), scope).school_rules
    return rules.pins if rules else ()


def test_every_slot_inside_the_window_is_asked_on_each_day_in_force() -> None:
    periods = (
        *_hours(MONDAY, NINE, TEN, ELEVEN, time(12)),
        *_hours(TUESDAY, NINE),
        *_hours(NEXT_MONDAY, NINE),
    )

    pins = _resolve(_rule(), (_assignment(),), periods)

    assert [(row.periods[0].school_date, len(row.periods), row.lessons) for row in pins] == [
        (MONDAY, 3, 3),
        (NEXT_MONDAY, 1, 1),
    ]
    (first, _second) = _resolve(_rule(lessons=2), (_assignment(),), periods)
    assert (len(first.periods), first.lessons) == (3, 2)
    assert first.rule_id == 7


def test_a_window_without_a_slot_is_a_pin_nothing_can_place() -> None:
    (pin,) = _resolve(
        _rule(start=time(9, 30), end=time(10, 30), lessons=3),
        (_assignment(),),
        _hours(MONDAY, NINE, TEN),
    )

    assert pin.lessons == 1
    assert [(row.start_local, row.end_local) for row in pin.periods] == [
        (time(9, 30), time(10, 30))
    ]


def test_a_rule_for_every_day_skips_the_days_without_a_slot() -> None:
    periods = (*_hours(MONDAY, NINE, time(11)), *_hours(TUESDAY, NINE))
    eleven = _rule(start=time(11), end=TWELVE, weekdays=())

    (pin,) = _resolve(eleven, (_assignment(),), periods)
    named = _resolve(replace(eleven, weekdays=(0, 1)), (_assignment(),), periods)
    nowhere = _resolve(eleven, (_assignment(),), _hours(MONDAY, NINE))

    assert pin.periods == _hours(MONDAY, time(11))
    assert [row.periods[0].school_date for row in named] == [MONDAY, TUESDAY]
    assert len(nowhere) == 1


def test_the_pin_uses_the_slots_of_the_class_building() -> None:
    _snapshot_, periods = _marked_only_school()
    assignments = (_assignment(3, class_ids=(10,), teacher_id=201),)

    pins = _resolve(
        _rule(start=time(8), end=time(10, 30)), assignments, periods, grids={10: 1, 11: 2}
    )

    assert {(row.building_id, row.start_local) for row in pins[0].periods} == {(1, NINE)}
    other = _resolve(
        _rule(start=time(8), end=time(10, 30)), assignments, periods, grids={10: 2, 11: 1}
    )
    assert {(row.building_id, row.start_local) for row in other[0].periods} == {
        (2, time(8, 30)),
        (2, time(9, 30)),
    }


def test_the_assignments_of_the_teacher_class_and_subject_are_alternatives() -> None:
    assignments = (
        _assignment(1, subject_id=101),
        _assignment(2, subject_id=101),
        _assignment(3, subject_id=102),
        _assignment(4, class_ids=(10, 11), subject_id=101),
        _assignment(5, class_ids=(11,), subject_id=101),
        _assignment(6, teacher_id=999, subject_id=101),
    )
    periods = _hours(MONDAY, NINE)

    (any_subject,) = _resolve(_rule(), assignments, periods)
    assert any_subject.assignment_ids == (1, 2, 3, 4)
    (subject,) = _resolve(_rule(101), assignments, periods)
    assert subject.assignment_ids == (1, 2, 4)
    # A unit that must finish before another comes first.
    (ordered,) = _resolve(_rule(101), assignments, periods, precedences=((4, 1),))
    assert ordered.assignment_ids == (2, 4, 1)
    # No assignment matches: the pin stays, to be reported as not met.
    (orphan,) = _resolve(_rule(103), assignments, periods)
    assert orphan.assignment_ids == ()


def test_a_reader_without_periods_gets_no_pins() -> None:
    scope = RuleScope(
        timezone_name=TZ,
        dates=(MONDAY,),
        assignments=(_assignment(),),
        building_on=lambda class_id, day: None,
        has_buildings=False,
    )

    assert translate_rules((_rule(),), scope).school_rules is None


# ------------------------------------------------------------------ rule form


def test_the_rule_reads_as_a_sentence() -> None:
    names = {
        (TargetKind.TEACHER, 201): "Ana Silva",
        (TargetKind.CLASS, 10): "10.º A",
        (TargetKind.SUBJECT, 101): "Matemática",
    }

    assert rule_sentence(_rule(101, start=TEN, end=TWELVE), names) == (
        "A turma 10.º A tem Matemática com Ana Silva às segundas-feiras, das 10:00 às 12:00"
    )
    assert rule_sentence(_rule(lessons=2, end=time(13, 30)), names) == (
        "A turma 10.º A tem aula com Ana Silva às segundas-feiras, 2 tempos entre as 09:00 e as 13:30"
    )


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"start_time": None, "end_time": None}, "TIME_RANGE_INVALID"),
        ({"params": {"lessons": 0}}, "PARAM_INVALID"),
        ({"params": {"lessons": 13}}, "PARAM_INVALID"),
        ({"params": {"lessons": True}}, "PARAM_INVALID"),
        ({"targets": (RuleTarget(TargetKind.CLASS, 10),), "target_count": 1}, "TARGET_REQUIRED"),
        (
            {
                "targets": (
                    RuleTarget(TargetKind.TEACHER, 201),
                    RuleTarget(TargetKind.CLASS, 10),
                    RuleTarget(TargetKind.CLASS, 11),
                ),
                "target_count": 3,
            },
            "TARGET_TOO_MANY",
        ),
    ],
)
def test_the_rule_form_is_checked(changes, code) -> None:
    validate_rule(_rule(101, lessons=12))
    with pytest.raises(SchoolRuleError) as error:
        validate_rule(replace(_rule(101), **changes))

    assert error.value.code == code


# ------------------------------------------------------------------ constructors

WEIGHTS = (None, PriorityWeights(dict(DEFAULT_LEVELS)))
WEEK = tuple(ORIGIN + timedelta(days=number) for number in (0, 1, 2, 3, 4))


def _days(weeks):
    return tuple(day + timedelta(weeks=number) for number in range(weeks) for day in WEEK)


def _calendar(weeks=2, starts=(NINE, TEN, ELEVEN, TWELVE)):
    return tuple(period for day in _days(weeks) for period in _hours(day, *starts))


def _school(*pins, assignments=None, weeks=2, periods=None, rules=None, **changes):
    assignments = assignments or (_assignment(minutes=480),)
    periods = periods or _calendar(weeks)
    end = max(row.school_date for row in periods)
    rule_set = SchoolRuleSet.of((), pins=pins, **(rules or {}))
    snapshot = _snapshot(
        assignments,
        slots=_slots(*periods),
        school_rules=rule_set,
        preferred_end_date=end,
        hard_end_date=end,
        **changes,
    )
    return snapshot, periods


def _generation(snapshot, periods, weights=None):
    candidate = construct_schedule(
        snapshot, periods, weights=weights, allow_partial=True, deadline=monotonic() + 60
    )
    return _valid(snapshot, candidate)


def _update(snapshot, periods, weights=None):
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    candidate = construct_recovery(
        updated, periods, weights=weights, allow_partial=True, deadline=monotonic() + 60
    )
    return _valid(updated, candidate)


def _valid(snapshot, candidate):
    assert candidate is not None
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return candidate


ROUTES = pytest.mark.parametrize("build", [_generation, _update], ids=["generation", "update"])
BOTH = pytest.mark.parametrize("weights", WEIGHTS, ids=["plain", "weighted"])


def _at(candidate, day, *assignment_ids):
    return sorted(
        row.period.start_local
        for row in candidate.lessons
        if row.period.school_date == day
        and (not assignment_ids or row.assignment_id in assignment_ids)
    )


def _minutes(candidate):
    return sum(row.credit_minutes for row in candidate.lessons)


def _missing(snapshot, candidate):
    return sum(minutes for _, minutes in pin_shortfalls(snapshot, candidate))


@ROUTES
@BOTH
def test_the_lesson_is_in_the_window_and_no_hour_is_lost(build, weights) -> None:
    day = ORIGIN + timedelta(days=10)
    snapshot, periods = _school(_pin(_hours(day, TWELVE)))
    plain, _ = _school()

    candidate = build(snapshot, periods, weights)

    assert _at(candidate, day).count(TWELVE) == 1
    assert _minutes(candidate) == _minutes(build(plain, periods, weights)) == 480
    assert _missing(snapshot, candidate) == 0


@ROUTES
@BOTH
def test_so_many_lessons_of_a_window_and_every_slot(build, weights) -> None:
    day, other = WEEK[1], WEEK[3]
    window = (TEN, ELEVEN, TWELVE)
    snapshot, periods = _school(
        _pin(_hours(day, *window), lessons=2), _pin(_hours(other, *window), rule_id=8)
    )

    candidate = build(snapshot, periods, weights)

    assert _at(candidate, day)[-2:] == [TEN, ELEVEN]
    assert set(window) <= set(_at(candidate, other))
    assert _missing(snapshot, candidate) == 0


@ROUTES
@BOTH
def test_what_fits_is_placed_and_the_rest_is_reported(build, weights) -> None:
    """F4-R35: an unavailable teacher, more hours than the balance, a window without slot."""
    closed = Unavailability(UnavailableResource.TEACHER, 201, _hours(WEEK[0], TEN)[0])
    gone = _pin(_hours(WEEK[0], NINE, TEN), rule_id=1)
    slotless = _pin((_period(WEEK[1], time(9, 30), time(10, 30)),), rule_id=2)
    too_long = _pin(_hours(WEEK[2], NINE, TEN, ELEVEN), rule_id=3)
    snapshot, periods = _school(
        gone, slotless, too_long, assignments=(_assignment(minutes=180),), unavailable=(closed,)
    )

    candidate = build(snapshot, periods, weights)

    assert _minutes(candidate) == 180
    assert {row.rule_id: row.missing_minutes for row in rule_shortfalls(snapshot, candidate)} == {
        1: 60,
        2: 60,
        3: 60,
    }


@ROUTES
@BOTH
def test_a_pinned_lesson_counts_against_the_simultaneous_limit(build, weights) -> None:
    day = WEEK[2]
    limit = SimultaneousLimit((1, 2), _days(2), 1, rule_id=4, sentence="No máximo uma")
    assignments = (
        _assignment(1, minutes=960),
        _assignment(2, class_ids=(11,), teacher_id=202, room_ids=frozenset({302}), minutes=960),
    )
    snapshot, periods = _school(
        _pin(_hours(day, NINE), 1),
        _pin(_hours(day, NINE), 2, rule_id=8),
        assignments=assignments,
        rules={"simultaneous_limits": (limit,)},
    )

    candidate = build(snapshot, periods, weights)

    assert _minutes(candidate) == 1920
    assert _missing(snapshot, candidate) == 60
    assert _at(candidate, day).count(NINE) == 1


@ROUTES
@BOTH
def test_a_pin_of_one_class_pins_the_joint_lesson(build, weights) -> None:
    day = WEEK[4]
    joint = _assignment(1, class_ids=(10, 11), minutes=120)
    other = _assignment(2, class_ids=(11,), teacher_id=202, room_ids=frozenset({302}), minutes=240)
    snapshot, periods = _school(_pin(_hours(day, TWELVE), 1), assignments=(joint, other))

    candidate = build(snapshot, periods, weights)

    assert _at(candidate, day, 1) == [TWELVE]
    assert _minutes(candidate) == 360


@ROUTES
@BOTH
def test_modules_stay_in_date_order_and_a_hold_is_kept(build, weights) -> None:
    late = ORIGIN + timedelta(days=11)
    assignment = replace(
        _assignment(), modules=(ModuleRequirement(1, 1, 180), ModuleRequirement(2, 2, 180))
    )
    held_until = ORIGIN + timedelta(days=7)
    closed = tuple(row for row in _days(2) if row < held_until)
    hold = ModuleHold(1, 2, closed, rule_id=5, sentence="Depois")
    snapshot, periods = _school(
        _pin(_hours(late, TWELVE)), assignments=(assignment,), rules={"module_holds": (hold,)}
    )

    candidate = build(snapshot, periods, weights)

    ordered = sorted(candidate.lessons, key=lambda row: row.period.start_utc)
    modules = [part.module_id for row in ordered for part in row.slices]
    assert modules == sorted(modules) and len(modules) == 6
    assert all(
        part.module_id == 1 or row.period.school_date >= held_until
        for row in ordered
        for part in row.slices
    )
    assert TWELVE in _at(candidate, late)


@ROUTES
@BOTH
def test_the_balance_is_reserved_for_a_late_request(build, weights) -> None:
    mondays = [ORIGIN + timedelta(weeks=number) for number in (6, 7)]
    snapshot, periods = _school(
        *(_pin(_hours(day, NINE), rule_id=day.day) for day in mondays),
        assignments=(_assignment(minutes=240),),
        weeks=8,
    )

    candidate = build(snapshot, periods, weights)

    assert _minutes(candidate) == 240
    assert _missing(snapshot, candidate) == 0


@ROUTES
@BOTH
def test_the_first_assignment_with_hours_teaches_the_pin(build, weights) -> None:
    assignments = (_assignment(1, minutes=60), _assignment(2, module_id=2, minutes=180))
    snapshot, periods = _school(
        *(_pin(_hours(WEEK[number], TWELVE), 1, 2, rule_id=number) for number in (0, 1)),
        assignments=assignments,
    )

    candidate = build(snapshot, periods, weights)

    assert _at(candidate, WEEK[0], 1) == [TWELVE]
    assert TWELVE in _at(candidate, WEEK[1], 2)
    assert _missing(snapshot, candidate) == 0


def test_the_pin_takes_a_slot_of_the_class_building() -> None:
    marked, periods = _marked_only_school()
    pin_periods = tuple(
        row
        for row in periods
        if row.school_date == periods[-1].school_date and row.building_id == 1
    )[-1:]
    assignment = next(row for row in marked.assignments if row.class_ids == (10,))
    pin = _pin(pin_periods, assignment.assignment_id)
    snapshot = replace(marked, school_rules=SchoolRuleSet.of((), pins=(pin,)))

    for build in (_generation, _update):
        candidate = build(snapshot, periods, PriorityWeights(dict(DEFAULT_LEVELS)))
        assert _missing(snapshot, candidate) == 0


@ROUTES
@BOTH
def test_a_presence_minimum_is_completed_around_a_pinned_lesson(build, weights) -> None:
    day = WEEK[2]
    snapshot, periods = _school(
        _pin(_hours(day, ELEVEN)),
        assignments=(_assignment(minutes=960),),
        teacher_presence=(TeacherPresenceRule(201, True, 120, 60),),
    )

    candidate = build(snapshot, periods, weights)

    assert ELEVEN in _at(candidate, day) and len(_at(candidate, day)) >= 2
    assert _missing(snapshot, candidate) == 0


@ROUTES
def test_a_pin_never_adds_a_second_gap_hour_to_a_class_day(build) -> None:
    day = WEEK[2]
    snapshot, periods = _school(
        _pin(_hours(day, NINE), rule_id=1),
        _pin(_hours(day, TWELVE), rule_id=2),
        assignments=(_assignment(minutes=120),),
    )

    candidate = build(snapshot, periods, PriorityWeights(dict(DEFAULT_LEVELS)))

    assert _at(candidate, day) in ([NINE], [TWELVE])
    assert _missing(snapshot, candidate) == 60


def test_an_update_moves_the_lesson_in_the_way_and_keeps_the_pinned_one() -> None:
    (nine,) = _hours(WEEK[1], NINE)
    (pinned_at,) = _hours(WEEK[3], TEN)
    assignments = (
        _assignment(1, minutes=120),
        _assignment(2, teacher_id=202, subject_id=102, module_id=2, minutes=120),
    )
    published = (
        _lesson(1, 1, pinned_at),
        _lesson(2, 2, nine, module_id=2),
    )
    snapshot, periods = _school(
        _pin((pinned_at,), 1),
        _pin((nine,), 1, rule_id=8),
        assignments=assignments,
        baseline_lessons=published,
    )

    candidate = _update(snapshot, periods, PriorityWeights(dict(DEFAULT_LEVELS)))

    assert _at(candidate, WEEK[1], 1) == [NINE]
    assert NINE not in _at(candidate, WEEK[1], 2)
    kept = next(row for row in candidate.lessons if row.period == pinned_at)
    assert (kept.assignment_id, kept.source_lesson_id) == (1, 1)
    assert _missing(snapshot, candidate) == 0


def test_an_update_neither_places_nor_judges_a_past_or_frozen_day() -> None:
    now = datetime(2026, 9, 22, 14, tzinfo=UTC)
    snapshot, periods = _school(
        _pin(_hours(WEEK[0], NINE)),
        _pin(_hours(WEEK[2], NINE), rule_id=8),
        assignments=(_assignment(minutes=120),),
        now_utc=now,
        protected_dates=frozenset({WEEK[2]}),
    )
    usable = tuple(row for row in periods if row.school_date > WEEK[2])

    candidate = _update(snapshot, usable)

    assert _missing(snapshot, candidate) == 0
    assert not _at(candidate, WEEK[0]) and not _at(candidate, WEEK[2])


# Recorded from commit 3d7dba4b, before pins existed.
_DIGEST_WITHOUT_PINS = "469351193f6a39fbb1e14c2ad2a6355a6c3a30003e6f7b39c225d432d4e9055e"


@ROUTES
def test_a_school_without_pins_builds_the_same_candidate(build) -> None:
    """F4-R42."""
    plain, periods = _school()

    for snapshot in (plain, replace(plain, school_rules=SchoolRuleSet())):
        candidate = build(snapshot, periods, PriorityWeights(dict(DEFAULT_LEVELS)))
        assert candidate_digest(candidate) == _DIGEST_WITHOUT_PINS


# ------------------------------------------------------------------ the day and every hour


def _complete(snapshot, periods, weights, build, partial):
    if build is _update:
        snapshot = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    construct = construct_recovery if build is _update else construct_schedule
    return _valid(
        snapshot,
        construct(
            snapshot, periods, weights=weights, allow_partial=partial, deadline=monotonic() + 60
        ),
    )


PARTIAL = pytest.mark.parametrize("partial", [True, False], ids=["partial", "complete"])


@ROUTES
@BOTH
@PARTIAL
def test_a_late_pin_does_not_empty_the_morning(build, weights, partial) -> None:
    starts = tuple(time(hour) for hour in range(9, 15))
    periods = _hours(MONDAY, *starts)
    snapshot, _ = _school(
        _pin(_hours(MONDAY, time(14))), assignments=(_assignment(minutes=360),), periods=periods
    )

    candidate = _complete(snapshot, periods, weights, build, partial)

    assert _minutes(candidate) == 360
    assert _missing(snapshot, candidate) == 0


@ROUTES
@BOTH
@PARTIAL
def test_late_pins_on_two_days_keep_every_hour(build, weights, partial) -> None:
    starts = tuple(time(hour) for hour in (9, 10, 11, 13, 14, 15))
    periods = (*_hours(MONDAY, *starts), *_hours(TUESDAY, *starts))
    snapshot, _ = _school(
        _pin(_hours(MONDAY, time(15))),
        _pin(_hours(TUESDAY, time(15)), rule_id=8),
        assignments=(_assignment(minutes=720),),
        periods=periods,
    )

    candidate = _complete(snapshot, periods, weights, build, partial)

    assert _minutes(candidate) == 720
    assert _missing(snapshot, candidate) == 0


_SIX = (NINE, TEN, ELEVEN, TWELVE, time(14), time(15))


def _random_school(seed):
    """Two weeks, three assignments of two teachers and two classes, up to four pins."""
    chance = random.Random(seed)
    assignments = tuple(
        _assignment(
            number + 1,
            class_ids=chance.choice([(10,), (11,), (10, 11)]),
            teacher_id=200 + chance.choice([1, 2]),
            module_id=number + 1,
            subject_id=100 + number,
            room_ids=frozenset({301, 302}),
            minutes=60 * chance.randint(1, 8),
        )
        for number in range(3)
    )
    periods = _calendar(2, _SIX)
    pins = []
    for number in range(chance.randint(1, 4)):
        day = chance.choice(periods).school_date
        first = chance.randrange(len(_SIX))
        last = chance.randint(first + 1, len(_SIX))
        pins.append(
            _pin(
                _hours(day, *_SIX[first:last]),
                chance.randint(1, 3),
                lessons=chance.randint(1, last - first),
                rule_id=number + 1,
            )
        )
    hours = ClassHourRules(
        max_day_minutes=chance.choice([180, 300]),
        short_day=chance.choice([None, ShortDay(180, 120, 180)]),
    )
    presence = chance.choice([(), (TeacherPresenceRule(201, True, 120, 60),)])
    school = dict(
        assignments=assignments,
        periods=periods,
        rules={"class_hours": hours},
        teacher_presence=presence,
    )
    plain, _ = _school(**school)
    pinned, _ = _school(*pins, **school)
    return plain, pinned, periods


def _gap_hour_days(snapshot, candidate):
    """Class days with more than the one tolerated gap hour."""
    slots = tuple(GridSlot(0, start, time(start.hour + 1)) for start in _SIX)
    days = {}
    for lesson in candidate.lessons:
        for class_id in snapshot.assignment_for(lesson.assignment_id).class_ids:
            days.setdefault((class_id, lesson.period.school_date), []).append(
                (lesson.period.start_local.hour * 60, lesson.period.end_local.hour * 60)
            )
    return {
        key
        for key, rows in days.items()
        if class_day_excess_minutes(_gap_minutes(rows, slots, None))
    }


# Schools of seeds 0 to 399 that lost hours to their pins, and six that fit from the start.
# The seeds left out trade an hour for at least as much pinned time (``_better``).
_SEEDS = (0, 1, 2, 3, 4, 5, 6, 18, 35, 82, 177, 223, 257, 258, 267, 270, 317, 350, 383, 397)


@ROUTES
@BOTH
@pytest.mark.parametrize("seed", _SEEDS)
def test_random_pins_cost_no_hour(build, weights, seed) -> None:
    plain, pinned, periods = _random_school(seed)

    without = build(plain, periods, weights)
    candidate = build(pinned, periods, weights)

    assert _minutes(candidate) >= _minutes(without)
    if weights is not None:
        assert _gap_hour_days(pinned, candidate) <= _gap_hour_days(plain, without)


def test_the_last_attempt_is_the_school_without_orders_and_pins() -> None:
    nine, ten = _hours(MONDAY, NINE, TEN)
    snapshot = _with_pins(_pin((nine,)), assignments=(_assignment(minutes=60),))
    order = ClassOrder(1, (1,), (MONDAY,))
    rules = replace(snapshot.school_rules, class_orders=(order,))
    tried = []

    def build(school, book_ahead) -> CandidateSchedule:
        kept = school.school_rules
        tried.append((bool(kept.class_orders), bool(kept.pins), book_ahead))
        return CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 60),))

    keep_every_hour(replace(snapshot, school_rules=rules), (nine, ten), build, lambda: False)

    assert tried == [
        (True, True, True),
        (False, True, True),
        (True, True, False),
        (False, False, False),
    ]


def test_the_better_plan_leaves_out_less() -> None:
    """Unplaced and missing pinned minutes count alike; a tie keeps the pins."""
    nine, ten = _hours(MONDAY, NINE, TEN)
    snapshot = _with_pins(_pin((nine,)), assignments=(_assignment(minutes=240),))
    pinned, elsewhere = (CandidateSchedule((_lesson(1, 1, when),)) for when in (nine, ten))

    def leaving(plan, minutes):
        return replace(plan, unplaced=(UnplacedModule(1, 1, minutes),) if minutes else ())

    assert _better(snapshot, leaving(pinned, 180), elsewhere) == elsewhere
    assert _better(snapshot, elsewhere, leaving(pinned, 60)) == leaving(pinned, 60)
    assert _better(snapshot, leaving(elsewhere, 0), None) == elsewhere


@pytest.mark.parametrize("weights", WEIGHTS, ids=["plain", "weighted"])
@ROUTES
def test_a_pin_keeps_the_class_lunch_turn(build, weights) -> None:
    """A lesson booked before an already booked one is judged on the whole day."""
    periods = _hours(MONDAY, *(time(hour) for hour in range(9, 17)))
    turns = ((None, ((720, 780), (780, 840))),)
    assignments = (
        _assignment(1, class_ids=(11,), minutes=60, room_ids=frozenset({302})),
        _assignment(2, module_id=2, minutes=60),
        _assignment(3, teacher_id=202, module_id=3, minutes=60),
    )
    snapshot, _ = _school(
        _pin(_hours(MONDAY, NINE), 1, rule_id=1),
        _pin(_hours(MONDAY, time(16)), 2, rule_id=2),
        _pin(_hours(MONDAY, TEN), 3, rule_id=3),
        assignments=assignments,
        periods=periods,
        rules={"class_hours": ClassHourRules(lunch_turns=turns)},
    )

    candidate = build(snapshot, periods, weights)

    assert _minutes(candidate) == 180
    assert NINE in _at(candidate, MONDAY, 1)


def test_the_repair_releases_a_pinned_lesson_when_only_pins_break_the_day() -> None:
    periods = _hours(MONDAY, *(time(hour) for hour in range(9, 17)))
    turns = ((None, ((720, 780), (780, 840))),)
    assignments = (
        _assignment(1, minutes=60),
        _assignment(2, teacher_id=202, module_id=2, minutes=60),
    )
    snapshot, _ = _school(
        _pin(_hours(MONDAY, TEN), 1, rule_id=1),
        _pin(_hours(MONDAY, time(16)), 2, rule_id=2),
        assignments=assignments,
        periods=periods,
        rules={"class_hours": ClassHourRules(lunch_turns=turns)},
    )
    broken = CandidateSchedule(
        (
            _lesson(1, 1, periods[1]),
            _lesson(2, 2, periods[-1], module_id=2),
        )
    )

    repaired = repair_class_days(snapshot, periods, broken, may_leave_unplaced=True)

    assert validate_candidate(snapshot, repaired).valid
    assert repaired.lessons


@BOTH
def test_an_update_completes_the_presence_of_a_pinned_lesson(weights) -> None:
    assignments = (
        _assignment(1, minutes=240),
        _assignment(2, teacher_id=202, subject_id=102, module_id=2, minutes=240),
    )
    ten, eleven = _hours(MONDAY, TEN, ELEVEN)
    snapshot, periods = _school(
        _pin((eleven,), 1),
        assignments=assignments,
        baseline_lessons=(_lesson(1, 2, eleven, module_id=2), _lesson(2, 2, ten, module_id=2)),
        teacher_presence=(TeacherPresenceRule(201, True, 120, 60),),
    )

    candidate = _update(snapshot, periods, weights)

    assert ELEVEN in _at(candidate, MONDAY, 1)
    assert _missing(snapshot, candidate) == 0


@BOTH
def test_an_update_keeps_the_published_lesson_that_already_gives_the_pin(weights) -> None:
    published = (
        _lesson(1, 1, _hours(MONDAY, TWELVE)[0]),
        _lesson(2, 1, _hours(TUESDAY, NINE)[0]),
    )
    snapshot, periods = _school(
        _pin(_hours(MONDAY, NINE, TEN, ELEVEN, TWELVE), lessons=1),
        assignments=(_assignment(minutes=120),),
        baseline_lessons=published,
    )

    candidate = _update(snapshot, periods, weights)

    assert [(row.period, row.source_lesson_id) for row in candidate.lessons] == [
        (published[0].period, 1),
        (published[1].period, 2),
    ]


@BOTH
def test_an_update_keeps_the_published_alternative_of_a_pin(weights) -> None:
    assignments = (_assignment(1, minutes=120), _assignment(2, module_id=2, minutes=120))
    (twelve,) = _hours(MONDAY, TWELVE)
    published = (_lesson(1, 2, twelve, module_id=2),)
    snapshot, periods = _school(
        _pin((twelve,), 1, 2), assignments=assignments, baseline_lessons=published
    )

    candidate = _update(snapshot, periods, weights)

    assert TWELVE in _at(candidate, MONDAY, 2)


# ------------------------------------------------------------------ models


def _placement(snapshot, periods, weights=None):
    outcome = solve_placement(snapshot, periods, time_limit_seconds=30.0)
    return _valid(snapshot, outcome.candidate)


@pytest.mark.parametrize(
    "build", [_generation, _update, _placement], ids=["generation", "update", "placement"]
)
def test_every_engine_gives_the_same_answer_about_the_pins(build) -> None:
    """One pin that fits and one that the teacher cannot take."""
    closed = Unavailability(UnavailableResource.TEACHER, 201, _hours(WEEK[3], TEN)[0])
    snapshot, periods = _school(
        _pin(_hours(WEEK[2], TWELVE), rule_id=1),
        _pin(_hours(WEEK[3], TEN), rule_id=2),
        assignments=(_assignment(minutes=1920),),
        unavailable=(closed,),
    )

    candidate = build(snapshot, periods)

    assert _at(candidate, WEEK[2]).count(TWELVE) == 1
    assert {pin.rule_id: minutes for pin, minutes in pin_shortfalls(snapshot, candidate)} == {2: 60}


def test_the_week_quotas_leave_room_for_a_late_pin() -> None:
    day = WEEK[1] + timedelta(weeks=5)
    snapshot, periods = _school(
        _pin(_hours(day, TEN)), assignments=(_assignment(minutes=120),), weeks=6
    )

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
    placed = solve_placement(
        snapshot, periods, distribution=plan.distribution, time_limit_seconds=30.0
    )

    late = week_index(snapshot.origin, _hours(day, TEN)[0])
    assert any(week == late for _, week, _ in plan.distribution.counts)
    assert _missing(snapshot, _valid(snapshot, placed.candidate)) == 0


def test_an_impossible_pin_never_makes_the_quotas_infeasible() -> None:
    closed = Unavailability(UnavailableResource.TEACHER, 201, _hours(WEEK[1], TEN)[0])
    snapshot, periods = _school(
        _pin(_hours(WEEK[1], TEN)),
        _pin(_hours(WEEK[2], NINE, TEN, ELEVEN), rule_id=8),
        assignments=(_assignment(minutes=60),),
        unavailable=(closed,),
    )

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)

    assert plan.status == "FEASIBLE"
    assert sum(plan.distribution.counts.values()) == 1


def test_the_repair_leaves_a_short_day_of_a_pinned_lesson_alone() -> None:
    pinned, _, candidate, periods = _short_day_week()

    assert repair_class_days(pinned, periods, candidate) is candidate


def test_a_short_day_is_excused_only_by_a_lesson_still_pinned() -> None:
    """W10 (c): of two lessons where one is asked, neither is pinned."""
    nine, ten = _hours(MONDAY, NINE, TEN)
    hours = {"class_hours": ClassHourRules(short_day=ShortDay(180, 120, 180))}
    later = _hours(NEXT_MONDAY, NINE, TEN, ELEVEN)
    candidate = CandidateSchedule(
        tuple(
            replace(row, slices=(replace(row.slices[0], offset_minutes=60 * index),))
            for index, row in enumerate(
                _lesson(number, 1, period) for number, period in enumerate((nine, ten, *later), 1)
            )
        )
    )

    for lessons, accepted in ((1, False), (2, True)):
        snapshot = _with_pins(
            _pin((nine, ten), lessons=lessons),
            assignments=(_assignment(minutes=300),),
            rules=hours,
        )
        assert validate_candidate(snapshot, candidate).valid is accepted


def test_compaction_moves_a_lesson_the_pin_does_not_need() -> None:
    school, candidate = tdes_day()
    periods = tuple(window(hour) for hour in (9, 11, 14, 15))
    spare = replace(
        school, school_rules=SchoolRuleSet.of((), pins=(_pin(periods, 1, 2, 3, lessons=1),))
    )

    assert times_by_lesson(compact_class_days(spare, candidate, weights()))[1] == 11


@pytest.mark.parametrize("class_ids", [(1,), (1, 2)], ids=["one class", "joint"])
def test_compaction_never_moves_a_pinned_lesson(class_ids) -> None:
    school, candidate = tdes_day()
    if len(class_ids) > 1:
        joint = replace(school.assignments[0], class_ids=class_ids)
        school = replace(school, assignments=(joint, *school.assignments[1:]))
        candidate = CandidateSchedule(
            (replace(candidate.lessons[0], class_ids=class_ids), *candidate.lessons[1:])
        )
    pin = _pin((window(9),), 1)
    ruled = replace(school, school_rules=SchoolRuleSet.of((), pins=(pin,)))

    assert times_by_lesson(compact_class_days(school, candidate, weights()))[1] == 11
    assert times_by_lesson(compact_class_days(ruled, candidate, weights()))[1] == 9
