"""Class hours, short days and lunch turns: the day shape and the validator (W08, W10)."""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from dataclasses import replace
from datetime import date, time, timedelta
from itertools import combinations

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    ClassBuildingDayRule,
    GridSlot,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
    UnplacedModule,
)
from app.scheduler.domain.candidate_validation import (
    VALIDATOR_VERSION,
    ValidationViolationCode,
    accepted_short_days,
    day_rule_breaches,
    validate_candidate,
)
from app.scheduler.domain.class_day_shape import (
    DayReason,
    DayShape,
    ShortDay,
    compliant_day_possible,
    day_reasons,
    within_minutes,
)
from app.scheduler.domain.diagnostics import DiagnosisCode, diagnose_partial, unplaced_cause_map
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.rule_primitives import AssignmentBlock, ClassHourRules, SchoolRuleSet
from app.scheduler.domain.rule_shortfalls import ScheduleException, schedule_exceptions
from app.scheduler.domain.serialization import snapshot_from_dict, snapshot_to_dict

SHORT = ShortDay(single=180, each=120, with_group=180)
TURNS = ((750, 810), (810, 870))  # 12:30-13:30 and 13:30-14:30
FIRST_GRID = tuple(
    (start, start + 60)
    for start in (540, 615, 685, 750, 810, 875, 945, 1010)  # 09:00, 10:15, ...
)
SECOND_GRID = tuple(
    (start, start + 60)
    for start in (510, 570, 645, 720, 785, 850, 920, 980)  # 08:30, 09:30, ...
)


@pytest.mark.parametrize("seed", range(400))
def test_possible_day_matches_enumeration(seed: int) -> None:
    random_ = random.Random(seed)
    grid = random_.choice((FIRST_GRID, SECOND_GRID))
    shape = DayShape(
        turns=random_.choice((TURNS, (TURNS[0],), ())),
        lunch=random_.choice(((720, 900, 60), (690, 840, 30), None)),
        short_day=random_.choice((SHORT, ShortDay(240, 60, 180), None)),
        max_day=random_.choice((None, 120, 240, 420)),
    )
    possible = tuple(sorted(random_.sample(grid, random_.randint(1, 8))))
    expected = any(
        not day_reasons(list(subset), grid, shape) and within_minutes(subset, shape.max_day)
        for size in range(1, len(possible) + 1)
        for subset in combinations(possible, size)
    )

    assert compliant_day_possible(possible, grid, shape) is expected


def _keeps_lunch_free(day, window_start: int, window_end: int, minimum: int) -> bool:
    return any(
        all(end <= start or begin >= start + minimum for begin, end in day)
        for start in range(window_start, window_end - minimum + 1)
    )


def test_a_day_without_a_free_lunch_is_not_possible() -> None:
    shape = DayShape(lunch=(720, 840, 60), short_day=SHORT)
    hours = ((690, 780), (790, 850), (1030, 1120))

    assert not compliant_day_possible(hours, hours, shape)


MIXED_GRID = ((540, 590), (600, 690), (700, 760), (860, 910), (925, 985), (1000, 1090))


@pytest.mark.parametrize("seed", range(400))
def test_possible_day_matches_enumeration_with_lessons_of_different_lengths(seed: int) -> None:
    random_ = random.Random(seed)
    shape = DayShape(
        turns=random_.choice((((720, 780), (780, 840)), ((720, 780),), ())),
        lunch=random_.choice(((690, 870, 60), None)),
        short_day=random_.choice((ShortDay(120, 60, 180), SHORT)),
        max_day=random_.choice((180, 210, 240, 300)),
    )
    possible = tuple(sorted(random_.sample(MIXED_GRID, random_.randint(1, 6))))
    expected = any(
        not day_reasons(list(subset), MIXED_GRID, shape)
        and within_minutes(subset, shape.max_day)
        and (shape.turns or not shape.lunch or _keeps_lunch_free(subset, *shape.lunch))
        for size in range(1, len(possible) + 1)
        for subset in combinations(possible, size)
    )

    assert compliant_day_possible(possible, MIXED_GRID, shape) is expected


# Validator: building 1 (09:00, 10:15...) has lunch turns, building 2 (08:30, 09:30...) none.

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY = (ORIGIN + timedelta(days=i) for i in range(5))
GRIDS = {1: FIRST_GRID, 2: SECOND_GRID}
BUILDING_OF = {10: 1, 11: 2, 12: 1}  # class 12 has its Wednesday in building 2
SHARED_TEACHER = 201
TURNS_IN_FIRST = ((1, TURNS),)


def _clock(minute: int) -> time:
    return time(minute // 60, minute % 60)


def _period(day: date, building: int, start: int, *, tagged: bool = True):
    return normalize_period(
        day,
        _clock(start),
        _clock(start + 60),
        TZ,
        building_id=building if tagged else None,
    )


def _building_on(class_id: int, day: date) -> int:
    return 2 if class_id == 12 and day.weekday() == 2 else BUILDING_OF[class_id]


def _lesson(number: int, class_id: int, day: date, index: int, offset: int) -> ScheduledLesson:
    building = _building_on(class_id, day)
    return ScheduledLesson(
        lesson_id=number,
        assignment_id=class_id,
        period=_period(day, building, GRIDS[building][index][0]),
        room_id=300 + building,
        credit_minutes=60,
        slices=(ModuleSlice(number, class_id, offset, 60),),
    )


def _lessons(*days: tuple[int, date, tuple[int, ...]]) -> tuple[ScheduledLesson, ...]:
    """``(class, day, grid indexes)`` rows; identities are chronological per class."""
    rows = sorted((day, class_id, i) for class_id, day, indexes in days for i in indexes)
    given: Counter = Counter()
    lessons = []
    for number, (day, class_id, index) in enumerate(rows, start=1):
        lessons.append(_lesson(number, class_id, day, index, given[class_id]))
        given[class_id] += 60
    return tuple(lessons)


def _snapshot(lessons, rules: ClassHourRules, *, extra=(), **changes) -> PlanningSnapshot:
    minutes = Counter()
    for lesson in lessons:
        minutes[lesson.assignment_id] += lesson.credit_minutes
    for entry in extra:
        minutes[entry.assignment_id] += entry.minutes
    assignments = tuple(
        Assignment(
            assignment_id=class_id,
            class_ids=(class_id,),
            subject_id=100 + class_id,
            teacher_id=SHARED_TEACHER,
            eligible_room_ids=frozenset({301, 302}),
            modules=(ModuleRequirement(class_id, 1, total),),
        )
        for class_id, total in sorted(minutes.items())
    )
    values = {
        "strategy": SchedulingStrategy.COMPLETE_GENERATION,
        "origin": ORIGIN,
        "preferred_end_date": ORIGIN + timedelta(days=11),
        "hard_end_date": ORIGIN + timedelta(days=18),
        "timezone_name": TZ,
        "grid_slots": tuple(
            GridSlot(weekday, _clock(start), _clock(end), building)
            for building, grid in GRIDS.items()
            for weekday in range(5)
            for start, end in grid
        ),
        "assignments": assignments,
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        # The shared teacher has marks in building 1 only.
        "unavailable": (
            Unavailability(UnavailableResource.TEACHER, SHARED_TEACHER, _period(FRIDAY, 1, 1010)),
        ),
        "class_building_ids": BUILDING_OF,
        "class_building_days": (ClassBuildingDayRule(12, 2, 2, None, None),),
        "room_building": {301: 1, 302: 2},
        "building_grid": {1: 1, 2: 2},
        "school_rules": SchoolRuleSet.of((), rules),
    }
    values.update(changes)
    return PlanningSnapshot(**values)


def _report(lessons, rules, **changes):
    extra = changes.get("extra", ())
    return validate_candidate(
        _snapshot(lessons, rules, **changes), CandidateSchedule(lessons, unplaced=extra)
    )


def _codes(lessons, rules, **changes) -> list[str]:
    return [row.code.value for row in _report(lessons, rules, **changes).violations]


def _exceptions(lessons, rules, **changes) -> list[tuple[int, date, int]]:
    return accepted_short_days(_snapshot(lessons, rules, **changes), CandidateSchedule(lessons))


ALL_DAY = tuple(range(8))
SHORT_RULES = ClassHourRules(short_day=SHORT, lunch_turns=TURNS_IN_FIRST)


def test_validator_version_names_the_class_hour_rules() -> None:
    assert VALIDATOR_VERSION == "v23"


@pytest.mark.parametrize(("hours", "expected"), [(36, ["CLASS_HOUR_LIMIT"]), (35, [])])
def test_r01_week_limit(hours: int, expected: list[str]) -> None:
    days = (MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY)
    per_day = [ALL_DAY] * 4 + [ALL_DAY[: hours - 32]]
    lessons = _lessons(*((10, day, indexes) for day, indexes in zip(days, per_day, strict=True)))

    assert _codes(lessons, ClassHourRules(max_week_minutes=2100)) == expected


@pytest.mark.parametrize(("hours", "expected"), [(8, ["CLASS_HOUR_LIMIT"]), (7, [])])
def test_r02_day_limit(hours: int, expected: list[str]) -> None:
    lessons = _lessons((10, MONDAY, ALL_DAY[:hours]))

    assert _codes(lessons, ClassHourRules(max_day_minutes=420)) == expected


def test_r04_two_last_hours_stay_on_one_day_as_an_exception() -> None:
    lessons = _lessons((10, MONDAY, (0, 1)))

    assert _codes(lessons, SHORT_RULES) == []
    assert schedule_exceptions(_snapshot(lessons, SHORT_RULES), CandidateSchedule(lessons)) == (
        ScheduleException("SHORT_DAY", 10, MONDAY, 120),
    )


@pytest.mark.parametrize(
    ("monday", "expected"),
    [((0, 1, 2, 3, 5), ["SHORT_DAY"]), ((0, 1, 2, 3, 5, 6), []), ((0, 1, 2, 3), [])],
)
def test_r05_each_of_two_shifts_needs_two_hours(monday, expected) -> None:
    lessons = _lessons((10, MONDAY, monday), (10, TUESDAY, (0, 1, 2)))

    assert _codes(lessons, SHORT_RULES) == expected


@pytest.mark.parametrize(
    ("monday", "expected"),
    [((0, 1, 2, 6, 7), ["CLASS_LUNCH"]), ((0, 1, 2, 5, 6), [])],
)
def test_r06_lunch_skips_at_most_two_hours(monday, expected) -> None:
    assert _codes(_lessons((10, MONDAY, monday)), SHORT_RULES) == expected


def test_both_turns_taken_refuse_the_day() -> None:
    lessons = _lessons((10, MONDAY, (2, 3, 4, 5)))

    assert _codes(lessons, ClassHourRules(lunch_turns=TURNS_IN_FIRST)) == ["CLASS_LUNCH"]


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        ((420, 2100), []),
        ((419, 2100), ["CLASS_HOUR_LIMIT"] * 5),
        ((420, 2099), ["CLASS_HOUR_LIMIT"]),
    ],
)
def test_r30_limits_add_both_buildings(limits, expected) -> None:
    days = (MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY)
    lessons = _lessons(*((12, day, ALL_DAY[:7]) for day in days))

    assert _codes(lessons, ClassHourRules(*limits)) == expected


LUNCH = LunchRule(time(12, 0), time(14, 30), 60)


def test_r31_turns_replace_the_school_window_only_in_their_building() -> None:
    rules = ClassHourRules(lunch_turns=TURNS_IN_FIRST)
    no_break_in_second = _lessons((11, MONDAY, (2, 3, 4)))
    both_turns_in_first = _lessons((10, MONDAY, (3, 4)))

    lunch_missed = ["LUNCH_BREAK_VIOLATION"] * 2  # the class and its teacher
    assert _codes(no_break_in_second, rules, lunch_rule=LUNCH) == lunch_missed
    assert _codes(no_break_in_second, ClassHourRules(), lunch_rule=LUNCH) == lunch_missed
    # The teacher keeps the school window; the class follows its building's turns.
    report = _report(both_turns_in_first, rules, lunch_rule=LUNCH)
    assert [(row.code.value, row.resource_type) for row in report.violations] == [
        ("LUNCH_BREAK_VIOLATION", "teacher"),
        ("CLASS_LUNCH", "class"),
    ]


@pytest.mark.parametrize(("hours", "expected"), [(2, (DayReason.SHORT_DAY,)), (3, ())])
def test_r43_a_group_day_needs_three_other_hours(hours: int, expected) -> None:
    shape = DayShape(short_day=SHORT, group=((0, 60), (60, 120)))

    assert day_reasons(list(FIRST_GRID[:hours]), FIRST_GRID, shape) == expected


def test_r42_a_school_with_only_blocks_keeps_its_serialized_and_cache_forms() -> None:
    block = AssignmentBlock(10, _period(MONDAY, 1, 540, tagged=False))
    rules = SchoolRuleSet.of((block,), ClassHourRules())
    text = f"10:{block.period.start_utc.isoformat()}-{block.period.end_utc.isoformat()}"

    assert rules.class_hours is None
    assert list(rules.to_dict()) == ["assignment_blocks"]
    assert rules.cache_text() == hashlib.sha256(text.encode()).hexdigest()
    assert SchoolRuleSet.of((), ClassHourRules()) is None


def test_r42_a_school_without_class_hours_keeps_its_snapshot_form_and_report() -> None:
    lessons = _lessons((10, MONDAY, (0,)), (11, TUESDAY, (1, 2)))
    snapshot = _snapshot(lessons, ClassHourRules())
    form = snapshot_to_dict(snapshot)

    assert form == snapshot_to_dict(replace(snapshot, school_rules=None))
    assert "school_rules" not in form
    assert snapshot_from_dict(form).school_rules is None
    assert _report(lessons, ClassHourRules()).valid
    assert _exceptions(lessons, ClassHourRules()) == []


def test_class_hours_round_trip_through_the_serialized_form() -> None:
    rules = SchoolRuleSet.of((), ClassHourRules(420, 2100, SHORT, TURNS_IN_FIRST))

    assert SchoolRuleSet.from_dict(rules.to_dict()) == rules
    assert rules.cache_text() != SchoolRuleSet.of((), ClassHourRules(420)).cache_text()


def test_only_a_day_with_a_new_lesson_is_reported() -> None:
    rules = ClassHourRules(max_day_minutes=60, max_week_minutes=60)
    lessons = _lessons((10, MONDAY, (0, 1)))

    assert _codes(lessons, rules, protected_lessons=lessons) == []
    assert _codes(lessons, rules, protected_lessons=lessons[:1]) == ["CLASS_HOUR_LIMIT"] * 2


def test_short_day_is_accepted_when_the_day_already_has_a_protected_lesson() -> None:
    lessons = _lessons((10, MONDAY, (0, 1)), (10, TUESDAY, (0, 1, 2)))

    assert _codes(lessons, SHORT_RULES, protected_lessons=lessons[:1]) == []
    assert _exceptions(lessons, SHORT_RULES, protected_lessons=lessons[:1]) == [(10, MONDAY, 120)]


def _closed_except_first_hour(first_day: date) -> tuple[Unavailability, ...]:
    days = (first_day + timedelta(days=i) for i in range(30))
    return tuple(
        Unavailability(UnavailableResource.CLASS, 10, _period(day, 1, start))
        for day in days
        for start, _ in FIRST_GRID[1:]
    )


def test_short_days_are_accepted_when_no_later_day_can_be_compliant() -> None:
    lessons = _lessons((10, THURSDAY, (0,)), (10, FRIDAY, (0,)), (10, ORIGIN + timedelta(7), (0,)))
    closed = _closed_except_first_hour(THURSDAY)

    assert _codes(lessons, SHORT_RULES, unavailable=closed) == []
    assert [row[1] for row in _exceptions(lessons, SHORT_RULES, unavailable=closed)] == [
        THURSDAY,
        FRIDAY,
        ORIGIN + timedelta(7),
    ]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # Every later day is closed but one, and that one is closed by something else.
        ({}, ["SHORT_DAY"]),
        ({"blocked_dates": frozenset({ORIGIN + timedelta(8)})}, []),
        ({"protected_dates": frozenset({ORIGIN + timedelta(8)})}, []),
        ({"blocks": True}, []),
    ],
)
def test_a_later_day_that_the_class_cannot_use_does_not_refuse_a_short_day(
    changes, expected
) -> None:
    lessons = _lessons((10, THURSDAY, (0,)), (10, FRIDAY, (0,)), (10, ORIGIN + timedelta(7), (0,)))
    later = ORIGIN + timedelta(8)
    closed = tuple(
        row for row in _closed_except_first_hour(THURSDAY) if row.period.school_date != later
    )
    if changes.pop("blocks", False):
        blocks = tuple(
            AssignmentBlock(10, _period(later, 1, start, tagged=False)) for start, _ in FIRST_GRID
        )
        changes["school_rules"] = SchoolRuleSet.of(blocks, SHORT_RULES)

    assert _codes(lessons, SHORT_RULES, unavailable=closed, **changes) == expected


def test_a_day_that_already_started_may_stay_short() -> None:
    lessons = _lessons((10, MONDAY, (0, 1)), (10, TUESDAY, (0, 1, 2)))
    first, second = (row.period.start_utc for row in lessons[:2])

    assert _codes(lessons, SHORT_RULES, now_utc=first - timedelta(hours=1)) == ["SHORT_DAY"]
    # The rest of a started day cannot change either; only the short day matters here.
    started = _codes(lessons, SHORT_RULES, now_utc=first + (second - first) / 2)
    assert "SHORT_DAY" not in started


def test_a_joint_lesson_counts_once_for_each_class() -> None:
    lessons = _lessons((10, MONDAY, (0, 1)))
    snapshot = _snapshot(lessons, ClassHourRules(max_day_minutes=60))
    joint = tuple(replace(row, class_ids=(10, 11)) for row in snapshot.assignments)

    report = validate_candidate(replace(snapshot, assignments=joint), CandidateSchedule(lessons))

    over = [row for row in report.violations if row.code.value == "CLASS_HOUR_LIMIT"]
    assert [row.resource_id for row in over] == [10, 11]
    assert all("120 minutes" in row.message for row in over)


def test_day_breaches_count_the_week_above_its_limit() -> None:
    lessons = _lessons((10, MONDAY, (0, 1)), (10, TUESDAY, (0,)))
    snapshot = _snapshot(lessons, ClassHourRules(max_week_minutes=60))

    assert day_rule_breaches(snapshot, lessons, MONDAY) == Counter(
        {(ValidationViolationCode.CLASS_HOUR_LIMIT, "class", 10): 180}
    )


def test_short_day_is_refused_while_a_later_day_can_be_compliant() -> None:
    lessons = _lessons((10, THURSDAY, (0,)), (10, FRIDAY, (0,)), (10, ORIGIN + timedelta(7), (0,)))
    closed = tuple(
        row
        for row in _closed_except_first_hour(THURSDAY)
        if row.period.school_date != ORIGIN + timedelta(8)
    )

    # Friday and Monday have fewer than three hours left (a); Thursday has three.
    assert _codes(lessons, SHORT_RULES, unavailable=closed) == ["SHORT_DAY"]


def test_day_breaches_count_caps_and_turns_but_not_short_days() -> None:
    lessons = _lessons((10, MONDAY, (3, 4)))
    snapshot = _snapshot(lessons, ClassHourRules(60, None, SHORT, TURNS_IN_FIRST))

    breaches = day_rule_breaches(snapshot, lessons, MONDAY)

    assert breaches == Counter(
        {
            (ValidationViolationCode.CLASS_HOUR_LIMIT, "class", 10): 120,
            (ValidationViolationCode.CLASS_LUNCH, "class", 10): 1,
        }
    )


def _unplaced(lessons, rules, *, minutes=60, **changes):
    entry = UnplacedModule(10, 10, minutes)
    snapshot = _snapshot(lessons, rules, extra=(entry,), **changes)
    candidate = CandidateSchedule(lessons, unplaced=(entry,))
    periods = tuple(_period(day, 1, start) for day in (MONDAY,) for start, _ in FIRST_GRID)
    return snapshot, candidate, periods


@pytest.mark.parametrize(
    ("lessons", "rules", "cause"),
    [
        (
            ((10, MONDAY, (0, 1)),),
            ClassHourRules(max_week_minutes=120),
            DiagnosisCode.CLASS_HOUR_LIMIT,
        ),
        # Only the other turn is left free on Monday.
        (
            ((10, MONDAY, (0, 1, 2, 3, 5, 6, 7)),),
            ClassHourRules(lunch_turns=TURNS_IN_FIRST),
            DiagnosisCode.CLASS_LUNCH,
        ),
        (((10, TUESDAY, (0, 1, 2)),), SHORT_RULES, DiagnosisCode.SHORT_DAY),
    ],
)
def test_unplaced_hours_name_the_class_rule_that_refuses_them(lessons, rules, cause) -> None:
    snapshot, candidate, periods = _unplaced(_lessons(*lessons), rules)

    assert unplaced_cause_map(snapshot, candidate, periods) == {(10, 10): cause}
    assert [row.code for row in diagnose_partial(snapshot, candidate, periods)] == [cause]


@pytest.mark.parametrize(
    ("minutes", "monday", "cause"),
    [
        # Monday is free and four hours make a full day: the short day refuses nothing.
        (240, range(8), DiagnosisCode.INSUFFICIENT_INTERSECTION),
        (120, range(8), DiagnosisCode.SHORT_DAY),
        # Two hours before lunch and two after: only the four together make a full day.
        (180, (1, 2, 4, 5), DiagnosisCode.SHORT_DAY),
        (240, (1, 2, 4, 5), DiagnosisCode.INSUFFICIENT_INTERSECTION),
        # Four hours are missing, but no day has room for more than two of them.
        (240, (0, 1), DiagnosisCode.SHORT_DAY),
    ],
)
def test_the_short_day_is_the_cause_only_when_the_missing_hours_cannot_fill_a_day(
    minutes, monday, cause
) -> None:
    given = _lessons((10, TUESDAY, (0, 1, 2)))
    snapshot, candidate, _ = _unplaced(given, SHORT_RULES, minutes=minutes)
    free = [(MONDAY, index) for index in monday] + [(WEDNESDAY, 0), (THURSDAY, 0)]
    periods = tuple(
        _period(day, 1, FIRST_GRID[index][0])
        for day, index in [*free, *((TUESDAY, index) for index in range(3))]
    )

    assert unplaced_cause_map(snapshot, candidate, periods) == {(10, 10): cause}


def test_the_day_that_the_missing_hours_fill_keeps_the_hours_already_given() -> None:
    # One hour is given on Monday morning. Three afternoon hours alone would make a
    # full day, but with the given hour they always leave a morning of one hour.
    given = _lessons((10, MONDAY, (0,)))
    rules = ClassHourRules(short_day=SHORT)
    snapshot, candidate, _ = _unplaced(given, rules, minutes=180, lunch_rule=LUNCH)
    periods = tuple(_period(MONDAY, 1, FIRST_GRID[index][0]) for index in (0, 4, 5, 6, 7))

    assert unplaced_cause_map(snapshot, candidate, periods) == {(10, 10): DiagnosisCode.SHORT_DAY}
