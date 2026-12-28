"""The judge of the lessons moved, created and removed by hand (F5-I01, W02, W06, W12)."""

import random
from dataclasses import replace
from datetime import UTC, datetime, time
from itertools import count

import pytest

from app.scheduler.domain.block_shape import AssignmentShape, BlockRules
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    HomeRoom,
    LunchRule,
    ScheduledLesson,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import ValidationViolationCode, validate_candidate
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.manual_edit import HandEditor, Lock, Notice, Occupied, Refusal
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.rule_primitives import (
    ClassHourRules,
    GroupLesson,
    ModuleHold,
    Pin,
    SchoolRuleSet,
    SimultaneousLimit,
    TeacherWeekLimit,
)
from tests.unit.test_scheduler_school_rules_v1 import day, period, snapshot

B1, B2 = 1, 2
HOURS = {
    B1: (time(8), time(9), time(10), time(11), time(12), time(13), time(14), time(15)),
    B2: (time(8, 30), time(9, 30), time(10, 30), time(11, 30), time(13, 30), time(14, 30)),
}
WEEK = tuple(period(offset, start, B1) for offset in range(5) for start in HOURS[B1])
FAR_PAST = datetime(2026, 9, 1, tzinfo=UTC)
Code = ValidationViolationCode


def unit(identity, *, classes=(1,), teacher=1, rooms=None, minutes=(10 * 60,)):
    return Assignment(
        identity,
        classes,
        10 + identity,
        teacher,
        frozenset(rooms or {identity}),
        tuple(
            ModuleRequirement(identity * 10 + order, order, length)
            for order, length in enumerate(minutes, 1)
        ),
    )


def lesson(number, assignment, slot, *, room=None, credit=None):
    return ScheduledLesson(
        lesson_id=number,
        assignment_id=assignment.assignment_id,
        period=slot,
        room_id=room or min(assignment.eligible_room_ids),
        credit_minutes=credit or slot.duration_minutes,
        slices=(),
        class_ids=assignment.class_ids,
    )


def timetable(units, lessons, *, slots=WEEK, **fields):
    """A published timetable, with the modules that each lesson gives."""
    fields.setdefault("now_utc", FAR_PAST)
    target = snapshot(slots, units, **fields)
    editor = HandEditor(target)
    rows = []
    for row in units:
        own = [item for item in lessons if item.assignment_id == row.assignment_id]
        pieces = editor.slices(row.assignment_id, own)
        rows += [
            replace(item, slices=tuple(p for p in pieces if p.lesson_id == item.lesson_id))
            for item in own
        ]
    return replace(target, baseline_lessons=tuple(rows))


def move(target, number, slot, *, room=None):
    before = next(row for row in target.baseline_lessons if row.lesson_id == number)
    after = replace(before, period=slot, room_id=room or before.room_id)
    return HandEditor(target).judge(before, after)


def at(offset, hour):
    return period(offset, time(hour), B1)


# ------------------------------------------------------------ the same answer as the engine


def candidate_of(target, lessons):
    """The whole timetable as the engine writes it: modules given out, hours left listed."""
    editor = HandEditor(target)
    rows, unplaced = [], []
    for unit_ in target.assignments:
        own = [row for row in lessons if row.assignment_id == unit_.assignment_id]
        pieces = editor.slices(unit_.assignment_id, own)
        rows += [
            replace(row, slices=tuple(p for p in pieces if p.lesson_id == row.lesson_id))
            for row in own
        ]
        unplaced += editor.unplaced(unit_.assignment_id, own)
    return CandidateSchedule(tuple(rows), unplaced=tuple(unplaced))


def engine_refuses(target, lessons):
    """The codes of the validator, without the ones where the edit is stricter by decision."""
    report = validate_candidate(target, candidate_of(target, lessons))
    return {row.code for row in report.violations} - {Code.SHORT_DAY}


def with_last_hours(target, lessons):
    """The same timetable when the last lesson of each unit completes it with half an hour."""
    rows = []
    for unit_ in target.assignments:
        own = sorted(
            (row for row in lessons if row.assignment_id == unit_.assignment_id),
            key=lambda row: row.period.start_utc,
        )
        if own:
            own[-1] = replace(own[-1], credit_minutes=30)
            given = sum(row.credit_minutes for row in own)
            left = replace(
                unit_, modules=(ModuleRequirement(unit_.assignment_id * 10 + 1, 1, given),)
            )
            unit_ = left
        rows.append((unit_, own))
    units = tuple(row[0] for row in rows)
    rules = replace(target.school_rules, module_holds=())
    whole = replace(target, assignments=units, school_rules=rules, baseline_lessons=())
    lessons = [row for _unit, own in rows for row in own]
    return replace(whole, baseline_lessons=candidate_of(whole, lessons).lessons)


def random_school(rng):
    """Two buildings, a teacher in both, a joint lesson and most kinds of rule."""
    units = [
        unit(1, classes=(1,), teacher=1, rooms={1, 2}, minutes=(180, 180)),
        unit(2, classes=(1,), teacher=2, rooms={1, 2}, minutes=(300,)),
        unit(3, classes=(1, 2), teacher=3, rooms={2, 3}, minutes=(240,)),
        unit(4, classes=(2,), teacher=2, rooms={3}, minutes=(360,)),
        unit(5, classes=(3,), teacher=1, rooms={4}, minutes=(300,)),
        unit(6, classes=(3,), teacher=4, rooms={4, 5}, minutes=(300,)),
        unit(7, classes=(2,), teacher=5, rooms={1, 3}, minutes=(200,)),
    ]
    slots = tuple(
        period(week * 7 + offset, start, building)
        for week in range(2)
        for offset in range(5)
        for building, starts in HOURS.items()
        for start in starts
    )
    days = tuple(sorted({row.school_date for row in slots}))
    rules = SchoolRuleSet(
        class_hours=ClassHourRules(max_day_minutes=5 * 60, max_week_minutes=18 * 60),
        block_rules=BlockRules(
            (
                AssignmentShape(2, block_max=120, day_max=120),
                AssignmentShape(4, block_min=120, day_max=180),
                AssignmentShape(6, single_shift=True),
            )
        ),
        teacher_limits=(TeacherWeekLimit(2, days[:5], max_minutes=6 * 60, max_days=4),),
        module_holds=(ModuleHold(1, 12, days[:4]),),
        simultaneous_limits=(SimultaneousLimit((1, 4, 6), days, 2),),
    )
    unavailable = tuple(
        Unavailability.physical(resource, identity, rng.choice(slots))
        for resource, identity in (
            *((UnavailableResource.TEACHER, row) for row in (1, 2, 3, 4)),
            *((UnavailableResource.CLASS, row) for row in (1, 2, 3)),
            *((UnavailableResource.ROOM, row) for row in (1, 3, 4)),
        )
    )
    return snapshot(
        slots,
        units,
        now_utc=slots[3].start_utc,
        unavailable=unavailable,
        precedences=((2, 7),),
        class_building_ids={1: B1, 2: B1, 3: B2},
        room_building={1: B1, 2: B1, 3: B1, 4: B2, 5: B2},
        building_grid={B1: B1, B2: B2},
        travel_minutes=30,
        lunch_rule=LunchRule(time(12), time(14, 30), 60),
        teacher_presence=(TeacherPresenceRule(3, True, 120, 120),),
        class_blocked_dates={2: frozenset({rng.choice(days)})},
        school_rules=rules,
    ), slots


def random_timetable(rng):
    """Lessons that the validator accepts, added one or two at a time."""
    target, slots = random_school(rng)
    open_slots = [row for row in slots if row.start_utc > target.now_utc]
    numbers = count(1)
    lessons = []
    for _ in range(90):
        unit_ = rng.choice(target.assignments)
        placed = sum(r.credit_minutes for r in lessons if r.assignment_id == unit_.assignment_id)
        missing = sum(row.required_minutes for row in unit_.modules) - placed
        first = rng.choice(open_slots)
        size = rng.choice((1, 2))
        block = [
            row
            for row in open_slots
            if row.school_date == first.school_date
            and row.building_id == first.building_id
            and row.start_utc >= first.start_utc
        ][:size]
        new = []
        for slot in block:
            if missing >= 60:
                room = rng.choice(sorted(unit_.eligible_room_ids))
                new.append(lesson(next(numbers), unit_, slot, room=room))
                missing -= 60
        if new and not engine_refuses(target, [*lessons, *new]):
            lessons += new
    return replace(target, baseline_lessons=candidate_of(target, lessons).lessons), slots


@pytest.mark.parametrize("seed", range(6))
def test_f5_r05_an_edit_is_accepted_exactly_when_the_engine_accepts_the_timetable(seed):
    rng = random.Random(seed)
    target, slots = random_timetable(rng)
    editor = HandEditor(target)
    lessons = target.baseline_lessons
    assert len(lessons) > 8
    assert not engine_refuses(target, lessons)
    answers = {"move": [], "create": [], "remove": []}

    for _ in range(60):
        kind = rng.choice(("move", "move", "create"))
        unit_ = rng.choice(target.assignments)
        before = rng.choice(lessons)
        if kind == "move":
            unit_ = editor.assignments[before.assignment_id]
        room = rng.choice(sorted(unit_.eligible_room_ids))
        # One time in ten of the other building, which is never possible.
        own = target.class_building_ids[unit_.class_ids[0]]
        building = own if rng.random() < 0.9 else B1 + B2 - own
        slot = rng.choice([row for row in slots if row.building_id == building])
        if kind == "move":
            after = replace(before, period=slot, room_id=room)
            rest = [row for row in lessons if row is not before]
        else:
            missing = editor.missing_minutes(unit_.assignment_id)
            if missing <= 0:
                continue
            before, rest = None, list(lessons)
            after = lesson(999, unit_, slot, room=room, credit=min(60, missing))
        verdict = editor.judge(before, after)
        if verdict.refusals == (Refusal.SHORT_DAY,):
            continue
        found = engine_refuses(target, [*rest, after])
        assert verdict.accepted == (not found), (kind, verdict, found, before, after)
        answers[kind].append(verdict.accepted)
    for before in lessons:
        verdict = editor.judge(before, None)
        found = engine_refuses(target, [row for row in lessons if row is not before])
        assert verdict.accepted == (not found), (verdict, found, before)
        answers["remove"].append(verdict.accepted)

    assert any(answers["move"]) or any(answers["create"])
    assert not all(answers["move"])


# ------------------------------------------------------------------------- one reason each


def refusals_of(verdict):
    return list(verdict.refusals)


def test_f5_r04_the_teacher_is_busy():
    units = [unit(1), unit(2, classes=(2,))]
    target = timetable(units, [lesson(1, units[0], at(0, 9)), lesson(2, units[1], at(1, 9))])

    assert refusals_of(move(target, 1, at(1, 9))) == [Refusal.TEACHER_BUSY]
    assert move(target, 1, at(1, 10)).accepted


def test_a_refusal_lists_every_reason_and_the_class_comes_first():
    units = [unit(1), unit(2, teacher=1, rooms={1})]
    target = timetable(units, [lesson(1, units[0], at(0, 9)), lesson(2, units[1], at(1, 9))])

    assert refusals_of(move(target, 1, at(1, 9))) == [
        Refusal.CLASS_BUSY,
        Refusal.TEACHER_BUSY,
        Refusal.NO_ROOM,
    ]


def test_the_list_offers_another_room_and_says_it():
    units = [unit(1, rooms={1, 7}), unit(2, classes=(2,), teacher=2, rooms={1})]
    target = timetable(units, [lesson(1, units[0], at(0, 9)), lesson(2, units[1], at(1, 9))])

    [place] = HandEditor(target).places(target.baseline_lessons[0], [at(1, 9)])

    assert (place.lesson.room_id, place.verdict.notices) == (7, (Notice.OTHER_ROOM,))
    # Asked for the busy room, the writing refuses what the list did not offer.
    assert refusals_of(move(target, 1, at(1, 9), room=1)) == [Refusal.NO_ROOM]


def test_the_list_has_only_the_other_hours_of_the_grid_of_the_class():
    units = [unit(1)]
    target = timetable(units, [lesson(1, units[0], at(0, 9))])

    places = HandEditor(target).places(target.baseline_lessons[0], WEEK)

    assert [row.period for row in places] == [row for row in WEEK if row != at(0, 9)]
    assert all(row.verdict.accepted for row in places)


def two_buildings(gap_minutes):
    units = [
        unit(1, teacher=1, rooms={1}),
        unit(2, classes=(3,), teacher=1, rooms={4}),
    ]
    slots = tuple(
        period(offset, start, building)
        for offset in range(5)
        for building, starts in HOURS.items()
        for start in starts
    )
    lessons = [
        lesson(1, units[0], period(0, time(8), B1)),
        lesson(2, units[1], period(1, time(10, 30), B2)),
    ]
    return timetable(
        units,
        lessons,
        slots=slots,
        class_building_ids={1: B1, 3: B2},
        room_building={1: B1, 4: B2},
        building_grid={B1: B1, B2: B2},
        travel_minutes=gap_minutes,
    ), slots


def test_f5_r06_no_time_to_change_building():
    target, _ = two_buildings(gap_minutes=40)

    # Tuesday 9:00 to 10:00 in one building, 10:30 in the other: half an hour.
    assert refusals_of(move(target, 1, at(1, 9))) == [Refusal.TRAVEL]
    assert move(target, 1, at(1, 8)).accepted


def test_f5_r36_only_the_hours_of_the_grid_of_the_class():
    target, slots = two_buildings(gap_minutes=30)

    places = HandEditor(target).places(target.baseline_lessons[1], slots)

    assert {row.period.building_id for row in places} == {B2}
    assert refusals_of(move(target, 2, at(2, 9), room=4))[0] is Refusal.OUT_OF_CALENDAR


def test_f5_r07_a_lesson_of_the_past_and_an_hour_of_the_past():
    units = [unit(1)]
    now = at(1, 9).start_utc
    lessons = [lesson(1, units[0], at(0, 9)), lesson(2, units[0], at(3, 9))]
    target = timetable(units, lessons, now_utc=now)
    editor = HandEditor(target)

    assert editor.lock(lessons[0]) is Lock.STARTED
    assert editor.lock(lessons[1]) is None
    assert refusals_of(move(target, 2, at(0, 10))) == [Refusal.PAST]
    # A lesson that starts now already started.
    assert refusals_of(move(target, 2, at(1, 9))) == [Refusal.PAST]


def test_f5_r27_the_stability_window_does_not_stop_a_person():
    units = [unit(1)]
    lessons = [lesson(1, units[0], at(1, 9))]
    target = timetable(units, lessons, now_utc=at(0, 9).start_utc)
    window = frozenset(day(offset) for offset in range(5))
    target = replace(target, protected_dates=window, protected_lessons=target.baseline_lessons)

    assert HandEditor(target).lock(target.baseline_lessons[0]) is None
    assert move(target, 1, at(2, 9)).accepted


def short_day_school():
    """A class day needs three hours, or none."""
    units = [unit(1), unit(2, teacher=2)]
    lessons = [
        *(lesson(n, units[0], at(0, hour)) for n, hour in enumerate((8, 9, 10), 1)),
        *(lesson(10 + n, units[1], at(1, hour)) for n, hour in enumerate((8, 9, 10, 11), 1)),
    ]
    rules = SchoolRuleSet(class_hours=ClassHourRules(short_day=ShortDay(180)))
    return timetable(units, lessons, school_rules=rules, class_building_ids={1: B1})


def test_f5_r25_a_day_below_the_minimum_refuses_the_move_and_warns_on_a_removal():
    target = short_day_school()
    editor = HandEditor(target)
    first = target.baseline_lessons[0]

    verdict = move(target, 1, at(1, 12))
    assert refusals_of(verdict) == [Refusal.SHORT_DAY]
    moved = [replace(first, period=at(1, 12)), *target.baseline_lessons[1:]]
    report = validate_candidate(target, candidate_of(target, moved))
    assert Code.SHORT_DAY in {row.code for row in report.violations}

    assert editor.judge(first, None).accepted
    assert Notice.SHORT_DAY in editor.judge(first, None).notices
    # A day that is long enough gives one away, and an empty day would be too short.
    assert move(target, 11, at(0, 11)).accepted
    assert refusals_of(move(target, 11, at(2, 9))) == [Refusal.SHORT_DAY]


def test_f5_r29_a_joint_lesson_needs_every_class_free():
    units = [unit(1, classes=(1, 2, 3)), unit(2, classes=(3,), teacher=2)]
    target = timetable(units, [lesson(1, units[0], at(0, 9)), lesson(2, units[1], at(1, 9))])

    assert refusals_of(move(target, 1, at(1, 9))) == [Refusal.CLASS_BUSY]
    assert move(target, 1, at(1, 10)).accepted


def test_f5_r34_a_lesson_with_fewer_hours_left_is_partial_and_the_last_one():
    units = [unit(1, minutes=(90,))]
    target = timetable(units, [lesson(1, units[0], at(2, 9))])
    editor = HandEditor(target)

    before, after = (editor.offer(1, slot, 99) for slot in (at(1, 9), at(3, 9)))

    assert before.verdict.refusals == (Refusal.MODULE_ORDER,)
    assert after.lesson.credit_minutes == 30
    # The hours of the other lesson do not grow with a credit that the client chose.
    wrong = replace(after.lesson, credit_minutes=60)
    assert refusals_of(editor.judge(None, wrong)) == [Refusal.INVALID]


def test_a_partial_lesson_stays_the_last_one_when_lessons_move():
    units = [unit(1, minutes=(90,))]
    lessons = [lesson(1, units[0], at(1, 9)), lesson(2, units[0], at(2, 9), credit=30)]
    target = timetable(units, lessons)

    assert refusals_of(move(target, 1, at(3, 9))) == [Refusal.MODULE_ORDER]
    assert refusals_of(move(target, 2, at(0, 9))) == [Refusal.MODULE_ORDER]
    assert move(target, 2, at(4, 9)).accepted


def test_f5_i03_no_lesson_without_hours_left():
    units = [unit(1, minutes=(60,)), unit(2, teacher=2, minutes=(60,))]
    target = timetable(units, [lesson(1, units[0], at(0, 9))])

    editor = HandEditor(target)
    offers = [editor.offer(identity, at(1, 9), 99) for identity in (1, 2)]

    assert [row.verdict.refusals for row in offers] == [(Refusal.NO_HOURS_LEFT,), ()]


def test_f5_r35_no_lesson_on_a_day_of_the_internship():
    units = [unit(1)]
    target = timetable(
        units,
        [lesson(1, units[0], at(0, 9))],
        class_blocked_dates={1: frozenset({day(3)})},
    )

    assert refusals_of(move(target, 1, at(3, 9))) == [Refusal.OUT_OF_CALENDAR]
    offer = HandEditor(target).offer(1, at(3, 9), 99)
    assert offer.verdict.refusals == (Refusal.OUT_OF_CALENDAR,)


def test_another_length_is_another_lesson():
    units = [unit(1)]
    long = normalize_period(day(1), time(9), time(10, 30), "Europe/Lisbon", B1)
    target = timetable(units, [lesson(1, units[0], at(0, 9))])

    assert refusals_of(move(target, 1, long)) == [Refusal.OTHER_LENGTH]


def test_a_unit_keeps_its_order_with_the_one_before():
    units = [unit(1, minutes=(120,)), unit(2, minutes=(60,))]
    lessons = [
        lesson(1, units[0], at(0, 9)),
        lesson(2, units[0], at(1, 9)),
        lesson(3, units[1], at(2, 9)),
    ]
    target = timetable(units, lessons, precedences=((1, 2),))

    assert refusals_of(move(target, 3, at(1, 8))) == [Refusal.MODULE_ORDER]
    assert refusals_of(move(target, 1, at(3, 9))) == [Refusal.MODULE_ORDER]
    # Without that lesson the second unit would run before the first one is complete.
    assert refusals_of(HandEditor(target).judge(lessons[0], None)) == [Refusal.MODULE_ORDER]
    assert HandEditor(target).judge(lessons[2], None).accepted


def test_a_group_lesson_makes_the_class_busy_and_a_long_day_only_warns():
    units = [unit(1), unit(2, teacher=2)]
    group = GroupLesson(5, 9, 9, at(1, 10), (1,))
    rules = SchoolRuleSet(class_hours=ClassHourRules(max_day_minutes=180), group_lessons=(group,))
    lessons = [
        lesson(1, units[0], at(0, 9)),
        lesson(2, units[1], at(1, 8)),
        lesson(3, units[1], at(1, 9)),
    ]
    busy = Unavailability.physical(UnavailableResource.CLASS, 1, group.period)
    target = timetable(units, lessons, school_rules=rules, unavailable=(busy,))

    assert refusals_of(move(target, 1, at(1, 10))) == [Refusal.CLASS_BUSY]
    # Three lessons plus the group: more than three hours for the students of the group.
    verdict = move(target, 1, at(1, 11))
    assert (verdict.accepted, verdict.notices) == (True, (Notice.GROUP_DAY_HOURS,))


def test_a_lesson_that_the_plan_no_longer_holds_still_occupies_its_hour():
    units = [unit(1)]
    target = timetable(units, [lesson(1, units[0], at(0, 9))])
    left = [
        Occupied(90, at(1, 9), teacher_id=9, room_id=9, class_ids=(1,)),
        Occupied(91, at(1, 10), teacher_id=1, room_id=9, class_ids=(9,)),
        Occupied(92, at(1, 11), teacher_id=9, room_id=1, class_ids=(9,)),
    ]

    places = HandEditor(target, left).places(
        target.baseline_lessons[0], [at(1, h) for h in range(9, 13)]
    )

    assert [row.verdict.refusals for row in places] == [
        (Refusal.CLASS_BUSY,),
        (Refusal.TEACHER_BUSY,),
        (Refusal.NO_ROOM,),
        (),
    ]


def test_f5_d17_a_preference_warns_and_does_not_refuse():
    units = [unit(1), unit(2, teacher=2)]
    lessons = [lesson(1, units[0], at(1, 9)), lesson(2, units[1], at(0, 9))]
    discouraged = Unavailability(UnavailableResource.TEACHER, 1, at(0, 11))
    target = timetable(units, lessons, soft_unavailable=(discouraged,))

    verdict = move(target, 1, at(0, 11))

    assert (verdict.accepted, verdict.notices) == (
        True,
        (Notice.TEACHER_DISCOURAGED, Notice.CLASS_GAP),
    )


def test_a_lesson_with_an_hour_marked_by_a_rule_is_locked():
    units = [unit(1)]
    lessons = [lesson(1, units[0], at(0, 9)), lesson(2, units[0], at(1, 9))]
    rules = SchoolRuleSet(pins=(Pin((1,), (at(0, 9),), 1),))
    target = timetable(units, lessons, school_rules=rules)

    editor = HandEditor(target)

    assert [editor.lock(row) for row in lessons] == [Lock.FIXED_TIME, None]


def test_the_home_room_comes_before_any_other():
    units = [unit(1, rooms={1, 2, 3})]
    target = timetable([units[0]], [], home_rooms=(HomeRoom(1, 3),))

    offer = HandEditor(target).offer(1, at(0, 9), 99)

    assert offer.lesson.room_id == 3


def test_the_modules_and_the_hours_left_follow_the_lessons():
    units = [unit(1, minutes=(60, 120))]
    lessons = [lesson(n, units[0], at(n, 9)) for n in (1, 2, 3)]
    target = timetable(units, lessons)
    editor = HandEditor(target)

    left = editor.after_edit(lessons[0], None)

    assert [(row.lesson_id, row.module_id) for row in editor.slices(1, left)] == [(2, 11), (3, 12)]
    assert [(row.module_id, row.minutes) for row in editor.unplaced(1, left)] == [(12, 60)]


# ------------------------------------------------------------------ units with every hour placed


@pytest.mark.parametrize("seed", range(3))
def test_a_removal_may_leave_a_partial_lesson_that_the_next_generation_completes(seed):
    """The only answer of a removal that differs from the validator, and it is declared."""
    target, _slots = random_timetable(random.Random(seed))
    target = with_last_hours(target, target.baseline_lessons)
    editor, lessons = HandEditor(target), target.baseline_lessons
    assert not engine_refuses(target, lessons)
    partial = 0

    for before in lessons:
        found = engine_refuses(target, [row for row in lessons if row is not before])
        assert editor.judge(before, None).accepted == (not found - {Code.PARTIAL_CREDIT_VIOLATION})
        partial += Code.PARTIAL_CREDIT_VIOLATION in found

    assert partial


def test_only_a_restored_lesson_keeps_a_smaller_credit():
    units = [unit(1, minutes=(90,))]
    target = timetable(units, [])
    back = lesson(2, units[0], at(1, 9), credit=30)
    editor = HandEditor(target)

    assert refusals_of(editor.judge(None, back)) == [Refusal.INVALID]
    assert editor.judge(None, back, restoring=True).accepted
    more = replace(back, credit_minutes=60)
    small = timetable([unit(1, minutes=(30,))], [])
    assert refusals_of(HandEditor(small).judge(None, more, restoring=True)) == [Refusal.INVALID]


# ------------------------------------------------------------------ rules with their own answer


def test_a_module_held_by_a_rule_never_falls_on_its_days():
    units = [unit(1, minutes=(60, 60))]
    hold = ModuleHold(1, 12, (day(0), day(1)))
    lessons = [lesson(1, units[0], at(0, 9)), lesson(2, units[0], at(3, 9))]
    target = timetable(units, lessons, school_rules=SchoolRuleSet(module_holds=(hold,)))

    # The first lesson after the other one gives the second module, on a free day.
    assert move(target, 1, at(4, 9)).accepted
    # The other lesson keeps the second module, now on a day that holds it.
    assert refusals_of(move(target, 2, at(1, 9))) == [Refusal.SCHOOL_RULE]


def test_the_classes_of_a_concentrated_subject_keep_their_order():
    units = [unit(1, minutes=(60,)), unit(2, classes=(2,), minutes=(60,))]
    units[1] = replace(units[1], subject_id=units[0].subject_id)
    rules = SchoolRuleSet(
        block_rules=BlockRules(
            (AssignmentShape(1, concentrated=True), AssignmentShape(2, concentrated=True))
        )
    )
    lessons = [lesson(1, units[0], at(0, 9)), lesson(2, units[1], at(2, 9))]
    target = timetable(units, lessons, school_rules=rules)

    assert refusals_of(move(target, 1, at(3, 9))) == [Refusal.MODULE_ORDER]
    assert move(target, 1, at(1, 9)).accepted


def test_a_recorded_lesson_leaves_a_shared_room_free():
    units = [unit(1)]
    left = [Occupied(90, at(1, 9), teacher_id=9, room_id=1, class_ids=(9,))]
    target = timetable(units, [lesson(1, units[0], at(0, 9))])
    row = target.baseline_lessons[0]
    after = replace(row, period=at(1, 9))

    assert refusals_of(HandEditor(target, left).judge(row, after)) == [Refusal.NO_ROOM]
    shared = replace(target, shared_room_ids=frozenset({1}))
    assert HandEditor(shared, left).judge(row, after).accepted


def test_the_teacher_recorded_on_the_lesson_is_the_one_who_must_be_free():
    units = [unit(1, teacher=1)]
    left = [Occupied(90, at(1, 9), teacher_id=7, room_id=9, class_ids=(9,))]
    target = timetable(units, [replace(lesson(1, units[0], at(0, 9)), teacher_id=7)])
    row = target.baseline_lessons[0]

    verdict = HandEditor(target, left).judge(row, replace(row, period=at(1, 9)))

    assert refusals_of(verdict)[0] is Refusal.TEACHER_BUSY


def test_an_hour_of_a_role_warns():
    units = [unit(1)]
    role = Unavailability(UnavailableResource.TEACHER, 1, at(1, 9))
    target = timetable(units, [lesson(1, units[0], at(0, 9))], role_unavailable=(role,))

    assert move(target, 1, at(1, 9)).notices == (Notice.TEACHER_DISCOURAGED,)


def test_a_gap_that_was_already_there_is_not_announced():
    units = [unit(1), unit(2, teacher=2)]
    lessons = [
        lesson(1, units[0], at(0, 9)),
        lesson(2, units[0], at(1, 8)),
        lesson(3, units[1], at(1, 10)),
    ]
    target = timetable(units, lessons)

    assert move(target, 1, at(1, 11)).notices == ()
    assert move(target, 1, at(1, 12)).notices == (Notice.CLASS_GAP,)


def test_a_unit_that_already_started_does_not_hold_the_one_before():
    units = [unit(1, minutes=(120,)), unit(2, minutes=(60,))]
    lessons = [
        lesson(1, units[0], at(0, 9)),
        lesson(2, units[0], at(3, 9)),
        lesson(3, units[1], at(1, 9)),
    ]
    target = timetable(units, lessons, precedences=((1, 2),), now_utc=at(2, 9).start_utc)

    assert HandEditor(target).judge(target.baseline_lessons[1], None).accepted


def test_another_room_is_tried_when_the_way_to_the_first_one_is_too_long():
    target, _slots = two_buildings(gap_minutes=40)
    slot = at(1, 9)
    # A rule asks for that hour in a room of either building.
    rules = SchoolRuleSet(pins=(Pin((1,), (slot,), 1, room_ids=(1, 4)),))
    target = replace(target, school_rules=rules)
    editor = HandEditor(target)
    row = target.baseline_lessons[0]

    assert refusals_of(editor.judge(row, replace(row, period=slot, room_id=1))) == [Refusal.TRAVEL]
    [place] = editor.places(row, [slot])
    assert (place.lesson and place.lesson.room_id) == 4
