"""Pure substitute rules (Phase 5 S1): no database, only facts."""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.role_capacity import TeacherMeeting
from app.scheduler.domain.rule_primitives import RoomChoice
from app.scheduler.domain.substitution import (
    LessonFact,
    RoomFact,
    SubjectFact,
    SubstituteRoomRequest,
    SubstituteWeekFacts,
    exclusion,
    is_activity,
    pick_substitute_room,
    substitute_room_request,
    teacher_week_meetings,
)

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)  # Monday of ISO week 39
TUESDAY = MONDAY + timedelta(days=1)
HARD = date(2026, 10, 9)


def _week(**changes) -> SubstituteWeekFacts:
    values = {
        "monday": MONDAY,
        "sunday": MONDAY + timedelta(days=6),
        "iso_year": MONDAY.isocalendar().year,
        "iso_week": MONDAY.isocalendar().week,
        "timezone_name": TZ,
        "week_start": MONDAY,
        "week_end": HARD,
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
        "has_buildings": False,
        "class_building_ids": {},
        "class_building_days": (),
        "timeslot_keys": {},
        "timeslot_by_key": {},
    }
    values.update(changes)
    return SubstituteWeekFacts(**values)


def _lesson(
    day: date, start: time = time(9), end: time = time(10), *, room_id: int = 301
) -> LessonFact:
    period = normalize_period(day, start, end, TZ)
    return LessonFact(day, period.start_utc, period.end_utc, start, end, room_id)


def test_an_exclusion_builds_its_code_message_and_setup() -> None:
    assert exclusion(
        "role", "O professor tem um cargo protegido neste horário.", "availability"
    ) == {
        "code": "role",
        "message": "O professor tem um cargo protegido neste horário.",
        "setup": "availability",
    }


def test_an_activity_is_a_lesson_outside_the_building_of_its_class() -> None:
    lesson = _lesson(MONDAY, room_id=303)
    week = _week(
        has_buildings=True,
        class_building_ids={10: 1},
        rooms=(RoomFact(303, 9, 30, 0, 3, False),),
        planned_room_type_id=1,
    )

    assert is_activity(lesson, (10,), week) is True


def test_a_lesson_in_the_building_of_its_class_is_no_activity() -> None:
    lesson = _lesson(MONDAY, room_id=301)
    week = _week(
        has_buildings=True,
        class_building_ids={10: 1},
        rooms=(RoomFact(301, 9, 30, 0, 1, False),),
        planned_room_type_id=1,
    )

    assert is_activity(lesson, (10,), week) is False


@pytest.mark.parametrize(
    ("participant_mode", "listed", "expected"),
    [
        pytest.param("ALL", frozenset(), 1, id="all"),
        pytest.param("LISTED", frozenset({201}), 1, id="listed"),
        pytest.param("LISTED", frozenset({999}), 0, id="listed-other"),
        pytest.param("ALL_EXCEPT", frozenset({999}), 1, id="all-except"),
        pytest.param("ALL_EXCEPT", frozenset({201}), 0, id="all-except-self"),
    ],
)
def test_teacher_week_meetings_follow_the_participant_mode(
    participant_mode, listed, expected
) -> None:
    week = _week(meetings=((MONDAY, time(9), time(10), 7, participant_mode, listed),))

    meetings = teacher_week_meetings(week, 201)

    if expected:
        assert meetings == (
            TeacherMeeting(
                teacher_id=201,
                school_date=MONDAY,
                start_local=time(9),
                end_local=time(10),
                role_type_id=7,
            ),
        )
    else:
        assert meetings == ()


def _rooms_week(**changes) -> SubstituteWeekFacts:
    values = {
        "has_buildings": True,
        "class_building_ids": {10: 1},
        "class_sizes": {10: 20},
        "class_home_rooms": {10: 301},
        "rooms": (
            RoomFact(301, 1, 30, 0, 1, False),
            RoomFact(302, 2, 30, 1, 1, False),
        ),
    }
    values.update(changes)
    return _week(**values)


def test_substitute_room_keeps_the_room_that_fits() -> None:
    week = _rooms_week()
    lesson = _lesson(MONDAY, room_id=301)
    subject = SubjectFact(101, 1, False, True)

    request = substitute_room_request(week, 7, 3, lesson, subject, (10,), member_log_ids=())

    assert isinstance(request, SubstituteRoomRequest)
    assert pick_substitute_room(week, request, None) == (301, "")


def test_substitute_room_picks_another_eligible_room() -> None:
    week = _rooms_week()
    lesson = _lesson(MONDAY, room_id=301)
    subject = SubjectFact(101, 2, False, True)

    request = substitute_room_request(week, 7, 3, lesson, subject, (10,), member_log_ids=())

    assert isinstance(request, SubstituteRoomRequest)
    assert pick_substitute_room(week, request, None) == (302, "")


def test_substitute_room_is_none_when_no_eligible_room_is_free() -> None:
    week = _rooms_week(occupied_rooms=frozenset({302}))
    lesson = _lesson(MONDAY, room_id=301)
    subject = SubjectFact(101, 2, False, True)
    request = substitute_room_request(week, 7, 3, lesson, subject, (10,), member_log_ids=())
    assert isinstance(request, SubstituteRoomRequest)
    choice = RoomChoice(0, allowed=frozenset({302}), sentence="Sem sala compatível.")

    assert pick_substitute_room(week, request, choice) == (None, "Sem sala compatível.")


def test_marked_cell_uses_the_swapped_day_and_its_timeslot() -> None:
    week = _week(
        timeslot_keys={1: (None, time(9), time(10))},
        timeslot_by_key={(None, TUESDAY.weekday(), time(9), time(10)): 2},
    )

    marked = week.marked_cell({(201, MONDAY, None): TUESDAY}, 201, MONDAY, 1, 1)

    assert marked == (TUESDAY, 2)
