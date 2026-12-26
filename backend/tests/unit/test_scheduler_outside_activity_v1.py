"""Activity outside the school (Phase 4 S20): a fixed-time lesson with a place."""

from __future__ import annotations

from dataclasses import replace
from datetime import time, timedelta
from functools import partial
from random import Random
from time import monotonic

import pytest

from app.scheduler.domain.candidate import (
    CandidateSchedule,
    HomeRoom,
    LunchRule,
    PlanningSnapshot,
    SchedulingStrategy,
    UnplacedModule,
    rooms_in_shared_use,
    shared_rooms,
)
from app.scheduler.domain.candidate_validation import (
    VALIDATOR_VERSION,
    day_rule_breaches,
    validate_candidate,
)
from app.scheduler.domain.capacity import (
    available_rooms,
    period_in_building,
    room_free,
    rooms_for,
)
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.diagnostics import DiagnosisCode, unplaced_cause_map
from app.scheduler.domain.home_rooms import avoidable_room_changes
from app.scheduler.domain.pins import open_pins, pin_shortfalls
from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
from app.scheduler.domain.rule_primitives import ClassHourRules, Pin, SchoolRuleSet
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleTarget,
    SchoolRule,
    SchoolRuleError,
    TargetKind,
    rule_sentence,
    validate_rule,
)
from app.scheduler.domain.serialization import (
    candidate_digest,
    snapshot_from_dict,
    snapshot_to_dict,
)
from app.scheduler.domain.substitution import (
    LessonFact,
    RoomFact,
    SubjectFact,
    SubstituteWeekFacts,
)
from app.scheduler.domain.travel import class_may_attend
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.class_day_repair import _Repair, _Shapes
from app.scheduler.infrastructure.construction_support import keep_every_hour
from app.scheduler.infrastructure.constructive import (
    _flow_selection,
    _greedy_period_selection,
    _select_period,
    construct_schedule,
)
from app.scheduler.infrastructure.occurrences import _substitute_room
from app.scheduler.infrastructure.placement_model import solve_placement
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.room_assignment import assign_rooms_by_period
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from tests.unit.test_scheduler_buildings_construction_v1 import (
    MONDAY,
    TZ,
    _assignment,
    _lesson,
    _period,
    _slots,
    _snapshot,
)

PLACE = 3
PLACE_ROOM = 303
OTHER_ROOM = 309
NINE, TEN = time(9), time(10)
# Lessons of the class building: the activity ends at 12:25, the next slot is at 12:30.
HOURS = ((time(10, 30), time(11, 25)), (time(11, 30), time(12, 25)))
AFTER = ((time(12, 30), time(13, 25)), (time(13, 30), time(14, 25)))


def _day_periods(day=MONDAY, building=1):
    return tuple(_period(day, start, end, building_id=building) for start, end in (*HOURS, *AFTER))


def _outside(assignment_id=1, **changes):
    """Classes 10 and 11 live in building 1; the place has no grid and one room."""
    values = {
        "class_building_ids": {10: 1, 11: 1},
        "room_building": {301: 1, 302: 1, PLACE_ROOM: PLACE},
        "building_grid": {1: 1},
    }
    values.update(changes)
    return values


def _pin(periods, *assignment_ids, rooms=(PLACE_ROOM,), lessons=None) -> Pin:
    return Pin(
        assignment_ids or (1,),
        tuple(periods),
        len(periods) if lessons is None else lessons,
        7,
        "Pedido",
        room_ids=rooms,
    )


def _two_classes():
    return (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), minutes=110),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=202,
            room_ids=frozenset({302}),
            subject_id=102,
            module_id=2,
            minutes=55,
        ),
    )


def _school(*pins, assignments=None, periods=None, **changes) -> PlanningSnapshot:
    periods = periods or _day_periods()
    values = _outside()
    if pins:
        values["school_rules"] = SchoolRuleSet.of((), pins=pins)
        values["shared_room_ids"] = frozenset({PLACE_ROOM})
    values.update(changes)
    return _snapshot(assignments or _two_classes(), slots=_slots(*periods), **values)


def _codes(snapshot, lessons):
    """Violations of the proposal that declares the hours it leaves out."""
    left = []
    for assignment in snapshot.assignments:
        (module,) = assignment.modules
        minutes = module.required_minutes - sum(
            row.credit_minutes for row in lessons if row.assignment_id == assignment.assignment_id
        )
        if minutes > 0:
            left.append(UnplacedModule(assignment.assignment_id, module.module_id, minutes))
    report = validate_candidate(snapshot, CandidateSchedule(tuple(lessons), unplaced=tuple(left)))
    return {(row.code.value, row.resource_type) for row in report.violations}


# ------------------------------------------------------------------ rule, sentence, resolution


def _rule(*, buildings=(PLACE,), **changes) -> SchoolRule:
    targets = [RuleTarget(TargetKind.TEACHER, 201), RuleTarget(TargetKind.CLASS, 10)]
    targets += [RuleTarget(TargetKind.BUILDING, building) for building in buildings]
    values = {"start_time": NINE, "end_time": time(11), "weekdays": (0,), "id": 7}
    values.update(changes)
    return SchoolRule(RuleKind.FIXED_LESSON, tuple(targets), len(targets), **values)


def test_a_fixed_lesson_takes_at_most_one_place_and_says_it() -> None:
    validate_rule(_rule())
    validate_rule(_rule(buildings=()))
    with pytest.raises(ValueError, match="destinatários a mais"):
        validate_rule(_rule(buildings=(1, PLACE)))
    names = {
        (TargetKind.TEACHER, 201): "Ana Silva",
        (TargetKind.CLASS, 10): "10.º A",
        (TargetKind.BUILDING, PLACE): "Quartel",
    }

    assert rule_sentence(_rule(), names) == (
        "A turma 10.º A tem aula com Ana Silva em Quartel às segundas-feiras, das 09:00 às 11:00"
    )


def _resolve(rule, *, periods, assignments=None, home=1, own_grids=(1,), sizes=None, rooms=None):
    by_date = {}
    for period in periods:
        by_date.setdefault(period.school_date, []).append(period)
    rooms = {301: (1, 30), PLACE_ROOM: (PLACE, 30)} if rooms is None else rooms
    scope = RuleScope(
        timezone_name=TZ,
        dates=tuple(sorted(by_date)),
        assignments=assignments or (_assignment(room_ids=frozenset({301})),),
        building_on=lambda class_id, day: home,
        has_buildings=True,
        periods_by_date=by_date,
        grid_building_on=lambda class_id, day: home if home in own_grids else 1,
        own_grid_buildings=frozenset(own_grids),
        room_building={room: building for room, (building, _) in rooms.items()},
        room_capacities={room: capacity for room, (_, capacity) in rooms.items()},
        class_sizes=sizes or {10: 20},
    )
    rules = translate_rules((rule,), scope).school_rules
    return rules.pins if rules else ()


def _grid(building, *starts, day=MONDAY):
    return tuple(
        _period(day, start, time(start.hour + 1, start.minute), building_id=building)
        for start in starts
    )


def test_the_pin_has_the_rooms_of_the_place_and_the_periods_of_the_class_building() -> None:
    (pin,) = _resolve(_rule(), periods=_grid(1, NINE, TEN))

    assert pin.room_ids == (PLACE_ROOM,)
    assert {row.building_id for row in pin.periods} == {1}


def test_a_place_with_its_own_grid_gives_its_own_hours() -> None:
    periods = (*_grid(1, NINE, TEN), *_grid(PLACE, time(9, 10)))

    (pin,) = _resolve(_rule(), periods=periods, own_grids=(1, PLACE))

    assert [(row.building_id, row.start_local) for row in pin.periods] == [(PLACE, time(9, 10))]


def test_the_capacity_filters_the_rooms_of_the_place_only_when_some_room_fits() -> None:
    rooms = {301: (1, 30), PLACE_ROOM: (PLACE, 10), 304: (PLACE, 40)}
    (pin,) = _resolve(_rule(), periods=_grid(1, NINE), rooms=rooms)
    assert pin.room_ids == (304,)

    (small,) = _resolve(_rule(), periods=_grid(1, NINE), rooms={PLACE_ROOM: (PLACE, 1)})
    assert small.room_ids == (PLACE_ROOM,)


def test_a_place_that_is_the_building_of_the_class_is_a_usual_fixed_lesson() -> None:
    (pin,) = _resolve(_rule(buildings=(1,)), periods=_grid(1, NINE))
    assert pin.room_ids == ()

    # No usual room of the assignment there: the rooms of the place serve.
    assignments = (_assignment(room_ids=frozenset({PLACE_ROOM})),)
    (other,) = _resolve(_rule(buildings=(1,)), periods=_grid(1, NINE), assignments=assignments)
    assert other.room_ids == (301,)


def test_a_place_that_lost_its_rooms_is_a_pin_nothing_can_place() -> None:
    (pin,) = _resolve(_rule(), periods=_grid(1, NINE, TEN), rooms={301: (1, 30)})

    assert [(row.start_local, row.end_local) for row in pin.periods] == [(NINE, time(11))]
    assert (pin.lessons, pin.room_ids) == (1, ())


def test_no_rule_keeps_the_snapshot_and_the_digest() -> None:
    """F4-R42: no new key without a place."""
    periods = _day_periods()
    plain = _school()
    with_pin = _school(_pin(periods[:1], rooms=()), shared_room_ids=frozenset())
    data = snapshot_to_dict(plain)

    assert "shared_room_ids" not in data
    assert len(snapshot_to_dict(with_pin)["school_rules"]["pins"][0]) == 5
    assert snapshot_from_dict(data) == plain


def test_a_place_round_trips_through_the_snapshot() -> None:
    snapshot = _school(_pin(_day_periods()[:2]))
    data = snapshot_to_dict(snapshot)

    assert data["shared_room_ids"] == [PLACE_ROOM]
    restored = snapshot_from_dict(data)
    assert restored.shared_room_ids == frozenset({PLACE_ROOM})
    assert restored.school_rules.pins[0].room_ids == (PLACE_ROOM,)
    assert restored.school_rules == snapshot.school_rules


# ------------------------------------------------------------------ eligibility


def test_the_rooms_of_the_place_serve_at_the_asked_periods_only() -> None:
    asked, other = _day_periods()[:2]
    snapshot = _school(_pin((asked,), 1))
    first, second = snapshot.assignments

    assert rooms_for(snapshot, first, asked) == {PLACE_ROOM}
    assert period_in_building(snapshot, first, asked)
    assert rooms_for(snapshot, first, other) == {301}
    assert rooms_for(snapshot, second, asked) == {302}


def test_a_place_with_its_own_grid_refuses_the_class_grid_at_the_same_time() -> None:
    home = _period(MONDAY, NINE, TEN, building_id=1)
    there = _period(MONDAY, NINE, TEN, building_id=PLACE)
    snapshot = _school(_pin((there,)), periods=(home, there), building_grid={1: 1, PLACE: PLACE})
    first = snapshot.assignments[0]

    assert period_in_building(snapshot, first, there)
    assert not period_in_building(snapshot, first, home)


def test_the_places_are_the_buildings_without_grid_and_without_classes() -> None:
    rooms = {301: 1, 302: 2, PLACE_ROOM: PLACE, 304: 4}
    assert shared_rooms(rooms, {1}, [1, 2], [4]) == {PLACE_ROOM}
    # A class without building: the school has no place.
    assert shared_rooms(rooms, {1}, [1, None], []) == frozenset()


# ------------------------------------------------------------------ validator


def test_two_classes_share_the_room_of_the_place_but_not_a_school_room() -> None:
    """F4-R38."""
    asked = _day_periods()[0]
    snapshot = _school(_pin((asked,), 1), _pin((asked,), 2))
    shared = [
        _lesson(1, 1, asked, room_id=PLACE_ROOM),
        _lesson(2, 2, asked, room_id=PLACE_ROOM, module_id=2),
    ]
    assert _codes(snapshot, shared) == set()

    school_room = [
        _lesson(1, 1, asked, room_id=301),
        _lesson(2, 2, asked, room_id=301, module_id=2),
    ]
    assert ("RESOURCE_CONFLICT", "room") in _codes(_school(), school_room)


def test_a_published_lesson_of_the_place_does_not_occupy_its_room() -> None:
    asked = _day_periods()[0]
    published = _lesson(1, 1, asked, room_id=PLACE_ROOM)
    # The rule is off: the two published lessons stay valid.
    snapshot = _school(
        shared_room_ids=frozenset({PLACE_ROOM}),
        protected_lessons=(published, _lesson(2, 2, asked, room_id=PLACE_ROOM, module_id=2)),
    )

    assert room_free(snapshot, PLACE_ROOM, asked)
    assert _codes(snapshot, snapshot.protected_lessons) == set()
    assert available_rooms(
        _school(_pin((asked,), 2), protected_lessons=(published,)),
        snapshot.assignments[1],
        asked,
    ) == (PLACE_ROOM,)


def test_the_type_and_the_capacity_of_the_place_room_are_ignored() -> None:
    asked = _day_periods()[0]
    snapshot = _school(_pin((asked,)))

    assert PLACE_ROOM not in snapshot.assignments[0].eligible_room_ids
    assert _codes(snapshot, [_lesson(1, 1, asked, room_id=PLACE_ROOM)]) == set()


def test_asking_more_than_the_balance_is_a_shortfall_in_a_valid_proposal() -> None:
    periods = _day_periods()[:3]
    assignments = (_assignment(1, room_ids=frozenset({301}), minutes=55),)
    snapshot = _school(_pin(periods), assignments=assignments)
    candidate = CandidateSchedule((_lesson(1, 1, periods[0], room_id=PLACE_ROOM),))

    assert validate_candidate(snapshot, candidate).valid
    assert sum(minutes for _, minutes in pin_shortfalls(snapshot, candidate)) == 110


# travel: the activity is at 11:30-12:25 (and 12:30-13:25 for the "before" cases)
TRAVEL_CASES = [
    pytest.param(1, 2, False, id="after-next-slot-refused"),
    pytest.param(1, 3, True, id="after-later-slot-accepted"),
    pytest.param(2, 1, False, id="before-previous-slot-refused"),
    pytest.param(2, 0, True, id="before-earlier-slot-accepted"),
]


@pytest.mark.parametrize(("outside", "home", "accepted"), TRAVEL_CASES)
def test_the_class_has_the_travel_time_around_the_activity(outside, home, accepted) -> None:
    """F4-R39."""
    periods = _day_periods()
    assignments = (_assignment(1, room_ids=frozenset({301}), minutes=110),)
    snapshot = _school(_pin((periods[outside],)), assignments=assignments)
    lessons = [
        _lesson(1, 1, periods[outside], room_id=PLACE_ROOM),
        _lesson(2, 1, periods[home], room_id=301),
    ]

    codes = _codes(snapshot, lessons)

    assert (("TRAVEL_VIOLATION", "class") not in codes) is accepted
    assert class_may_attend(snapshot, 10, periods[home], 1, [(periods[outside], PLACE)]) is accepted
    breaches = day_rule_breaches(snapshot, lessons, MONDAY)
    assert any(key[1] == "class" for key in breaches) is not accepted


def test_the_travel_of_a_joint_lesson_is_checked_class_by_class() -> None:
    periods = _day_periods()
    assignments = (
        _assignment(1, class_ids=(10, 11), room_ids=frozenset({301}), minutes=55),
        _assignment(2, class_ids=(11,), teacher_id=202, room_ids=frozenset({302}), minutes=55),
    )
    snapshot = _school(_pin((periods[1],)), assignments=assignments)
    lessons = [
        _lesson(1, 1, periods[1], room_id=PLACE_ROOM),
        _lesson(2, 2, periods[2], room_id=302),
    ]
    report = validate_candidate(snapshot, CandidateSchedule(tuple(lessons)))

    travel = [row.resource_id for row in report.violations if row.resource_type == "class"]
    assert travel == [11]


def test_a_day_of_one_building_needs_no_travel() -> None:
    periods = _day_periods()
    snapshot = _school()

    assert class_may_attend(snapshot, 10, periods[2], 1, [(periods[1], 1)])
    # A class without a building on the date has no travel rule.
    assert class_may_attend(
        replace(snapshot, class_building_ids={}), 10, periods[2], 1, [(periods[1], PLACE)]
    )


def test_a_place_with_other_hours_and_a_shared_teacher_is_valid() -> None:
    home = tuple(
        _period(MONDAY, start, time(start.hour + 1, start.minute), building_id=1)
        for start in (time(8, 30), time(9, 40), time(11))
    )
    there = (_period(MONDAY, NINE, TEN, building_id=PLACE),)
    assignments = (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), minutes=60),
        _assignment(2, class_ids=(11,), teacher_id=201, room_ids=frozenset({302}), minutes=60),
    )
    snapshot = _school(
        _pin(there),
        assignments=assignments,
        periods=(*home, *there),
        building_grid={1: 1, PLACE: PLACE},
    )
    away = _lesson(1, 1, there[0], room_id=PLACE_ROOM)

    assert _codes(snapshot, [away, _lesson(2, 2, home[2], room_id=302)]) == set()
    early = _codes(snapshot, [away, _lesson(2, 2, home[0], room_id=302)])
    assert ("RESOURCE_CONFLICT", "teacher") in early


def test_travel_is_the_cause_of_the_hours_the_class_cannot_take() -> None:
    periods = _day_periods()[1:3]
    assignments = (
        _assignment(1, room_ids=frozenset({301}), minutes=55),
        _assignment(2, teacher_id=202, room_ids=frozenset({302}), minutes=55, module_id=2),
    )
    snapshot = _school(_pin(periods[:1]), assignments=assignments, periods=periods)
    candidate = CandidateSchedule(
        (_lesson(1, 1, periods[0], room_id=PLACE_ROOM),),
        unplaced=(UnplacedModule(2, 2, 55),),
    )

    assert (
        unplaced_cause_map(snapshot, candidate, periods)[(2, 2)]
        is DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS
    )


def _substitute_context(room_type_id, **changes) -> SubstituteWeekFacts:
    """Class 10 lives in building 1; the place (building 3) has one room."""
    values = {
        "monday": MONDAY,
        "sunday": MONDAY + timedelta(days=6),
        "iso_year": MONDAY.isocalendar().year,
        "iso_week": MONDAY.isocalendar().week,
        "timezone_name": TZ,
        "week_start": MONDAY,
        "week_end": MONDAY + timedelta(days=6),
        "weeks_per_year": 1,
        "margin_percent": 0,
        "lunch_minimum": None,
        "grid_by_day": {},
        "blocked_dates": frozenset(),
        "meetings": (),
        "role_rows_by_teacher": {},
        "slot_templates_by_teacher": {},
        "availability_by_teacher": {},
        "lunch_preferences_by_teacher": {},
        "published_intervals_by_teacher": {},
        "block_intervals_by_teacher": {},
        "school_rules": (),
        "has_buildings": True,
        "class_building_ids": {10: 1},
        "class_building_days": (),
        "timeslot_keys": {},
        "timeslot_by_key": {},
        "rooms": (RoomFact(PLACE_ROOM, room_type_id, 5, 0, PLACE, False),),
        "class_home_rooms": {},
        "normal_room_types": frozenset(),
        "room_rules": (),
        "shared_room_ids": frozenset({PLACE_ROOM}),
        "occupied_rooms": frozenset(),
        "planned_room_type_id": 1,
    }
    values.update(changes)
    return SubstituteWeekFacts(**values)


def _lesson_fact(day=MONDAY, start=NINE, end=TEN, *, room_id=PLACE_ROOM) -> LessonFact:
    period = _period(day, start, end)
    return LessonFact(day, period.start_utc, period.end_utc, start, end, room_id)


@pytest.mark.parametrize(
    ("context", "computers"),
    [
        pytest.param(_substitute_context(9), True, id="other-type"),
        pytest.param(
            _substitute_context(1, occupied_rooms=frozenset({PLACE_ROOM})),
            False,
            id="same-type-shared",
        ),
    ],
)
def test_a_substitute_lesson_at_the_place_stays_in_its_room(context, computers) -> None:
    lesson = _lesson_fact()
    subject = SubjectFact(101, 1, False, computers)
    item = {"id": 1, "timeslot_id": 1}

    assert _substitute_room(item, lesson, subject, (10,), 201, context, member_log_ids=()) == (
        PLACE_ROOM,
        "",
    )


def test_a_gym_lesson_does_not_keep_the_gym_for_a_substitute_of_another_type() -> None:
    """The published lesson has the room type of its own subject: it is no activity."""
    lesson = _lesson_fact()
    maths = SubjectFact(101, 1, False, False)
    context = _substitute_context(7, planned_room_type_id=7)
    item = {"id": 1, "timeslot_id": 1}

    room, _sentence = _substitute_room(item, lesson, maths, (10,), 201, context, member_log_ids=())

    assert room is None


def test_an_ordinary_lesson_in_a_venue_keeps_the_room_judgment() -> None:
    """A gym lesson of a subject that now needs computers is refused there."""
    lesson = _lesson_fact()
    subject = SubjectFact(101, 1, False, True)
    context = _substitute_context(
        1,
        class_sizes={10: 5},
        class_courses={},
        room_courses={},
        rule_names={},
        timezone_name=TZ,
        lesson_blocks=(),
    )
    item = {"id": 1, "timeslot_id": 1}

    room, _sentence = _substitute_room(
        item, lesson, subject, (10,), 201, context, member_log_ids=()
    )

    assert room is None


def test_the_validator_version_names_the_new_rules() -> None:
    assert VALIDATOR_VERSION == "v23"


# ------------------------------------------------------------------ constructors


def _generation(snapshot, periods):
    candidate = construct_schedule(snapshot, periods, allow_partial=True, deadline=monotonic() + 60)
    return _valid(snapshot, candidate)


def _update(snapshot, periods):
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    candidate = construct_recovery(updated, periods, deadline=monotonic() + 60, allow_partial=True)
    return _valid(updated, candidate)


def _valid(snapshot, candidate):
    assert candidate is not None
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return candidate


ROUTES = pytest.mark.parametrize("build", [_generation, _update], ids=["generation", "update"])


def _placed(candidate):
    return sorted(
        (row.assignment_id, row.period.start_local, row.room_id) for row in candidate.lessons
    )


@ROUTES
def test_two_classes_are_at_the_place_at_the_same_time(build) -> None:
    periods = _day_periods()
    asked = periods[0]
    assignments = (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), minutes=55),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=202,
            room_ids=frozenset({302}),
            module_id=2,
            minutes=55,
        ),
    )
    snapshot = _school(_pin((asked,), 1), _pin((asked,), 2), assignments=assignments)

    candidate = build(snapshot, periods)

    assert _placed(candidate) == [(1, HOURS[0][0], PLACE_ROOM), (2, HOURS[0][0], PLACE_ROOM)]


@ROUTES
@pytest.mark.parametrize(
    ("asked", "open_slots", "expected"),
    [
        pytest.param(1, (1, 2, 3), 3, id="after"),
        pytest.param(2, (0, 1, 2), 0, id="before"),
    ],
)
def test_no_constructor_puts_a_class_at_school_within_the_travel_time(
    build, asked, open_slots, expected
) -> None:
    """F4-R39."""
    day = _day_periods()
    snapshot, periods = _travel_school(asked, open_slots)

    candidate = build(snapshot, periods)

    assert sorted(row.period.start_local for row in candidate.lessons) == sorted(
        [day[asked].start_local, day[expected].start_local]
    )


@ROUTES
def test_a_joint_lesson_waits_for_the_class_that_was_outside(build) -> None:
    periods = _day_periods()[1:]
    assignments = (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), minutes=55),
        _assignment(
            2,
            class_ids=(10, 11),
            teacher_id=202,
            room_ids=frozenset({302}),
            module_id=2,
            minutes=55,
        ),
    )
    snapshot = _school(_pin(periods[:1]), assignments=assignments, periods=periods)

    candidate = build(snapshot, periods)

    assert _placed(candidate) == [
        (1, HOURS[1][0], PLACE_ROOM),
        (2, AFTER[1][0], 302),
    ]


def test_a_place_with_its_own_grid_keeps_the_shared_teacher_in_one_building_at_a_time() -> None:
    home = tuple(
        _period(MONDAY, start, time(start.hour + 1, start.minute), building_id=1)
        for start in (time(8, 30), time(9, 40), time(11))
    )
    there = (_period(MONDAY, NINE, TEN, building_id=PLACE),)
    assignments = (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), minutes=60),
        _assignment(2, class_ids=(11,), teacher_id=201, room_ids=frozenset({302}), minutes=60),
    )
    snapshot = _school(
        _pin(there),
        assignments=assignments,
        periods=(*home, *there),
        building_grid={1: 1, PLACE: PLACE},
    )

    for build in (_generation, _update):
        candidate = build(snapshot, (*home, *there))

        assert _placed(candidate) == [(1, NINE, PLACE_ROOM), (2, time(11), 302)]


def test_an_update_keeps_the_published_activity_and_its_room() -> None:
    periods = _day_periods()
    published = _lesson(1, 1, periods[0], room_id=PLACE_ROOM)
    assignments = (_assignment(1, room_ids=frozenset({301}), minutes=55),)
    snapshot = _school(_pin(periods[:1]), assignments=assignments, baseline_lessons=(published,))

    (kept,) = _update(snapshot, periods).lessons

    assert (kept.source_lesson_id, kept.period, kept.room_id) == (1, periods[0], PLACE_ROOM)


def test_a_full_day_outside_the_school() -> None:
    """F4-R22: seven lessons, the lunch is kept, the home room serves another class."""
    hours = tuple(
        _period(MONDAY, time(hour, 30), time(hour + 1, 25), building_id=1) for hour in range(8, 18)
    )
    assignments = (
        _assignment(1, room_ids=frozenset({301}), minutes=7 * 55),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=202,
            room_ids=frozenset({301}),
            module_id=2,
            minutes=55,
        ),
        _assignment(
            3,
            class_ids=(11,),
            teacher_id=201,
            room_ids=frozenset({302}),
            module_id=3,
            minutes=55,
        ),
    )
    lunch = LunchRule(time(12), time(14), 55)
    snapshot = _school(
        _pin(hours[:8], lessons=7), assignments=assignments, periods=hours, lunch_rule=lunch
    )

    candidate = _generation(snapshot, hours)

    away = [row for row in candidate.lessons if row.assignment_id == 1]
    assert [row.room_id for row in away] == [PLACE_ROOM] * 7
    assert {time(12, 30), time(13, 30)} - {row.period.start_local for row in away}
    others = {row.assignment_id: row for row in candidate.lessons if row.assignment_id != 1}
    assert others[2].room_id == 301 and others[2].period.start_local < time(16)
    # The teacher of the activity is back at school only after the travel time.
    assert others[3].period.start_local == time(17, 30)


def _weights():
    return PriorityWeights(dict(DEFAULT_LEVELS))


# The activity is asked at ``asked``; the other lesson fits only the ``open_slots``.
PARITY = [
    pytest.param(1, (1, 2, 3), 3, id="after"),
    pytest.param(2, (0, 1, 2), 0, id="before"),
]


def _two_teachers():
    """One class, two teachers: only the travel time of the class links the lessons."""
    return (
        _assignment(1, room_ids=frozenset({301}), minutes=55),
        _assignment(2, teacher_id=202, room_ids=frozenset({301}), module_id=2, minutes=55),
    )


def _travel_school(asked, open_slots):
    day = _day_periods()
    periods = tuple(day[index] for index in open_slots)
    return _school(_pin((day[asked],)), assignments=_two_teachers(), periods=periods), periods


@pytest.mark.parametrize(("asked", "open_slots", "expected"), PARITY)
def test_the_placement_model_keeps_the_travel_time_of_the_class(
    asked, open_slots, expected
) -> None:
    """F4-R39."""
    snapshot, periods = _travel_school(asked, open_slots)

    candidate = solve_placement(snapshot, periods, time_limit_seconds=30.0).candidate

    day = _day_periods()
    assert sorted(row.period.start_local for row in _valid(snapshot, candidate).lessons) == sorted(
        [day[asked].start_local, day[expected].start_local]
    )


@pytest.mark.parametrize("outside", [True, False], ids=["place", "school"])
def test_compaction_does_not_close_the_travel_gap(outside) -> None:
    periods = (
        *_day_periods()[1:],
        _period(MONDAY, time(14, 30), time(15, 25), building_id=1),
    )
    assignments = _two_teachers()
    if outside:
        snapshot = _school(_pin(periods[:1]), assignments=assignments, periods=periods)
    else:
        # The same lesson asked at school, so that it stays where it is.
        pin = _pin(periods[:1], rooms=())
        snapshot = _school(
            pin, assignments=assignments, periods=periods, shared_room_ids=frozenset()
        )
    first = _lesson(1, 1, periods[0], room_id=PLACE_ROOM if outside else 301)
    second = _lesson(2, 2, periods[3], room_id=301, module_id=2)
    candidate = CandidateSchedule((first, second))

    compacted = compact_class_days(snapshot, candidate, _weights())

    # Without the travel time the second lesson comes right after the first.
    starts = sorted(row.period.start_local for row in compacted.lessons)
    assert starts[1] == (AFTER[1][0] if outside else AFTER[0][0])


def _two_in_the_place():
    periods = _day_periods()[:1]
    assignments = (
        _assignment(1, class_ids=(10,), teacher_id=201, room_ids=frozenset({301}), minutes=55),
        _assignment(
            2,
            class_ids=(11,),
            teacher_id=202,
            room_ids=frozenset({302}),
            module_id=2,
            minutes=55,
        ),
    )
    pins = (_pin(periods, 1), _pin(periods, 2))
    return _school(*pins, assignments=assignments, periods=periods), periods


def test_the_models_put_two_classes_in_the_place_room() -> None:
    """F4-R38."""
    snapshot, periods = _two_in_the_place()

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
    exact = solve_placement(snapshot, periods, time_limit_seconds=30.0).candidate
    detailed = solve_placement(
        snapshot, periods, distribution=plan.distribution, time_limit_seconds=30.0
    ).candidate

    # The one place period is no capacity of the room: both classes have their week.
    assert plan.distribution is not None
    for candidate in (exact, detailed):
        assert [row.room_id for row in _valid(snapshot, candidate).lessons] == [PLACE_ROOM] * 2
    assert assign_rooms_by_period(snapshot, exact) == exact


def test_the_room_pass_still_moves_the_school_lesson_next_to_the_shared_room() -> None:
    two, periods = _two_in_the_place()
    third = _assignment(
        3,
        class_ids=(12,),
        teacher_id=203,
        room_ids=frozenset({301, 302}),
        module_id=3,
        minutes=55,
    )
    snapshot = replace(two, assignments=(*two.assignments, third), home_rooms=(HomeRoom(12, 302),))
    lessons = (
        _lesson(1, 1, periods[0], room_id=PLACE_ROOM),
        _lesson(2, 2, periods[0], room_id=PLACE_ROOM, module_id=2),
        _lesson(3, 3, periods[0], room_id=301, module_id=3),
    )

    chosen = assign_rooms_by_period(snapshot, CandidateSchedule(lessons))

    assert [row.room_id for row in chosen.lessons] == [PLACE_ROOM, PLACE_ROOM, 302]


def test_going_to_the_place_is_no_avoidable_room_change() -> None:
    periods = _day_periods()
    snapshot = _school(_pin(periods[:1]))
    lessons = (
        _lesson(1, 1, periods[0], room_id=PLACE_ROOM),
        _lesson(2, 1, periods[2], room_id=301),
    )

    assert avoidable_room_changes(snapshot, CandidateSchedule(lessons)) == 0


@pytest.mark.parametrize("seed", range(20))
def test_the_request_costs_no_hour_in_a_school_that_fits(seed) -> None:
    random = Random(seed)
    days = tuple(MONDAY + timedelta(days=offset) for offset in range(3))
    periods = tuple(row for day in days for row in _day_periods(day))
    assignments = tuple(
        _assignment(
            identity,
            class_ids=(10 + identity % 2,),
            teacher_id=201 + random.randrange(3),
            room_ids=frozenset({301 + identity % 2}),
            module_id=identity,
            minutes=55 * random.randint(1, 2),
        )
        for identity in range(1, 6)
    )
    asked = random.choice(periods)
    plain = _school(assignments=assignments, periods=periods)
    ruled = _school(_pin((asked,), random.randint(1, 5)), assignments=assignments, periods=periods)

    without, with_rule = (
        sum(row.credit_minutes for row in _generation(snapshot, periods).lessons)
        for snapshot in (plain, ruled)
    )

    assert with_rule >= without


# Recorded from commit 3d7dba4b, before places existed: two buildings, no rule.
_DIGEST_WITHOUT_PLACES = {
    "_generation": "823e4f32ee2e448f022a73fd0e530ec3e432b4805a6096e269e0541921aab710",
    "_update": "823e4f32ee2e448f022a73fd0e530ec3e432b4805a6096e269e0541921aab710",
}


@ROUTES
def test_a_school_without_places_builds_the_same_candidate(build) -> None:
    """F4-R42."""
    candidate = build(_school(), _day_periods())

    assert candidate_digest(candidate) == _DIGEST_WITHOUT_PLACES[build.__name__]


# ------------------------------------------------------------------ corrections after review


def _three_classes(periods):
    """Three classes, two hours each, and one lesson of each asked at the place."""
    classes = (10, 11, 12)
    assignments = tuple(
        _assignment(
            index,
            class_ids=(class_id,),
            teacher_id=200 + index,
            room_ids=frozenset({300 + index * 10}),
            subject_id=100 + index,
            module_id=index,
            minutes=110,
        )
        for index, class_id in enumerate(classes, start=1)
    )
    rooms = {300 + index * 10: 1 for index in (1, 2, 3)}
    return _school(
        *(_pin(periods, index, lessons=1) for index in (1, 2, 3)),
        assignments=assignments,
        periods=periods,
        class_building_ids=dict.fromkeys(classes, 1),
        room_building={**rooms, PLACE_ROOM: PLACE},
    )


@ROUTES
def test_the_last_attempt_still_puts_the_pinned_lessons_in_the_place(build) -> None:
    periods = _day_periods()[:2]

    build(_three_classes(periods), periods)


def test_the_last_attempt_has_no_activity_and_no_lesson_at_its_time() -> None:
    """A lesson of the assignment there would get a school room, which is not valid."""
    periods = _day_periods()
    built = []

    def never_places(school, book_ahead):
        rules = school.school_rules
        blocked = [(row.assignment_id, row.period) for row in rules.assignment_blocks]
        built.append((rules.pins, blocked, book_ahead))
        return CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 110),))

    snapshot = _school(_pin(periods[:2]), periods=periods)
    keep_every_hour(snapshot, periods, never_places, lambda: False)

    places = snapshot.school_rules.pins
    assert built == [
        (places, [], True),
        (places, [], False),
        ((), [(1, periods[0]), (1, periods[1])], False),
    ]


def _random_school(seed):
    random = Random(seed)
    days = (MONDAY, MONDAY + timedelta(days=1))
    periods = tuple(row for day in days for row in _day_periods(day))
    assignments = tuple(
        _assignment(
            identity,
            class_ids=(10, 11) if identity == 5 else (10 + identity % 2,),
            teacher_id=201 + random.randrange(3),
            room_ids=frozenset({301 + identity % 2}),
            module_id=identity,
            minutes=55 * random.randint(1, 3),
        )
        for identity in range(1, 6)
    )
    pins = []
    for _ in range(random.randint(1, 3)):
        day = random.choice(days)
        of_day = [row for row in periods if row.school_date == day]
        first = random.randint(0, 3)
        window = of_day[first : first + random.randint(1, 2)]
        pins.append(_pin(window, random.randint(1, 5), lessons=random.randint(1, len(window))))
    return _school(*pins, assignments=assignments, periods=periods), periods


@pytest.mark.parametrize("seed", range(8, 30))
def test_no_request_for_a_place_makes_an_invalid_plan(seed) -> None:
    snapshot, periods = _random_school(seed)

    _generation(snapshot, periods)
    _update(snapshot, periods)


def test_a_place_pin_asks_for_every_period_it_still_names() -> None:
    """Also when a published lesson gave one hour and another has already passed."""
    periods = _day_periods()
    pin = _pin(periods[:3])
    snapshot = _school(
        pin,
        protected_lessons=(_lesson(1, 1, periods[1], room_id=PLACE_ROOM),),
        now_utc=periods[0].end_utc,
    )

    (still,) = open_pins(snapshot)
    assert (still.lessons, still.periods) == (1, periods[2:3])


def test_a_fixed_lesson_with_a_place_names_only_its_hours() -> None:
    with pytest.raises(SchoolRuleError) as refused:
        validate_rule(_rule(params={"lessons": 1}))
    assert refused.value.code == "PARAM_INVALID"
    validate_rule(_rule(buildings=(), params={"lessons": 1}))

    # A stored rule with both asks for every slot inside its hours.
    (pin,) = _resolve(_rule(params={"lessons": 1}), periods=_grid(1, NINE, TEN))

    assert (pin.lessons, len(pin.periods), pin.room_ids) == (2, 2, (PLACE_ROOM,))


def test_in_a_school_with_one_building_the_place_means_nothing() -> None:
    periods = _grid(None, NINE, TEN)

    (pin,) = _resolve(_rule(buildings=(1,)), periods=periods, own_grids=(), rooms={})

    assert (pin.lessons, pin.periods, pin.room_ids) == (2, periods, ())


def _sharing_one_room():
    return [
        (
            _assignment(index, class_ids=(9 + index,), teacher_id=200 + index),
            (PLACE_ROOM,),
        )
        for index in (1, 2, 3)
    ]


@pytest.mark.parametrize(
    "select",
    [
        pytest.param(_greedy_period_selection, id="greedy"),
        pytest.param(_flow_selection, id="flow"),
        pytest.param(partial(_select_period, deadline=None, fairness={}), id="repair"),
    ],
)
def test_a_shared_room_takes_every_class_of_a_period(select) -> None:
    options = _sharing_one_room()

    selected = select(options, shared=frozenset({PLACE_ROOM}))

    assert sorted(row.assignment_id for row, _room in selected) == [1, 2, 3]
    assert len(select(options)) == 1


@pytest.mark.parametrize(
    ("lessons", "pins", "expected"),
    [
        pytest.param([(1, PLACE_ROOM, 0)], (), set(), id="usual-lesson"),
        pytest.param([(1, PLACE_ROOM, 0), (2, PLACE_ROOM, 1)], (), set(), id="one-at-a-time"),
        pytest.param([(3, PLACE_ROOM, 0)], (), set(), id="gym-that-no-longer-fits-one-class"),
        pytest.param([(3, OTHER_ROOM, 0)], (), {OTHER_ROOM}, id="usual-room-of-nobody"),
        pytest.param([(1, PLACE_ROOM, 0), (2, PLACE_ROOM, 0)], (), {PLACE_ROOM}, id="two-at-once"),
        pytest.param([], (PLACE_ROOM,), {PLACE_ROOM}, id="asked-by-a-rule"),
        pytest.param([(3, 301, 0)], (301,), set(), id="school-room"),
    ],
)
def test_a_room_of_a_place_is_shared_only_for_an_activity(lessons, pins, expected) -> None:
    periods = _day_periods()
    rows = tuple(
        _lesson(number, assignment, periods[index], room_id=room)
        for number, (assignment, room, index) in enumerate(lessons, start=1)
    )
    asked = (_pin(periods[:1], rooms=pins),) if pins else ()
    usual = {1: frozenset({PLACE_ROOM}), 2: frozenset({PLACE_ROOM}), 3: frozenset({301})}

    venues = frozenset({PLACE_ROOM, OTHER_ROOM})
    assert rooms_in_shared_use(venues, asked, rows, usual) == expected


@pytest.mark.parametrize("outside", [True, False], ids=["place", "school"])
def test_the_day_repair_keeps_the_travel_time_of_the_class(outside) -> None:
    day = _day_periods()
    periods = day[1:]
    rules = {"class_hours": ClassHourRules(short_day=ShortDay(110, 55, 110))}
    pin = _pin(periods[:1], rooms=(PLACE_ROOM,) if outside else ())
    snapshot = _school(
        assignments=_two_teachers(),
        periods=periods,
        school_rules=SchoolRuleSet.of((), pins=(pin,), **rules),
        shared_room_ids=frozenset({PLACE_ROOM}) if outside else frozenset(),
    )
    asked = _lesson(1, 1, periods[0], room_id=PLACE_ROOM if outside else 301)
    repair = _Repair(
        _Shapes(snapshot),
        periods,
        CandidateSchedule((asked,)),
        lambda: False,
        weights=None,
        strict=False,
        fill=False,
    )
    other = snapshot.assignments[1]

    # periods[1] starts five minutes after the activity, periods[2] an hour later.
    assert (repair.place(other, periods[1]) is None) is outside
    if outside:
        assert repair.place(other, periods[2]) is not None


def _joint_with_one_class_outside():
    """Class 11 is at the place before the free slot; class 10 has no clashing lesson."""
    periods = _day_periods()[1:]
    assignments = (
        _assignment(1, class_ids=(11,), teacher_id=201, room_ids=frozenset({301}), minutes=55),
        _assignment(
            2,
            class_ids=(10, 11),
            teacher_id=202,
            room_ids=frozenset({302}),
            module_id=2,
            minutes=55,
        ),
    )
    return _school(_pin(periods[:1]), assignments=assignments, periods=periods), periods


@ROUTES
def test_a_joint_lesson_waits_for_the_only_class_that_was_outside(build) -> None:
    snapshot, periods = _joint_with_one_class_outside()

    assert _placed(build(snapshot, periods)) == [
        (1, HOURS[1][0], PLACE_ROOM),
        (2, AFTER[1][0], 302),
    ]


def test_compaction_keeps_a_joint_lesson_away_from_the_class_that_was_outside() -> None:
    snapshot, periods = _joint_with_one_class_outside()
    lessons = (
        _lesson(1, 1, periods[0], room_id=PLACE_ROOM),
        _lesson(2, 2, periods[2], room_id=302, module_id=2),
    )

    compacted = compact_class_days(snapshot, CandidateSchedule(lessons), _weights())

    assert _placed(compacted) == [(1, HOURS[1][0], PLACE_ROOM), (2, AFTER[1][0], 302)]
