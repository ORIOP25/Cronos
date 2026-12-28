"""W27: a day swap moves the published lessons themselves, one for one.

Decision of 22 December 2026: the lessons pass to the new day, also inside the
stability window, and nothing else new enters the window.
"""

import random
from dataclasses import replace
from datetime import UTC, datetime, time
from functools import cache
from itertools import combinations, permutations

import pytest

from app.scheduler.application.publishing import build_diff
from app.scheduler.composition import repair_published_schedule
from app.scheduler.domain.block_shape import AssignmentShape, BlockRules
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    HomeRoom,
    LunchRule,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.class_day_gaps import class_day_gap_minutes
from app.scheduler.domain.day_swap import (
    DaySwap,
    relocate_swapped_lessons,
    swap_gaps,
)
from app.scheduler.domain.priorities import school_priority_weights
from app.scheduler.domain.projection import ModuleSlice
from app.scheduler.domain.role_capacity import TeacherRole
from app.scheduler.domain.rule_primitives import GroupLesson, SchoolRuleSet, SimultaneousLimit
from app.scheduler.domain.rule_shortfalls import ScheduleException, schedule_exceptions
from app.scheduler.infrastructure.rule_translation import translate_rules
from app.scheduler.infrastructure.snapshot import _reproject_baseline, recovery_policy
from tests.unit.test_scheduler_school_rules_v1 import (
    B1,
    B2,
    HALF_EIGHT,
    NINE,
    NINE_FORTY,
    TEN_TEN,
    _marks,
    assignment,
    day,
    period,
    scope,
    snapshot,
    swap,
)

ELEVEN, HALF_TWELVE = time(11, 20), time(12, 30)
B1_STARTS = (NINE, TEN_TEN, ELEVEN, HALF_TWELVE)
B2_STARTS = (HALF_EIGHT, NINE_FORTY)
MONDAY, TUESDAY, WEDNESDAY, THURSDAY = 7, 8, 9, 10  # second week
LATER_MONDAY = 14
BEFORE_ALL = datetime(2026, 9, 21, 5, tzinfo=UTC)
WINDOW = tuple(day(offset) for offset in (0, 1, 2, 3, 4, 7, 8, 9, 10, 11))


def lesson(number, identity, offset, start=NINE, *, building=B1, position=0, room=None, **fields):
    fields.setdefault("credit_minutes", 60)
    return ScheduledLesson(
        lesson_id=number,
        assignment_id=identity,
        period=period(offset, start, building),
        room_id=room or identity,
        slices=(ModuleSlice(number, identity, position * 60, fields["credit_minutes"]),),
        **fields,
    )


def school(assignments=None, *, marked=(MONDAY,), b2_marked=(TUESDAY,), **kwargs):
    """Teacher 1: class 1 in building 1, class 2 in building 2, teacher 2 elsewhere."""
    periods = tuple(
        period(week * 7 + weekday, start, building)
        for week in range(3)
        for weekday in range(5)
        for building, starts in ((B1, B1_STARTS), (B2, B2_STARTS))
        for start in starts
    )
    assignments = assignments or [assignment(1, minutes=4 * 60)]
    classes = {row for unit in assignments for row in unit.class_ids}
    target = snapshot(
        periods,
        assignments,
        class_building_ids={row: B2 if row == 2 else B1 for row in classes},
        now_utc=kwargs.pop("now_utc", BEFORE_ALL),
        **kwargs,
    )
    marks = (marked, b2_marked)
    return target, periods, marks


def relocate(
    built, published, *, sources=(MONDAY,), buildings=(), teachers=(1,), released=(), given=None
):
    """Translate the swaps to Wednesday, apply the marks and relocate.

    ``released`` lists the lessons the configuration already ruled out where they are.
    """
    target, periods, (marked, b2_marked) = built
    rules = [
        swap(day(row), day(WEDNESDAY), teachers=teachers, buildings=buildings) for row in sources
    ]
    effects = translate_rules(rules, scope(target, periods))
    cells = {(B1, row % 7, start): (1,) for row in marked for start in B1_STARTS} | {
        (B2, row % 7, start): (1,) for row in b2_marked for start in B2_STARTS
    }
    marks = _marks(periods, cells, swapped_days=effects.swapped_days)
    history = [
        Unavailability.physical(UnavailableResource.CLASS, class_id, row)
        for (class_id, _), rows in (given or {}).items()
        for row in rows
    ]
    target = replace(
        target, unavailable=(*target.unavailable, *marks, *effects.unavailable, *history)
    )
    staying = [row for row in published if row.lesson_id not in released]
    moves = relocate_swapped_lessons(
        target, published, staying, effects.swaps, periods, (), given or {}
    )
    return target, moves


def places(moves):
    return {
        number: (row.period.school_date, row.period.start_local, row.room_id)
        for number, row in moves.items()
    }


def on(offset, start, room=1):
    return (day(offset), start, room)


def four_on_monday():
    return [
        lesson(number, 1, MONDAY, start, position=number - 1)
        for number, start in enumerate(B1_STARTS, start=1)
    ]


def test_every_lesson_of_the_old_day_takes_the_same_hour_of_the_new_one():
    published = four_on_monday()

    _, moves = relocate(school(), published)

    assert places(moves) == {
        number: on(WEDNESDAY, start) for number, start in enumerate(B1_STARTS, start=1)
    }
    moved = moves[1]
    assert (moved.lesson_id, moved.assignment_id, moved.credit_minutes) == (1, 1, 60)


def test_unplaced_hours_of_the_assignment_never_add_lessons_to_the_new_day():
    built = school([assignment(1, minutes=40 * 60)])

    _, moves = relocate(built, four_on_monday()[:2])

    assert sorted(moves) == [1, 2]


def test_a_class_busy_at_that_hour_sends_the_lesson_to_another_marked_hour():
    built = school([assignment(1, minutes=60), assignment(3, teacher=2)])
    published = [lesson(1, 1, MONDAY), lesson(2, 3, WEDNESDAY)]

    _, moves = relocate(built, published)

    assert places(moves) == {1: on(WEDNESDAY, TEN_TEN)}


def test_a_lesson_without_a_free_hour_stays_out():
    built = school([assignment(1, minutes=60), assignment(3, teacher=2, minutes=4 * 60)])
    published = [lesson(1, 1, MONDAY)] + [
        lesson(number, 3, WEDNESDAY, start, position=number - 2)
        for number, start in enumerate(B1_STARTS, start=2)
    ]

    _, moves = relocate(built, published)

    assert moves == {}


def test_a_busy_room_gives_another_eligible_room_and_the_home_room_first():
    shared = replace(assignment(1, minutes=60), eligible_room_ids=frozenset({1, 8, 9}))
    other = replace(assignment(2, classes=(3,), teacher=2), eligible_room_ids=frozenset({1}))
    built = school([shared, other], home_rooms=(HomeRoom(1, 9),))
    published = [lesson(1, 1, MONDAY), lesson(2, 2, WEDNESDAY, room=1)]

    _, moves = relocate(built, published)

    assert places(moves) == {1: on(WEDNESDAY, NINE, 9)}


def test_a_lesson_already_given_does_not_move():
    built = school(now_utc=datetime(2026, 9, 28, 8, 30, tzinfo=UTC))  # Monday 09:30 local
    published = four_on_monday()[:2]

    _, moves = relocate(built, published)

    assert places(moves) == {2: on(WEDNESDAY, TEN_TEN)}


def test_a_lesson_a_substitute_holds_does_not_move():
    _, moves = relocate(school(), [lesson(1, 1, MONDAY, teacher_id=2)])

    assert moves == {}


def test_a_building_the_swap_does_not_reach_reads_the_marks_of_the_new_day():
    published = [lesson(1, 1, MONDAY)]

    _, unmarked = relocate(school(), published, buildings=(B2,))
    _, marked = relocate(school(marked=(MONDAY, WEDNESDAY)), published, buildings=(B2,))

    assert unmarked == {}
    assert places(marked) == {1: on(WEDNESDAY, NINE)}


def _travel_school(**kwargs):
    units = [assignment(1, minutes=60), assignment(2, classes=(2,))]
    return school(units, travel_minutes=90, **kwargs)


def test_an_hour_that_breaks_travel_between_buildings_is_not_taken():
    published = [lesson(1, 1, MONDAY), lesson(2, 2, WEDNESDAY, HALF_EIGHT, building=B2)]

    _, moves = relocate(_travel_school(), published)

    # 09:00 overlaps and 10:10 leaves 40 minutes to travel.
    assert places(moves) == {1: on(WEDNESDAY, ELEVEN)}


def test_a_lesson_that_would_break_the_teacher_presence_stays_out():
    rule = TeacherPresenceRule(1, minimum_minutes=180, max_gap_minutes=0)
    built = school(teacher_presence=(rule,))

    _, moves = relocate(built, [lesson(1, 1, MONDAY)])

    assert moves == {}


def test_presence_is_judged_on_the_whole_day_that_arrives():
    rule = TeacherPresenceRule(1, minimum_minutes=120, max_gap_minutes=10)
    built = school(teacher_presence=(rule,))

    _, moves = relocate(built, four_on_monday()[:2])

    assert sorted(moves) == [1, 2]


def test_a_move_ahead_of_a_predecessor_unit_is_not_made():
    units = [assignment(1, minutes=60), assignment(3, teacher=2)]
    published = [lesson(1, 3, THURSDAY), lesson(2, 1, LATER_MONDAY)]

    built = school(units, precedences=((3, 1),))
    _, moves = relocate(built, published, sources=(LATER_MONDAY,))
    free = school(units)
    _, without_order = relocate(free, published, sources=(LATER_MONDAY,))

    assert moves == {}
    assert sorted(without_order) == [2]


def test_a_partial_lesson_never_moves_ahead_of_a_full_one():
    built = school([assignment(1, minutes=90)])
    published = [
        lesson(1, 1, THURSDAY),
        lesson(2, 1, LATER_MONDAY, position=1, credit_minutes=30),
    ]

    _, moves = relocate(built, published, sources=(LATER_MONDAY,))

    assert moves == {}


def test_two_swaps_into_one_day_share_its_hours():
    published = [lesson(1, 1, MONDAY), lesson(2, 1, THURSDAY, position=1)]

    _, moves = relocate(school(), published, sources=(MONDAY, THURSDAY))

    assert places(moves) == {1: on(WEDNESDAY, NINE), 2: on(WEDNESDAY, TEN_TEN)}


def test_a_swap_does_not_publish_a_simultaneous_limit_breach_of_another_teacher():
    units = [
        assignment(1, minutes=60),
        assignment(3, classes=(3,), teacher=2, subject=10, minutes=60),
    ]
    rules = SchoolRuleSet(simultaneous_limits=(SimultaneousLimit((1, 3), (day(WEDNESDAY),), 1),))
    built = school(units, school_rules=rules)
    published = [
        lesson(1, 1, MONDAY, NINE),
        lesson(2, 3, WEDNESDAY, NINE),
    ]

    _, moves = relocate(built, published)

    assert moves[1].period.school_date == day(WEDNESDAY)
    assert moves[1].period.start_local != NINE


def test_a_swap_leaves_a_lesson_out_when_every_hour_breaks_the_simultaneous_limit():
    units = [
        assignment(1, minutes=60),
        assignment(3, classes=(3,), teacher=2, subject=10, minutes=4 * 60),
    ]
    rules = SchoolRuleSet(simultaneous_limits=(SimultaneousLimit((1, 3), (day(WEDNESDAY),), 1),))
    built = school(units, school_rules=rules)
    published = [lesson(1, 1, MONDAY, NINE)] + [
        lesson(number, 3, WEDNESDAY, start, position=number - 2)
        for number, start in enumerate(B1_STARTS, start=2)
    ]

    _, moves = relocate(built, published)

    assert moves == {}


def test_a_holiday_on_the_new_day_leaves_the_lessons_out():
    target, periods, marks = school()
    holiday = (replace(target, blocked_dates=frozenset({day(WEDNESDAY)})), periods, marks)

    _, moves = relocate(holiday, four_on_monday())

    assert moves == {}


def test_a_joint_lesson_moves_once_when_every_class_is_free():
    units = [
        assignment(1, classes=(1, 3), minutes=60),
        assignment(4, classes=(3,), teacher=2),
    ]
    published = [lesson(1, 1, MONDAY, class_ids=(1, 3)), lesson(2, 4, WEDNESDAY)]

    _, moves = relocate(school(units), published)

    assert places(moves) == {1: on(WEDNESDAY, TEN_TEN)}


def _room_one_taken_on_wednesday():
    return [
        lesson(10 + index, 3, WEDNESDAY, start, position=index, room=1)
        for index, start in enumerate(B1_STARTS)
    ]


def test_a_unit_does_not_move_while_its_predecessor_has_no_place():
    units = [
        assignment(1, minutes=60),
        assignment(2, classes=(1,), minutes=60),
        assignment(3, classes=(3,), teacher=2, minutes=4 * 60),
    ]
    published = [lesson(1, 1, MONDAY), lesson(2, 2, MONDAY, TEN_TEN)]

    _, moves = relocate(
        school(units, precedences=((1, 2),)), published + _room_one_taken_on_wednesday()
    )

    assert moves == {}


def test_a_unit_waits_for_predecessor_hours_that_are_not_published():
    units = [assignment(1, teacher=2, minutes=120), assignment(2, minutes=60)]
    published = [lesson(1, 1, TUESDAY), lesson(2, 2, LATER_MONDAY)]
    built = school(units, precedences=((1, 2),))

    _, moves = relocate(built, published, sources=(LATER_MONDAY,))

    assert moves == {}


def test_opposite_swaps_trade_their_hours():
    periods = (period(MONDAY), period(WEDNESDAY))
    target = snapshot(periods, [assignment(1), assignment(2, teacher=2)], now_utc=BEFORE_ALL)
    published = [
        replace(lesson(1, 1, MONDAY), period=periods[0]),
        replace(lesson(2, 2, WEDNESDAY), period=periods[1]),
    ]
    swaps = [DaySwap(1, periods[0], day(WEDNESDAY)), DaySwap(2, periods[1], day(MONDAY))]

    moves = relocate_swapped_lessons(target, published, published, swaps, periods)

    assert places(moves) == {1: on(WEDNESDAY, NINE), 2: on(MONDAY, NINE, 2)}


def test_a_lesson_without_a_place_does_not_multiply_the_search():
    """Nine lessons, twelve hours and one class busy all day: without a bound it never ends."""
    hours = [time(hour) for hour in range(8, 20)]
    old_day, new_day = ([period(offset, hour) for hour in hours] for offset in (MONDAY, WEDNESDAY))
    units = [
        assignment(1, minutes=8 * 60),
        assignment(2, classes=(2,)),
        assignment(3, classes=(2,), teacher=2, minutes=12 * 60),
    ]
    target = snapshot([*old_day, *new_day], units, now_utc=BEFORE_ALL)
    published = [
        replace(lesson(number, 1 if number < 9 else 2, MONDAY), period=old_day[number - 1])
        for number in range(1, 10)
    ] + [
        replace(lesson(20 + number, 3, WEDNESDAY), period=row) for number, row in enumerate(new_day)
    ]
    last = old_day[-1]
    whole_day = replace(old_day[0], end_local=last.end_local, end_utc=last.end_utc)

    moves = relocate_swapped_lessons(
        target,
        published,
        published,
        [DaySwap(1, whole_day, day(WEDNESDAY))],
        [*old_day, *new_day],
    )

    assert sorted(moves) == list(range(1, 9))


@pytest.mark.parametrize(
    "presence", [(), (TeacherPresenceRule(1, False, 120, 60),)], ids=["no_rule", "presence"]
)
def test_one_lesson_that_order_refuses_does_not_hold_the_others(presence):
    """Eight lessons: the first belongs to a unit whose successor stays on Tuesday."""
    hours = [time(hour) for hour in range(8, 20)]
    old_day, tuesday, new_day = (
        [period(offset, hour) for hour in hours] for offset in (MONDAY, TUESDAY, WEDNESDAY)
    )
    units = [assignment(1), assignment(2, minutes=7 * 60), assignment(3, teacher=2)]
    target = snapshot(
        [*old_day, *tuesday, *new_day],
        units,
        now_utc=BEFORE_ALL,
        precedences=((1, 3),),
        teacher_presence=presence,
    )
    published = [
        replace(lesson(number, 1 if number == 1 else 2, MONDAY), period=old_day[number - 1])
        for number in range(1, 9)
    ] + [replace(lesson(20, 3, TUESDAY), period=tuesday[0])]
    whole_day = replace(old_day[0], end_local=old_day[-1].end_local, end_utc=old_day[-1].end_utc)

    moves = relocate_swapped_lessons(
        target,
        published,
        published,
        [DaySwap(1, whole_day, day(WEDNESDAY))],
        [*old_day, *tuesday, *new_day],
    )

    assert sorted(moves) == list(range(2, 9))


def test_a_lesson_left_behind_never_moves_ahead_of_its_predecessor_later():
    """The lunch hour leaves one lesson out; going again must not put it before unit 1."""
    hours = [time(hour) for hour in range(8, 12)]
    old_day, new_day = ([period(offset, hour) for hour in hours] for offset in (MONDAY, WEDNESDAY))
    units = [
        assignment(1),
        assignment(2, classes=(2,), minutes=120),
        assignment(3, teacher=2),
    ]
    target = snapshot(
        [*old_day, *new_day],
        units,
        now_utc=BEFORE_ALL,
        precedences=((1, 2),),
        lunch_rule=LunchRule(time(9), time(11), 60),
    )
    published = [
        replace(lesson(1, 1, MONDAY), period=old_day[1]),
        replace(lesson(2, 2, MONDAY), period=old_day[2]),
        replace(lesson(3, 2, MONDAY, position=1), period=old_day[3]),
        replace(lesson(4, 3, WEDNESDAY), period=new_day[0]),
    ]
    whole_day = replace(old_day[0], end_local=old_day[-1].end_local, end_utc=old_day[-1].end_utc)

    moves = relocate_swapped_lessons(
        target,
        published,
        published,
        [DaySwap(1, whole_day, day(WEDNESDAY))],
        [*old_day, *new_day],
    )

    assert {row.period.start_local for row in moves.values()} == {time(9), time(11)}


def test_a_unit_may_move_later_while_predecessor_hours_are_not_published():
    units = [assignment(1, teacher=2, minutes=120), assignment(2, minutes=60)]
    published = [lesson(1, 1, 0), lesson(2, 2, MONDAY)]

    _, moves = relocate(school(units, precedences=((1, 2),)), published)

    assert sorted(moves) == [2]


def test_a_curriculum_with_less_hours_than_published_moves_nothing():
    _, moves = relocate(school([assignment(1, minutes=60)]), four_on_monday()[:2])

    assert moves == {}


@pytest.mark.parametrize("released", [(), (1,)], ids=["outside_window", "inside_window"])
def test_a_unit_follows_the_predecessor_that_another_teacher_moves(released):
    units = [assignment(1, teacher=2, minutes=60), assignment(2, minutes=60)]
    published = [lesson(1, 1, MONDAY), lesson(2, 2, MONDAY, TEN_TEN)]

    _, moves = relocate(
        school(units, precedences=((1, 2),)), published, teachers=(1, 2), released=released
    )

    assert places(moves) == {1: on(WEDNESDAY, NINE), 2: on(WEDNESDAY, TEN_TEN, 2)}


def test_a_unit_waits_for_a_predecessor_released_for_another_reason():
    units = [assignment(1, teacher=2, minutes=60), assignment(2, minutes=60)]
    published = [lesson(1, 1, TUESDAY), lesson(2, 2, THURSDAY)]
    built = school(units, marked=(THURSDAY,), precedences=((1, 2),))

    _, moves = relocate(built, published, sources=(THURSDAY,), released=(1,))

    assert moves == {}


def test_a_partial_lesson_waits_for_an_earlier_lesson_still_to_be_placed():
    built = school([assignment(1, minutes=90)], marked=(THURSDAY,))
    published = [
        lesson(1, 1, TUESDAY),
        lesson(2, 1, THURSDAY, position=1, credit_minutes=30),
    ]

    _, moves = relocate(built, published, sources=(THURSDAY,), released=(1,))

    assert moves == {}


@pytest.mark.parametrize(
    ("source", "moved"), [(MONDAY, [1]), (LATER_MONDAY, [])], ids=["same_week", "another_week"]
)
def test_a_week_above_the_role_cap_takes_no_more_minutes(source, moved):
    # The grid offers 1 400 minutes a week and the role keeps 1 340: the cap is 60.
    built = school(
        [assignment(1, minutes=4 * 60)],
        teacher_roles=(TeacherRole(1, 1, 1340 * 40),),
        role_weeks_per_year=40,
        role_margin_percent=0,
    )
    published = [
        lesson(1, 1, source),
        lesson(2, 1, TUESDAY, position=1),
        lesson(3, 1, THURSDAY, position=2),
    ]

    _, moves = relocate(built, published, sources=(source,))

    assert sorted(moves) == moved


def test_the_approver_sees_a_moved_joint_lesson_once_for_each_class():
    units = [assignment(1, classes=(1, 3), minutes=60)]
    published = lesson(1, 1, MONDAY, class_ids=(1, 3))
    target, moves = relocate(school(units), [published])
    moved = moves[1]
    loaded = replace(
        target,
        baseline_lessons=(moved,),
        protected_lessons=(moved,),
        relocated_from={1: published},
    )

    diff = build_diff(loaded, CandidateSchedule((moved,)))

    assert [(row["change_type"], row["class_id"]) for row in diff["physical"]] == [
        ("MOVED", 1),
        ("MOVED", 3),
    ]
    assert diff["counts"]["moved"] == 1


# ------------------------------------------------------------------ engine, two buildings


def _engine_school(source, *, required_hours):
    """Teacher 1 leaves ``source`` for Wednesday; marks of Monday exist only in building 1.

    Teacher 1 also teaches class 2 in building 2 on Tuesdays. Assignment 1 has two
    published lessons on ``source`` and one more on the third Thursday.
    """
    units = [
        assignment(1, minutes=required_hours * 60),
        assignment(2, classes=(2,), minutes=60),
        assignment(3, classes=(3,), teacher=2, minutes=60),
    ]
    # Building 1 is marked on Mondays and on the Thursday of the last lesson.
    built = school(units, marked=(source, 17))
    published = [
        lesson(1, 2, TUESDAY, HALF_EIGHT, building=B2),
        lesson(2, 3, WEDNESDAY),
        lesson(3, 1, source),
        lesson(4, 1, source, TEN_TEN, position=1),
        lesson(5, 1, 17, position=2),
    ]
    target, moves = relocate(built, published, sources=(source,))
    return target, built[1], published, moves


def _loaded(target, published, moves, source):
    """What the loader hands the engine: moved, released and reprojected."""
    staying = tuple(
        moves.get(row.lesson_id, row)
        for row in published
        if row.lesson_id in moves
        or not (row.period.school_date == day(source) and day(source) in WINDOW)
    )
    baseline = _reproject_baseline(
        staying,
        {row.assignment_id: row for row in target.assignments},
        {},
        now_utc=BEFORE_ALL,
        protected_dates=frozenset(WINDOW),
    )
    return replace(
        target,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        baseline_lessons=baseline,
        protected_lessons=tuple(row for row in baseline if row.period.school_date in WINDOW),
        protected_dates=frozenset(WINDOW),
        active_version_id=1,
        priority_weights=school_priority_weights(None),
    )


def _in_window(lessons):
    return {
        (row.lesson_id, row.period.school_date, row.period.start_local, row.room_id)
        for row in lessons
        if row.period.school_date in WINDOW
    }


@pytest.mark.parametrize("required_hours", [3, 60], ids=["complete", "partial"])
@pytest.mark.parametrize("source", [MONDAY, LATER_MONDAY], ids=["from_inside", "from_outside"])
def test_an_update_adds_only_the_swapped_lessons_to_the_window(source, required_hours):
    target, periods, published, moves = _engine_school(source, required_hours=required_hours)
    assert sorted(moves) == [3, 4]
    loaded = _loaded(target, published, moves, source)

    result = repair_published_schedule(
        loaded,
        periods,
        CandidateSchedule(loaded.baseline_lessons),
        recovery_policy(loaded),
        time_limit_seconds=20,
        allow_partial=True,
    )

    assert result.report is not None, (result.outcome, result.message, result.diagnoses)
    assert result.report.valid, result.report.violations
    assert (result.outcome == "COMPLETE") is (required_hours == 3), result.message
    untouched = [row for row in published if row.lesson_id in (1, 2)]
    assert _in_window(result.candidate.lessons) == _in_window(untouched) | {
        (3, day(WEDNESDAY), NINE, 1),
        (4, day(WEDNESDAY), TEN_TEN, 1),
    }
    assert not [
        row
        for row in result.candidate.lessons
        if row.period.school_date == day(source) and row.assignment_id == 1
    ]


def test_an_unfinished_concentrated_class_does_not_hold_the_next_one() -> None:
    """S11: concentration orders lessons; it does not ask the earlier class to be complete."""
    rules = BlockRules(
        (AssignmentShape(1, concentrated=True), AssignmentShape(3, concentrated=True))
    )
    built = school(
        [assignment(1, minutes=4 * 60), assignment(3, classes=(3,), minutes=40 * 60)],
        marked=(MONDAY, THURSDAY),
        school_rules=SchoolRuleSet.of((), block_rules=rules),
    )
    published = [lesson(1, 1, MONDAY), lesson(2, 3, THURSDAY)]

    _, moves = relocate(built, published, sources=(THURSDAY,))

    assert places(moves) == {2: on(WEDNESDAY, NINE, 3)}


def test_a_swap_keeps_off_the_protected_hour_of_a_student_group():
    periods = (period(MONDAY), period(WEDNESDAY), period(WEDNESDAY, TEN_TEN))
    target = snapshot(
        periods,
        [assignment(1)],
        now_utc=BEFORE_ALL,
        protected_dates=frozenset({day(WEDNESDAY)}),
    )
    published = [replace(lesson(1, 1, MONDAY), period=periods[0])]
    swaps = [DaySwap(1, periods[0], day(WEDNESDAY))]
    group = GroupLesson(1, 9, 9, periods[1], (1,))

    moves = relocate_swapped_lessons(target, published, published, swaps, periods, (group,))

    assert places(moves) == {1: on(WEDNESDAY, TEN_TEN)}


# ------------------------------------------------------------------ class gaps (W18)


def _swap_result(built, published, *, released=(), given=None, removed=()):
    """``released`` leave for another cause; the solver takes away the ``removed`` ones."""
    given = given or {}
    target, moves = relocate(built, published, released=released, given=given)
    swaps = [
        DaySwap(1, row.period, day(WEDNESDAY))
        for row in published
        if row.assignment_id == 1 and row.period.school_date == day(MONDAY)
    ]
    staying = [row for row in published if row.lesson_id not in released]
    arranged = [moves.get(row.lesson_id, row) for row in staying]
    found = swap_gaps(target, published, staying, arranged, swaps, built[1], (), given)
    after = CandidateSchedule(tuple(row for row in arranged if row.lesson_id not in removed))
    return places(moves), schedule_exceptions(replace(target, swap_gaps=found), after)


@pytest.mark.parametrize(
    ("busy_teacher", "start", "exceptions"),
    [
        (False, TEN_TEN, ()),
        # At 10:10 the teacher has another class: only 09:00 and 12:30 are left.
        (True, NINE, (ScheduleException("SWAP_GAP", 1, day(WEDNESDAY), 60),)),
    ],
    ids=["another_hour_opens_no_gap", "only_hours_that_open_one"],
)
def test_r43_a_swap_takes_the_hour_that_opens_no_gap_or_says_it(busy_teacher, start, exceptions):
    units = [
        assignment(1, minutes=60),
        assignment(3, teacher=2, minutes=60),
        assignment(4, classes=(3,), minutes=60),
    ]
    published = [lesson(1, 1, MONDAY), lesson(2, 3, WEDNESDAY, ELEVEN)]
    if busy_teacher:
        published.append(lesson(3, 4, WEDNESDAY, TEN_TEN))
        # The class has its own lesson at 12:30, so 09:00 is the only hour.
        units.append(assignment(5, teacher=2, minutes=60))
        published.append(lesson(4, 5, WEDNESDAY, HALF_TWELVE))

    moved, found = _swap_result(school(units), published)

    assert moved == {1: on(WEDNESDAY, start)}
    assert found == exceptions


def test_a_swap_says_the_gap_that_it_leaves_on_the_old_day():
    units = [assignment(1, minutes=60), assignment(3, teacher=2, minutes=2 * 60)]
    published = [
        lesson(1, 3, MONDAY),
        lesson(2, 1, MONDAY, TEN_TEN),
        lesson(3, 3, MONDAY, ELEVEN, position=1),
    ]

    _, found = _swap_result(school(units), published)

    assert found == (ScheduleException("SWAP_GAP", 1, day(MONDAY), 60),)


def test_a_swap_counts_the_lessons_that_already_have_a_record():
    """The lesson at 11:20 has a logged absence that a substitute covers: no plan holds it."""
    units = [assignment(1, minutes=60), assignment(3, teacher=2, minutes=60)]
    given = {(1, day(WEDNESDAY)): [period(WEDNESDAY, ELEVEN, B1)]}

    assert _swap_result(school(units), [lesson(1, 1, MONDAY)], given=given) == (
        {1: on(WEDNESDAY, TEN_TEN)},
        (),
    )
    # At 10:10 and at 12:30 the teacher has another class.
    units.append(assignment(4, classes=(3,), minutes=2 * 60))
    published = [
        lesson(1, 1, MONDAY),
        lesson(2, 4, WEDNESDAY, TEN_TEN),
        lesson(3, 4, WEDNESDAY, HALF_TWELVE, position=1),
    ]
    assert _swap_result(school(units), published, given=given) == (
        {1: on(WEDNESDAY, NINE)},
        (ScheduleException("SWAP_GAP", 1, day(WEDNESDAY), 60),),
    )


@pytest.mark.parametrize("cause", ["released", "removed"])
def test_a_gap_of_another_cause_is_not_of_the_swap(cause):
    """Wednesday 9:00, 10:10 and 11:20: the 10:10 lesson leaves, and not by the swap."""
    units = [
        assignment(1, minutes=60),
        assignment(3, teacher=2, minutes=2 * 60),
        assignment(5, teacher=3, minutes=60),
        assignment(4, classes=(3,), minutes=60),
    ]
    published = [
        lesson(1, 1, MONDAY),
        lesson(2, 3, WEDNESDAY),
        lesson(3, 5, WEDNESDAY, TEN_TEN),
        lesson(4, 3, WEDNESDAY, ELEVEN, position=1),
        lesson(5, 4, WEDNESDAY, TEN_TEN),
    ]

    moved, found = _swap_result(school(units), published, **{cause: (3,)})

    assert moved == {1: on(WEDNESDAY, HALF_TWELVE)}
    assert found == ()


def test_the_hour_without_a_gap_still_obeys_every_rule():
    """At 10:10 a limit of simultaneous lessons is already full."""
    units = [
        assignment(1, minutes=60),
        assignment(3, teacher=2, minutes=2 * 60),
        assignment(4, classes=(3,), teacher=4, minutes=60),
    ]
    limit = SimultaneousLimit((1, 4), (day(WEDNESDAY),), 1)
    published = [
        lesson(1, 1, MONDAY, HALF_TWELVE),
        lesson(2, 3, WEDNESDAY),
        lesson(3, 3, WEDNESDAY, ELEVEN, position=1),
        lesson(4, 4, WEDNESDAY, TEN_TEN),
    ]
    built = school(units, school_rules=SchoolRuleSet(simultaneous_limits=(limit,)))

    _, moves = relocate(built, published)

    assert places(moves) == {1: on(WEDNESDAY, HALF_TWELVE)}


def test_the_exception_has_only_the_minutes_that_the_swap_opened():
    """The swap opens an hour on Monday; the generation then takes another lesson away."""
    units = [assignment(1, minutes=60), assignment(3, teacher=2, minutes=3 * 60)]
    published = [
        lesson(1, 3, MONDAY),
        lesson(2, 1, MONDAY, TEN_TEN),
        lesson(3, 3, MONDAY, ELEVEN, position=1),
        lesson(4, 3, MONDAY, HALF_TWELVE, position=2),
    ]

    _, found = _swap_result(school(units), published, removed=(3,))

    assert found == (ScheduleException("SWAP_GAP", 1, day(MONDAY), 60),)


def test_two_swaps_into_one_day_never_take_the_hour_that_the_other_needs():
    """Teacher 1 closes the gap at 10:10, the only hour that teacher 2 has."""
    units = [
        assignment(1, minutes=60),
        assignment(2, teacher=2, minutes=60),
        assignment(3, teacher=3, minutes=60),
        assignment(4, classes=(3,), teacher=2, minutes=3 * 60),
    ]
    published = [
        lesson(1, 1, MONDAY, ELEVEN),
        lesson(2, 2, MONDAY, TEN_TEN),
        lesson(3, 3, WEDNESDAY),
        *(
            lesson(4 + n, 4, WEDNESDAY, start, position=n)
            for n, start in enumerate((NINE, ELEVEN, HALF_TWELVE))
        ),
    ]

    _, moves = relocate(school(units), published, teachers=(1, 2))

    assert places(moves) == {1: on(WEDNESDAY, ELEVEN), 2: on(WEDNESDAY, TEN_TEN, 2)}


LONG_DAY = tuple(time(hour) for hour in (8, 9, 10, 11, 12, 14, 15, 16, 17))


def _long_day(monkeypatch, monday, busy):
    """Teacher 1 has ``monday`` (hour, class); ``busy`` holds the Wednesday of each class."""
    monkeypatch.setitem(globals(), "B1_STARTS", LONG_DAY)
    units, published, given = [], [], {}
    for order, (class_id, hours) in enumerate(busy.items()):
        units.append(assignment(class_id * 10, classes=(class_id,), minutes=9 * 60))
        units.append(
            assignment(class_id * 10 + 1, teacher=2 + order, classes=(class_id,), minutes=9 * 60)
        )
        given[class_id] = 0
        published += [
            lesson(100 * class_id + n, class_id * 10 + 1, WEDNESDAY, time(hour), position=n)
            for n, hour in enumerate(hours)
        ]
    for number, (hour, class_id) in enumerate(monday, 1):
        published.append(
            lesson(number, class_id * 10, MONDAY, time(hour), position=given[class_id])
        )
        given[class_id] += 1
    return relocate(school(units), published)


def test_a_full_day_still_finds_the_hours_without_a_gap(monkeypatch):
    _, moves = _long_day(monkeypatch, [(hour, 1) for hour in (9, 10, 12, 14, 15)], {1: (16,)})

    assert sorted(row.period.start_local.hour for row in moves.values()) == [10, 11, 12, 14, 15]


def test_the_search_for_fewer_gaps_never_moves_fewer_lessons(monkeypatch):
    monday = [(8, 1), (9, 4), (10, 4), (11, 4), (12, 5), (14, 4), (15, 3), (16, 5), (17, 5)]
    busy = {
        1: (8, 10, 12, 14, 17),
        3: (8, 9, 10, 11, 12, 15, 17),
        4: (8, 9, 10, 11),
        5: (8, 10, 11, 12, 14, 16, 17),
    }

    _, moves = _long_day(monkeypatch, monday, busy)

    assert len(moves) == 7


@pytest.mark.parametrize("seed", range(20))
def test_no_other_arrangement_of_several_classes_opens_fewer_gaps(seed, monkeypatch):
    rng = random.Random(seed)
    classes = (1, 3, 4)
    monday = [(hour.hour, rng.choice(classes)) for hour in sorted(rng.sample(LONG_DAY, 4))]
    busy = {row: sorted(hour.hour for hour in rng.sample(LONG_DAY, 3)) for row in classes}

    target, moves = _long_day(monkeypatch, monday, busy)

    @cache
    def minutes(class_id, hours):
        rows = [period(WEDNESDAY, time(hour), B1) for hour in (*busy[class_id], *hours)]
        return class_day_gap_minutes(target, class_id, day(WEDNESDAY), rows)

    def gaps(hours):
        return sum(
            minutes(
                row,
                frozenset(hour for hour, (_, own) in zip(hours, monday, strict=True) if own == row),
            )
            for row in classes
        )

    assert len(moves) == len(monday)
    chosen = [moves[number].period.start_local.hour for number in range(1, len(monday) + 1)]
    assert gaps(chosen) == min(
        gaps(hours)
        for hours in permutations([row.hour for row in LONG_DAY], len(monday))
        if all(hour not in busy[own] for hour, (_, own) in zip(hours, monday, strict=True))
    )


@pytest.mark.parametrize("seed", range(60))
def test_no_other_position_of_as_many_lessons_opens_fewer_gaps(seed):
    """Against every combination of hours, on a random Wednesday of the class."""
    rng = random.Random(seed)
    units = [assignment(1, minutes=2 * 60), assignment(3, teacher=2, minutes=3 * 60)]
    starts = B1_STARTS
    here = rng.sample(starts, rng.randint(1, 2))
    there = rng.sample(starts, rng.randint(1, 3))
    published = [
        *(lesson(n, 1, MONDAY, row, position=n - 1) for n, row in enumerate(here, 1)),
        *(lesson(9 + n, 3, WEDNESDAY, row, position=n) for n, row in enumerate(there)),
    ]
    target, moves = relocate(school(units), published)

    def gap(chosen):
        return class_day_gap_minutes(
            target, 1, day(WEDNESDAY), [period(WEDNESDAY, row, B1) for row in (*there, *chosen)]
        )

    free = [row for row in starts if row not in there]
    size = min(len(free), len(here))
    assert len(moves) == size
    fewest = min(gap(rows) for rows in combinations(free, size))
    assert gap([row.period.start_local for row in moves.values()]) == fewest
