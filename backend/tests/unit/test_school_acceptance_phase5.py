"""The choices and the limits of the phase 5 acceptance, on invented lessons (S14)."""

from datetime import date, time, timedelta

import pytest

from scripts import school_acceptance as core
from scripts import school_acceptance_phase5 as p5

MONDAY = date(2027, 1, 4)


def lessons(*rows):
    return [{"school_date": MONDAY + timedelta(days=day), "teacher_id": who} for day, who in rows]


def test_the_week_is_the_first_one_with_five_days_of_lessons():
    short = [(day, 1) for day in (1, 2, 3)]
    whole = [(7 + day, 1) for day in range(5)]
    later = [(14 + day, 1) for day in range(5)]

    assert p5.full_week_of(lessons(*later, *whole, *short), MONDAY) == MONDAY + timedelta(days=7)


def test_a_school_without_a_whole_week_stops_the_acceptance():
    with pytest.raises(AssertionError, match="whole week"):
        p5.full_week_of(lessons((1, 1), (2, 1)), MONDAY)


def test_the_absence_is_of_the_teacher_with_most_lessons_that_week():
    rows = lessons((0, 7), (1, 8), (2, 8), (3, 9), (4, 9), (9, 7), (10, 7), (11, 7))

    assert p5.busiest_teacher(rows, MONDAY) == 8


def test_only_places_without_a_reason_are_possible():
    free, taken = {"reasons": [], "notices": ["CLASS_GAP"]}, {"reasons": ["CLASS_BUSY"]}

    assert p5.possible([taken, free]) == [free]


def test_a_removed_hour_must_have_a_place_after_the_next_generation():
    removed = {1: 0, 2: 120, 3: 60}

    assert p5.not_placed_again(removed, {2: 120, 3: 0, 9: 600}) == {}
    assert p5.not_placed_again(removed, {1: 60, 2: 180}) == {1: 60, 2: 60}


def test_a_class_has_lunch_in_the_hour_of_a_lesson_that_nobody_gave():
    every = {"violations_total": 3, "class_hours": {"violations": 1}, "lessons": 10}
    given = {"violations_total": 9, "class_hours": {"violations": 0}, "lessons": 8}

    # Only the hours of the classes come from the lessons given.
    assert p5.with_hours_of(every, given) == {
        "violations_total": 2,
        "class_hours": {"violations": 0},
        "lessons": 10,
    }


def test_empty_hours_are_on_the_days_of_the_class():
    nine, ten = (time(9), time(10)), (time(10), time(11))
    rows = [
        {"class_id": who, "school_date": day, "start_time": hours[0], "end_time": hours[1]}
        for who, day, hours in [
            (1, MONDAY, nine),
            (1, MONDAY, ten),
            (2, MONDAY, ten),
            (1, MONDAY + timedelta(days=1), ten),
        ]
    ]

    assert p5.empty_hours(rows) == [
        (2, {"date": "2027-01-04", "start_time": "09:00:00", "end_time": "10:00:00"}),
        (1, {"date": "2027-01-05", "start_time": "09:00:00", "end_time": "10:00:00"}),
    ]


def test_the_slowest_answer_counts_against_the_limit():
    seconds = {"places": [0.4, 2.31], "edit": [2.9], "absence": []}

    assert p5.over_limit(seconds) == {"places": 2.31}


def test_phase_5_needs_the_choices_of_the_school(tmp_path):
    base = ["--handover-dir", str(tmp_path), "--phase", "5"]

    with pytest.raises(SystemExit):
        core.parse_args(base)
    args = core.parse_args([*base, "--phase4-choices", str(tmp_path / "c.json")])
    assert core.PHASE_RUNNERS[args.phase] is core.run_phase_5


def test_an_internship_is_tried_on_an_empty_day_of_the_class():
    wednesday = MONDAY + timedelta(days=9)
    rows = [
        {"school_date": MONDAY + timedelta(days=day), "class_id": who}
        for who, days in {1: (0, 7, 8), 2: (1, 7, 8, 9), 3: (9,)}.items()
        for day in days
    ]

    assert p5.free_school_days(rows, rows[:1], MONDAY + timedelta(days=6)) == [(1, wednesday)]
    assert p5.free_school_days(rows, rows[:1], wednesday) == []


def complaint(code="RESOURCE_UNAVAILABLE", unit=1, teacher=7, day=1):
    return p5.Complaint(code, unit, ("teacher", teacher), MONDAY + timedelta(days=day), teacher)


def test_a_complaint_that_leaves_does_not_hide_a_new_one():
    old, new = complaint(unit=1), complaint(unit=2)

    assert p5.added([old], [old]) == {}
    assert list(p5.added([old], [new])) == [("RESOURCE_UNAVAILABLE", 2, ("teacher", 7))]


def test_only_the_lost_lessons_of_the_absence_are_explained():
    lost, plan = complaint(), complaint(code="COVERAGE_MISMATCH", teacher=8)
    other_teacher, other_week = complaint(teacher=8), complaint(day=8)
    clash = complaint(code="TEACHER_CONFLICT")

    rows = [lost, plan, other_teacher, other_week, clash]
    assert p5.not_from_the_absence(rows, 7, MONDAY) == [other_teacher, other_week, clash]


@pytest.mark.parametrize(("broken", "over"), [(1, 0), (0, 1)])
def test_a_broken_rule_or_a_long_group_day_stops_the_acceptance(broken, over):
    checked = {"violations_total": broken, "class_hours": {"group_day_over": over}}

    with pytest.raises(AssertionError, match="After the edits"):
        p5._require_school_rules("After the edits", checked)


def _taken(key, start, end, *, teacher=1, class_id=1, room=1, day=MONDAY):
    return p5.Taken(key, day, time(start), time(end), teacher, class_id, room)


@pytest.mark.parametrize(
    ("other", "shared", "found"),
    [
        pytest.param({"teacher": 1, "class_id": 2, "room": 2}, (), ["teacher"], id="teacher"),
        pytest.param({"teacher": 2, "class_id": 1, "room": 2}, (), ["class"], id="class"),
        pytest.param({"teacher": 2, "class_id": 2, "room": 1}, (), ["room"], id="room"),
        pytest.param({"teacher": 2, "class_id": 2, "room": 1}, (1,), [], id="a-shared-room"),
        pytest.param({"teacher": 2, "class_id": 2, "room": None}, (), [], id="no-room"),
    ],
)
def test_two_uses_of_one_hour_clash(other, shared, found):
    rows = [_taken("a", 9, 10), _taken("b", 9, 11, **other)]

    assert [row[0] for row in p5.clashes(rows, frozenset(shared))] == found


def test_neighbours_other_days_and_a_joint_lesson_do_not_clash():
    rows = [
        _taken("a", 9, 10),
        _taken("a", 9, 10, class_id=2),
        _taken("b", 10, 11),
        _taken("c", 9, 10, day=MONDAY + timedelta(days=1)),
    ]

    assert p5.clashes(rows, frozenset()) == []


def test_a_long_use_clashes_with_every_later_one_inside_it():
    rows = [
        _taken("a", 9, 12),
        _taken("b", 10, 11, class_id=2, room=2),
        _taken("c", 11, 12, class_id=3, room=3),
    ]

    assert [row[0] for row in p5.clashes(rows, frozenset())] == ["teacher", "teacher"]


@pytest.mark.parametrize(
    ("teacher", "week", "explained"), [(7, "W01", True), (7, "W02", False), (8, "W01", False)]
)
def test_the_week_of_the_absence_has_no_room_for_the_hours_of_a_role(teacher, week, explained):
    detail = f"A teacher has 540 teaching minutes in ISO week 2027-{week}, above the role capacity"
    row = p5.Complaint("ROLE_CAPACITY", None, ("teacher", teacher), None, None, detail)

    assert p5.not_from_the_absence([row], 7, MONDAY) == ([] if explained else [row])


def test_an_absent_teacher_does_nothing_in_the_week_of_the_absence():
    absences = [(1, MONDAY), (2, MONDAY + timedelta(days=7))]

    assert p5.away(_taken("a", 9, 10), absences)
    assert not p5.away(_taken("a", 9, 10, teacher=2), absences)
    assert not p5.away(_taken("a", 9, 10, day=MONDAY + timedelta(days=7)), absences)


def test_the_absence_limit_follows_the_number_of_lessons():
    assert p5.over_limit({"absence": [7.9], "small_absence": [2.9]}) == {}
    assert p5.over_limit({"absence": [8.1], "small_absence": [3.2]}) == {
        "absence": 8.1,
        "small_absence": 3.2,
    }


def test_the_small_absence_has_at_most_eleven_lessons():
    rows = lessons(*[(0, 7)] * 12, *[(1, 8)] * 11, *[(2, 9)] * 5, *[(9, 9)] * 20)

    assert p5.busiest_teacher(rows, MONDAY, at_most=11) == 8


def _piece(day, module, offset, *, lost=False, minutes=60):
    return p5.Piece(MONDAY + timedelta(days=day), module, offset, minutes, lost)


@pytest.mark.parametrize(
    ("pieces", "unplaced", "whole"),
    [
        pytest.param(
            [_piece(0, 1, 60), _piece(1, 1, 120, lost=True), _piece(2, 1, 120), _piece(3, 2, 0)],
            0,
            True,
            id="the-next-lesson-takes-the-place-of-the-lost-one",
        ),
        pytest.param(
            [_piece(0, 1, 60), _piece(1, 1, 120, lost=True), _piece(3, 2, 0), _piece(4, 2, 60)],
            0,
            False,
            id="a-module-that-ends-too-early",
        ),
        pytest.param(
            [_piece(0, 1, 60), _piece(1, 1, 120, lost=True), _piece(2, 1, 180), _piece(3, 2, 0)],
            0,
            False,
            id="a-jump",
        ),
        pytest.param(
            [_piece(0, 1, 60), _piece(1, 1, 120, lost=True), _piece(2, 1, 120)],
            0,
            False,
            id="an-hour-that-nobody-counts",
        ),
        pytest.param(
            [_piece(0, 1, 60), _piece(1, 1, 120, lost=True), _piece(2, 1, 120)],
            60,
            True,
            id="an-hour-to-place",
        ),
        pytest.param(
            [_piece(0, 1, 60), _piece(1, 1, 120), _piece(2, 2, 0)],
            60,
            False,
            id="no-lost-lesson-explains-nothing",
        ),
    ],
)
def test_the_modules_of_an_edited_subject_go_on_without_the_lost_lesson(pieces, unplaced, whole):
    modules, given_before = [(1, 180), (2, 120)], {1: 60}

    assert p5.goes_on_without_the_lost(pieces, modules, given_before, unplaced) is whole
