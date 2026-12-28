from __future__ import annotations

import json
from collections import Counter
from datetime import date, time
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.school_acceptance as school_acceptance
from scripts.school_acceptance import PHASE_RUNNERS, parse_args, run_phase_3
from scripts.school_acceptance_phase3 import (
    _require_hours,
    _require_proof,
    _school_zone,
    alternation_week_for,
    check_alternation_weeks,
    check_blank_marks,
    check_building_travel,
    check_protected_overlaps,
    check_room_buildings,
    check_teacher_overlaps,
    choose_meeting_slot,
    choose_protected_role_teacher,
    compare_imported_marks,
    first_date_with_weekday_after,
    grid_signatures,
    hours_balance,
    ordered_marked_slots,
    parse_grid_sheet,
    parse_transport_settings,
    parse_workbook_proposals,
    plan_buildings,
    plan_class_building_days,
    sample_building_trips,
    school_weeks,
    weekly_marked_minutes,
)


def _lesson(
    lesson_id: int,
    *,
    teacher_id: int = 1,
    class_id: int = 10,
    day: date = date(2030, 9, 2),
    start: int = 8 * 60 + 30,
    end: int = 9 * 60 + 20,
    building_id: int = 1,
    stable_key: str | None = None,
) -> dict:
    return {
        "lesson_id": lesson_id,
        "teacher_id": teacher_id,
        "class_id": class_id,
        "school_date": day,
        "start_minute": start,
        "end_minute": end,
        "building_id": building_id,
        "stable_key": stable_key or f"L{lesson_id}",
        "timeslot_id": 100 + lesson_id,
        "class_building_id": building_id,
        "room_building_id": building_id,
    }


# --- Phase 3 configuration sheets (pure) ---


def test_parse_grid_sheet_keeps_order_and_gaps_per_building():
    rows = [
        {"Local": "NORTE", "Linha/slot": 2, "Início": "10:00", "Fim": "10:50", "Minutos": 50},
        {"Local": "NORTE", "Linha/slot": 1, "Início": "08:30", "Fim": "09:20", "Minutos": 50},
        {"Local": "NORTE", "Linha/slot": 3, "Início": "11:30", "Fim": "12:20", "Minutos": 50},
        {"Local": "SUL", "Linha/slot": 1, "Início": "08:00", "Fim": "08:45", "Minutos": 45},
        {"Linha/slot": 1, "Início": "08:00", "Fim": "08:45", "Minutos": 45},
        {"Local": "SUL", "Linha/slot": 2, "Início": "9:00", "Fim": "09:00", "Minutos": 0},
    ]

    grids = parse_grid_sheet(rows)

    assert list(grids) == ["norte", "sul"]
    norte = grids["norte"]
    assert [(period.slot, period.start, period.end, period.minutes) for period in norte] == [
        (1, time(8, 30), time(9, 20), 50),
        (2, time(10, 0), time(10, 50), 50),
        (3, time(11, 30), time(12, 20), 50),
    ]
    assert [(period.start, period.end) for period in grids["sul"]] == [(time(8, 0), time(8, 45))]

    signatures = grid_signatures(norte)
    assert len(signatures) == 15
    assert signatures[:3] == (
        (0, time(8, 30), time(9, 20)),
        (0, time(10, 0), time(10, 50)),
        (0, time(11, 30), time(12, 20)),
    )
    assert signatures[-1] == (4, time(11, 30), time(12, 20))
    gap = (
        signatures[1][1].hour * 60
        + signatures[1][1].minute
        - signatures[0][2].hour * 60
        - signatures[0][2].minute
    )
    assert gap == 40


def test_parse_transport_settings_ignores_incomplete_rows_and_takes_the_largest_values():
    rows = [
        {"Origem": "NORTE", "Destino": "SUL", "Min viagem": "30", "Min almoço": "60"},
        {"Origem": "NORTE", "Min viagem": 99, "Min almoço": 99},
        {"Destino": "SUL", "Min viagem": 99, "Min almoço": 99},
        {"Origem": "", "Destino": "SUL", "Min viagem": 99},
        {"Origem": "SUL", "Destino": "NORTE", "Min viagem": 35, "Min almoço": 75},
        {"Origem": "SUL", "Destino": "LESTE", "Min viagem": "não indicado", "Min almoço": None},
    ]

    settings = parse_transport_settings(rows)

    assert settings.pairs == 3
    assert settings.travel_minutes == 35
    assert settings.lunch_min_duration_minutes == 75

    empty = parse_transport_settings([{"Origem": "NORTE"}])
    assert (empty.pairs, empty.travel_minutes, empty.lunch_min_duration_minutes) == (0, None, None)


def test_plan_buildings_chooses_most_populated_location_first_and_keeps_other_rooms():
    turmas = [
        {"codigo": "T1", "local": "NORTE"},
        {"codigo": "T2", "local": "NORTE"},
        {"codigo": "T3", "local": "NORTE"},
        {"codigo": "T4", "local": "SUL"},
    ]
    salas = [
        {"codigo": "R1", "local": "NORTE", "tipo": "Normal", "ativa": True},
        {"codigo": "R2", "local": "SUL", "tipo": "Oficina", "ativa": True},
        {"codigo": "R3", "local": "LAGO", "tipo": "Normal", "ativa": True},
        {"codigo": "R4", "local": "SUL", "tipo": "Normal", "ativa": False},
    ]

    plan = plan_buildings(turmas, salas)

    assert plan.first_code == "NORTE"
    assert plan.codes == ("NORTE", "SUL")
    assert plan.new_codes == ("SUL",)
    assert plan.class_building == {"T1": "NORTE", "T2": "NORTE", "T3": "NORTE", "T4": "SUL"}
    assert plan.room_building == {"R1": "NORTE", "R2": "SUL", "R3": "NORTE"}
    assert plan.rooms_kept_in_first_building == 1
    assert plan.class_counts_by_location == {"NORTE": 3, "SUL": 1}


def test_plan_buildings_breaks_ties_by_first_appearance():
    plan = plan_buildings(
        [
            {"codigo": "T1", "local": "SUL"},
            {"codigo": "T2", "local": "NORTE"},
        ],
        [],
    )

    assert plan.first_code == "SUL"
    assert plan.codes == ("SUL", "NORTE")


def test_plan_class_building_days_applies_local_only_rows_to_other_building_classes():
    plan = plan_buildings(
        [
            {"codigo": "T1", "local": "NORTE"},
            {"codigo": "T2", "local": "SUL"},
        ],
        [],
    )
    rows = [
        {
            "Dia": "Quarta-feira",
            "Âmbito": "Escola",
            "Local": "NORTE",
            "Válida desde": "2030-09-01",
            "Válida até": "2030-12-31",
        },
        {"Dia": "Terça-feira", "Âmbito": "Turma", "Local": "SUL", "Turma": "T1"},
        {"Dia": "Não indicado", "Local": "NORTE", "Válida desde": "2030-09-01"},
        {"Dia": "Quinta-feira", "Local": "NORTE", "Turma": "T2"},
        {"Dia": "Sexta-feira", "Local": "SUL", "Turma": "T2"},
        {"Dia": "Segunda-feira", "Local": "SUL"},
    ]

    days = plan_class_building_days(rows, plan)

    assert [(day.class_code, day.building_code, day.weekday) for day in days] == [
        ("T2", "NORTE", 2),
        ("T1", "SUL", 1),
        ("T2", "NORTE", 3),
        ("T1", "SUL", 0),
    ]
    assert days[0].valid_from == date(2030, 9, 1)
    assert days[0].valid_until == date(2030, 12, 31)
    assert days[1].valid_from is None and days[1].valid_until is None


# --- F3-I01 to F3-I06 violation checks (pure) ---


def test_check_room_buildings_flags_only_the_mismatched_class():
    good = _lesson(1, building_id=1)
    bad = _lesson(2, building_id=1)
    bad["room_building_id"] = 2

    assert check_room_buildings([good]) == {"checked": 1, "violations": 0}
    assert check_room_buildings([good, bad]) == {"checked": 2, "violations": 1}


def test_check_teacher_overlaps_rejects_overlap_and_accepts_adjacent_and_joint_lessons():
    first = _lesson(1, start=9 * 60, end=10 * 60, stable_key="A:1")
    overlapping = _lesson(2, start=9 * 60 + 30, end=10 * 60 + 30, stable_key="A:2")
    adjacent = _lesson(2, start=10 * 60, end=11 * 60, stable_key="A:2")

    assert check_teacher_overlaps([first, overlapping]) == {"checked": 2, "violations": 1}
    assert check_teacher_overlaps([first, adjacent]) == {"checked": 2, "violations": 0}

    sister = _lesson(3, class_id=11, start=9 * 60, end=10 * 60, stable_key="J:1")
    joint = _lesson(4, class_id=12, start=9 * 60, end=10 * 60, stable_key="J:1")
    assert check_teacher_overlaps([sister, joint]) == {"checked": 1, "violations": 0}


def test_check_building_travel_accepts_exact_gap_and_rejects_one_minute_short():
    travel = 30
    morning = _lesson(1, building_id=1, start=8 * 60 + 30, end=9 * 60 + 20)
    exact = _lesson(2, building_id=2, start=9 * 60 + 50, end=10 * 60 + 40)
    short = _lesson(2, building_id=2, start=9 * 60 + 49, end=10 * 60 + 39)

    valid = check_building_travel([morning, exact], travel_minutes=travel, lunch_rule=None)
    assert valid == {"checked": 1, "violations": 0, "two_building_days": 1, "lunch_checked": 0}

    invalid = check_building_travel([morning, short], travel_minutes=travel, lunch_rule=None)
    assert invalid == {"checked": 1, "violations": 1, "two_building_days": 1, "lunch_checked": 0}


def test_check_building_travel_rejects_two_changes_in_a_day():
    travel = 30

    def moment(start_h: int, start_m: int, minutes: int = 50) -> tuple[int, int]:
        start = start_h * 60 + start_m
        return start, start + minutes

    first = _lesson(1, building_id=1, start=moment(8, 30)[0], end=moment(8, 30)[1])
    second = _lesson(2, building_id=2, start=moment(10, 0)[0], end=moment(10, 0)[1])
    third = _lesson(3, building_id=1, start=moment(11, 30)[0], end=moment(11, 30)[1])

    result = check_building_travel([first, second, third], travel_minutes=travel, lunch_rule=None)

    assert result == {"checked": 1, "violations": 1, "two_building_days": 1, "lunch_checked": 0}

    joint_sisters = [
        first,
        _lesson(2, class_id=11, building_id=2, start=moment(10, 0)[0], end=moment(10, 0)[1]),
        _lesson(2, class_id=12, building_id=2, start=moment(10, 0)[0], end=moment(10, 0)[1]),
    ]
    joint_sisters[2]["stable_key"] = joint_sisters[1]["stable_key"]
    assert check_building_travel(joint_sisters, travel_minutes=travel, lunch_rule=None) == {
        "checked": 1,
        "violations": 0,
        "two_building_days": 1,
        "lunch_checked": 0,
    }


def test_check_building_travel_requires_the_whole_lunch_alongside_travel():
    travel = 30
    lunch_rule = {"window_start": 12 * 60, "window_end": 14 * 60, "minimum_minutes": 60}
    morning = _lesson(1, building_id=1, start=11 * 60 + 35, end=12 * 60 + 25)

    valid_next = _lesson(2, building_id=2, start=13 * 60 + 55, end=14 * 60 + 45)
    short_next = _lesson(2, building_id=2, start=13 * 60 + 54, end=14 * 60 + 44)

    assert check_building_travel(
        [morning, valid_next], travel_minutes=travel, lunch_rule=lunch_rule
    ) == {"checked": 1, "violations": 0, "two_building_days": 1, "lunch_checked": 1}
    assert check_building_travel(
        [morning, short_next], travel_minutes=travel, lunch_rule=lunch_rule
    ) == {"checked": 1, "violations": 1, "two_building_days": 1, "lunch_checked": 1}
    assert check_building_travel(
        [morning, short_next],
        travel_minutes=travel,
        lunch_rule=lunch_rule,
        dispensed_teacher_ids={1},
    ) == {"checked": 1, "violations": 0, "two_building_days": 1, "lunch_checked": 0}


def test_check_building_travel_honours_teacher_own_lunch_interval():
    travel = 30
    lunch_rule = {"window_start": 12 * 60, "window_end": 14 * 60, "minimum_minutes": 60}
    morning = _lesson(1, building_id=1, start=11 * 60 + 35, end=12 * 60 + 25)
    afternoon = _lesson(2, building_id=2, start=13 * 60 + 55, end=14 * 60 + 45)
    preferences = [(1, 0, 1, 13 * 60)]  # Monday own lunch 13:00-14:00

    assert (
        check_building_travel(
            [morning, afternoon],
            travel_minutes=travel,
            lunch_rule=lunch_rule,
            lunch_preferences=preferences,
        )["violations"]
        == 1
    )
    # Travel right after the lesson (12:25-12:55) leaves the own lunch 13:00-14:00 free.
    preferences = [(1, 0, 1, 12 * 60 + 55)]
    assert (
        check_building_travel(
            [morning, afternoon],
            travel_minutes=travel,
            lunch_rule=lunch_rule,
            lunch_preferences=preferences,
        )["violations"]
        == 0
    )


def test_check_blank_marks_flags_lessons_in_blank_slots_of_submitted_teachers():
    day = date(2030, 9, 2)
    records = [
        {"lesson_id": 1, "teacher_id": 1, "school_date": day, "timeslot_id": 10},
        {"lesson_id": 2, "teacher_id": 2, "school_date": day, "timeslot_id": 10},
    ]

    assert check_blank_marks(
        records,
        submitted_teacher_ids={1},
        alternation_starts={},
        marks={(1, 10, 1)},
    ) == {"checked": 1, "violations": 0}
    assert check_blank_marks(
        records,
        submitted_teacher_ids={1},
        alternation_starts={},
        marks=set(),
    ) == {"checked": 1, "violations": 1}
    assert check_blank_marks(
        records,
        submitted_teacher_ids=set(),
        alternation_starts={},
        marks=set(),
    ) == {"checked": 0, "violations": 0}


def test_check_alternation_weeks_depends_only_on_date_and_teacher_start():
    start = date(2030, 9, 2)  # Monday
    assert alternation_week_for(date(2030, 9, 2), start) == 1
    assert alternation_week_for(date(2030, 9, 9), start) == 2
    assert alternation_week_for(date(2030, 9, 16), start) == 1
    assert alternation_week_for(date(2030, 9, 9), None) == 1

    week_one_monday = {
        "lesson_id": 1,
        "teacher_id": 1,
        "school_date": date(2030, 9, 2),
        "timeslot_id": 10,
    }
    week_two_monday = {
        "lesson_id": 2,
        "teacher_id": 2,
        "school_date": date(2030, 9, 2),
        "timeslot_id": 10,
    }
    week_two_monday["school_date"] = date(2030, 9, 9)

    alternating = {1: start, 2: start}
    marks = {(1, 10, 2), (2, 10, 2)}
    result = check_alternation_weeks(
        [week_one_monday, week_two_monday],
        alternation_starts=alternating,
        marks=marks,
    )
    assert result == {"checked": 2, "violations": 1, "teachers_checked": 2}
    assert check_alternation_weeks(
        [week_two_monday], alternation_starts=alternating, marks=marks
    ) == {"checked": 1, "violations": 0, "teachers_checked": 2}


def test_check_protected_overlaps_flags_role_slots_and_meetings_of_the_teacher():
    role_slot = {
        "teacher_id": 1,
        "weekday": 0,
        "start_minute": 8 * 60 + 30,
        "end_minute": 9 * 60 + 20,
        "week": 1,
        "alternation_start": None,
    }
    meeting = {
        "meeting_id": 7,
        "teacher_id": 1,
        "school_date": date(2030, 9, 3),
        "start_minute": 10 * 60,
        "end_minute": 11 * 60,
    }
    adjacent = _lesson(1, start=9 * 60 + 20, end=10 * 60 + 10)
    inside_role = _lesson(1, start=9 * 60, end=9 * 60 + 50)
    inside_meeting = _lesson(2, day=date(2030, 9, 3), start=10 * 60 + 30, end=11 * 60 + 20)
    other_teacher = _lesson(
        3, teacher_id=2, day=date(2030, 9, 3), start=10 * 60 + 30, end=11 * 60 + 20
    )

    assert check_protected_overlaps(
        [adjacent, other_teacher], protected_slots=[role_slot], meetings=[meeting]
    ) == {
        # Only the lessons of the teacher with a protected slot or meeting count.
        "checked": 1,
        "violations": 0,
        "protected_slots": 1,
        "meetings": 1,
        "meeting_date_lessons_informative": 0,
    }
    assert (
        check_protected_overlaps([inside_role], protected_slots=[role_slot], meetings=[meeting])[
            "violations"
        ]
        == 1
    )
    on_meeting_day = check_protected_overlaps(
        [inside_meeting], protected_slots=[role_slot], meetings=[meeting]
    )
    assert (on_meeting_day["violations"], on_meeting_day["meeting_date_lessons_informative"]) == (
        1,
        1,
    )

    week_two_slot = {**role_slot, "week": 2, "alternation_start": date(2030, 9, 2)}
    week_one_day = _lesson(1, day=date(2030, 9, 2), start=9 * 60, end=9 * 60 + 50)
    week_two_day = _lesson(1, day=date(2030, 9, 9), start=9 * 60, end=9 * 60 + 50)
    assert (
        check_protected_overlaps([week_one_day], protected_slots=[week_two_slot], meetings=[])[
            "violations"
        ]
        == 0
    )
    assert (
        check_protected_overlaps([week_two_day], protected_slots=[week_two_slot], meetings=[])[
            "violations"
        ]
        == 1
    )


# --- Protected role choice, meeting date and trip sample (pure) ---


def test_choose_protected_role_teacher_takes_the_busiest_one_the_role_does_not_hurt():
    def slot(identity, start, day=0):
        return {
            "timeslot_id": identity,
            "day_of_week": day,
            "start_time": time(start, 0),
            "end_time": time(start, 50),
        }

    def candidate(teacher_id, remaining, needed, slots):
        return {
            "teacher_id": teacher_id,
            "remaining_minutes": remaining,
            "needed_weekly_minutes": needed,
            "marked_slots": slots,
        }

    three = [slot(1, 8), slot(2, 9), slot(3, 10)]
    fits = candidate(3, 500, 100, three)
    candidates = [
        candidate(1, 900, 101, three),  # the role would take an hour it needs
        candidate(2, 400, 50, three),
        fits,
        candidate(4, 800, 10, [slot(1, 8), slot(9, 8)]),  # one interval, two buildings
    ]

    assert choose_protected_role_teacher(candidates)["teacher_id"] == 3
    assert choose_protected_role_teacher([candidates[0], candidates[3]]) is None


def test_weekly_marked_minutes_counts_each_hour_once_across_buildings():
    def slot(day, start, end):
        return {"day_of_week": day, "start_time": start, "end_time": end}

    slots = [
        slot(0, time(8, 30), time(9, 20)),
        slot(0, time(9, 0), time(9, 50)),  # other building, overlapping
        slot(0, time(10, 0), time(10, 50)),
        slot(1, time(8, 30), time(9, 20)),
    ]

    assert weekly_marked_minutes(slots) == 80 + 50 + 50


def test_choose_meeting_slot_prefers_a_weekday_with_more_teaching_marks():
    def slot(identity, day, start):
        return {
            "timeslot_id": identity,
            "day_of_week": day,
            "start_time": time(start, 0),
            "end_time": time(start, 50),
        }

    protected = slot(1, 0, 8)
    slots = [protected, slot(2, 0, 9), slot(3, 1, 8), slot(4, 1, 9), slot(5, 1, 10)]

    assert choose_meeting_slot(slots, protected)["timeslot_id"] == 3


def test_ordered_marked_slots_is_deterministic():
    slots = [
        {"timeslot_id": 7, "day_of_week": 1, "start_time": time(8, 30), "end_time": time(9, 20)},
        {"timeslot_id": 3, "day_of_week": 0, "start_time": time(10, 0), "end_time": time(10, 50)},
        {"timeslot_id": 2, "day_of_week": 0, "start_time": time(8, 30), "end_time": time(9, 20)},
        {"timeslot_id": 1, "day_of_week": 0, "start_time": time(8, 30), "end_time": time(9, 20)},
    ]
    assert [slot["timeslot_id"] for slot in ordered_marked_slots(slots)] == [1, 2, 3, 7]


def test_first_date_with_weekday_after_is_strictly_after_the_start():
    start = date(2030, 9, 2)  # Monday
    assert first_date_with_weekday_after(start, 0) == date(2030, 9, 9)
    assert first_date_with_weekday_after(start, 2) == date(2030, 9, 4)
    # Holidays, breaks and internships move the date to the next school week.
    blocked = {date(2030, 9, 4), date(2030, 9, 11)}
    assert first_date_with_weekday_after(start, 2, blocked) == date(2030, 9, 18)


def test_sample_building_trips_lists_up_to_two_teachers_and_five_ordered_days():
    lessons = []
    for day_index in range(7):
        day = date(2030, 9, 2 + day_index)
        lessons.append(
            {
                "lesson_id": 100 + day_index * 2,
                "teacher_id": 1,
                "school_date": day,
                "weekday": day.weekday(),
                "start": "08:30",
                "end": "09:20",
                "building_id": 1,
                "stable_key": f"T1-{day_index}-a",
            }
        )
        lessons.append(
            {
                "lesson_id": 101 + day_index * 2,
                "teacher_id": 1,
                "school_date": day,
                "weekday": day.weekday(),
                "start": "10:00",
                "end": "10:50",
                "building_id": 2,
                "stable_key": f"T1-{day_index}-b",
            }
        )
    lessons.append(
        {
            "lesson_id": 300,
            "teacher_id": 2,
            "school_date": date(2030, 9, 4),
            "weekday": 2,
            "start": "08:30",
            "end": "09:20",
            "building_id": 2,
            "stable_key": "T2-a",
        }
    )
    lessons.append(
        {
            "lesson_id": 301,
            "teacher_id": 2,
            "school_date": date(2030, 9, 4),
            "weekday": 2,
            "start": "10:00",
            "end": "10:50",
            "building_id": 1,
            "stable_key": "T2-b",
        }
    )
    lessons.append(
        {
            "lesson_id": 400,
            "teacher_id": 3,
            "school_date": date(2030, 9, 4),
            "weekday": 2,
            "start": "08:30",
            "end": "09:20",
            "building_id": 1,
            "stable_key": "T3-a",
        }
    )
    # Joint sister of teacher 2's first lesson: listed once.
    lessons.append(
        {
            "lesson_id": 302,
            "teacher_id": 2,
            "school_date": date(2030, 9, 4),
            "weekday": 2,
            "start": "08:30",
            "end": "09:20",
            "building_id": 2,
            "stable_key": "T2-a",
        }
    )
    lessons.reverse()

    sample = sample_building_trips(lessons)

    assert [item["teacher_id"] for item in sample] == [1, 2]
    assert len(sample[0]["days"]) == 5
    assert [day["date"] for day in sample[0]["days"]] == [
        "2030-09-02",
        "2030-09-03",
        "2030-09-04",
        "2030-09-05",
        "2030-09-06",
    ]
    assert sample[0]["days"][0]["weekday"] == 0
    assert sample[0]["days"][0]["lessons"] == [
        {"lesson_id": 100, "start": "08:30", "end": "09:20", "building_id": 1},
        {"lesson_id": 101, "start": "10:00", "end": "10:50", "building_id": 2},
    ]
    assert sample[1]["days"] == [
        {
            "date": "2030-09-04",
            "weekday": 2,
            "lessons": [
                {"lesson_id": 300, "start": "08:30", "end": "09:20", "building_id": 2},
                {"lesson_id": 301, "start": "10:00", "end": "10:50", "building_id": 1},
            ],
        }
    ]
    assert "teacher_name" not in str(sample)


# --- Proof of the checks and of the imported marks (pure) ---


def test_deduplication_keeps_the_same_key_on_other_dates_and_hours():
    monday = _lesson(1, stable_key="A:1")
    sister = _lesson(2, stable_key="A:1")
    next_week = _lesson(3, stable_key="A:1", day=date(2030, 9, 9))
    later = _lesson(4, stable_key="A:1", start=14 * 60, end=15 * 60)

    assert check_teacher_overlaps([monday, sister, next_week, later])["checked"] == 3


@pytest.mark.parametrize("name", [None, "", "Nowhere/Nothing"])
def test_school_zone_has_no_fallback(name):
    with pytest.raises((AssertionError, KeyError)):
        _school_zone(name)


def test_a_check_over_nothing_fails_except_alternation():
    proven = {"checked": 1, "violations": 0}
    protected = {**proven, "protected_slots": 1, "meetings": 1}
    travel = {**proven, "two_building_days": 0, "lunch_checked": 0}
    _require_proof(
        "R",
        {"F3-I01": proven, "F3-I05": {"checked": 0, "violations": 0}, "F3-I06": protected},
    )
    for code, result in (
        ("F3-I01", {"checked": 0, "violations": 0}),
        ("F3-I05", {"checked": 1, "violations": 1}),
        ("F3-I06", {**protected, "protected_slots": 0}),
        ("F3-I06", {**protected, "meetings": 0}),
    ):
        with pytest.raises(AssertionError, match=code):
            _require_proof("R", {code: result})

    # Round 1 only reports the two-building days; the final version must have some.
    _require_proof("R", {"F3-I03": travel})
    _require_proof(
        "R",
        {"F3-I03": {**travel, "two_building_days": 1, "lunch_checked": 1}},
        two_buildings=True,
        lunch=True,
    )
    with pytest.raises(AssertionError, match="F3-I03"):
        _require_proof("R", {"F3-I03": travel}, two_buildings=True)
    with pytest.raises(AssertionError, match="F3-I03"):
        _require_proof("R", {"F3-I03": travel}, lunch=True)


def _proposal_row(process: str, *, at: str, mode: str = "weekly", cells=(), full_days=()):
    return (
        process,
        json.dumps(
            {
                "teacherId": process,
                "at": at,
                "status": "submitted",
                "counts": {"met": True},
                "payload": {"mode": mode, "cells": list(cells), "fullDays": list(full_days)},
            }
        ),
    )


def test_compare_imported_marks_sees_marks_stored_on_another_weekday():
    cells = [
        {"day": 0, "slot": "A-0", "kind": "main", "week": 0},
        {"day": 2, "slot": "A-1", "kind": "extra", "week": 0},
    ]
    rows = [
        ("key", "json"),
        _proposal_row("1", at="2030-01-01T10:00:00+00:00", cells=cells[:1]),
        _proposal_row("1", at="2030-01-02T10:00:00+00:00", cells=cells),
        _proposal_row(
            "2", at="2030-01-01T10:00:00+00:00", full_days=[{"day": 1, "site": "A", "week": 0}]
        ),
        _proposal_row("3", at="2030-01-01T10:00:00+00:00", mode="total"),
    ]
    proposals = parse_workbook_proposals(rows)
    blocks = {("A", 0): 2, ("A", 1): 2}
    codes = {"a": "A"}
    good = {
        "1": Counter({(0, "A", "main"): 1, (2, "A", "extra"): 1}),
        "2": Counter({(1, "A", "main"): 2}),
        "3": Counter({(0, "A", "main"): 2, (1, "A", "main"): 2}),
    }

    result = compare_imported_marks(proposals, good, blocks=blocks, grid_codes=codes)

    assert result["differences"] == 0
    assert result["explicit"] == {"workbook": 2, "stored": 2}
    assert result["full_days"] == {"workbook": 2, "stored": 2}
    assert result["total_mode"] == {"workbook": 4, "stored": 4}

    # Same totals, but the Wednesday mark landed on Monday.
    wrong = {**good, "1": Counter({(0, "A", "main"): 1, (0, "A", "extra"): 1})}
    broken = compare_imported_marks(proposals, wrong, blocks=blocks, grid_codes=codes)
    assert broken["explicit"] == {"workbook": 2, "stored": 2}
    assert broken["differences"] == 2


# --- Hours balance (pure) ---


def test_school_weeks_skips_weeks_without_a_school_day():
    monday = date(2030, 9, 2)
    holidays = {date(2030, 9, day) for day in range(9, 14)}

    assert school_weeks(monday, date(2030, 9, 20), holidays) == 2
    assert school_weeks(monday, date(2030, 9, 8), set()) == 1


def _teacher(remaining: int, *, marked: int = 600, lessons: bool = True, active: bool = True):
    return {
        "remaining_minutes": remaining,
        "marked_weekly_minutes": marked,
        "has_lessons": lessons,
        "active": active,
    }


def test_hours_balance_reports_hours_and_the_bound_of_teacher_time():
    report = hours_balance(
        demand={(10, 1): 600, (10, 2): 300, (20, 1): 300},
        placed={(10, 1): 600, (20, 1): 120},
        unplaced={(10, 2): 300, (20, 1): 180},
        teachers=[_teacher(900), _teacher(2000, marked=60), _teacher(0)],
        weeks=10,
    )

    assert report == {
        "demand_hours": 20.0,
        "placed_hours": 12.0,
        "unplaced_hours": 8.0,
        "placed_percent": 60.0,
        "teacher_time_bound_hours": 25.0,
        "teachers_with_demand": 2,
        "teachers_with_lessons": 2,
        "teachers_expected_to_teach": 1,
        "teachers_without_lessons": 0,
        "unbalanced_classes": {},
    }
    _require_hours("R", report)


def test_hours_balance_of_a_subject_given_out_again_only_moves_between_its_modules():
    """The hour that an absence took from module 5 is given by the lessons of module 6."""
    given = {
        "demand": {(1, 5): 120, (1, 6): 120, (1, 7): 60},
        "placed": {(1, 5): 180, (1, 6): 60, (1, 7): 60},
        "teachers": [],
        "weeks": 1,
    }
    subject = {(1, 5): 50, (1, 6): 50}

    assert hours_balance(**given, unplaced={})["unbalanced_classes"] == {"1": 120}
    assert hours_balance(**given, unplaced={}, together=subject)["unbalanced_classes"] == {}
    one_too_many = hours_balance(**given, unplaced={(1, 7): 60}, together=subject)
    assert one_too_many["unbalanced_classes"] == {"1": 60}
    lost = hours_balance(**given, unplaced={(1, 6): 60}, together=subject)
    assert lost["unbalanced_classes"] == {"1": 60}


def test_hours_balance_fails_on_a_difference_or_too_many_idle_teachers():
    lost = hours_balance(
        demand={(10, 1): 600},
        placed={(10, 1): 300},
        unplaced={},
        teachers=[_teacher(600)],
        weeks=10,
    )
    assert lost["unbalanced_classes"] == {"10": 300}
    with pytest.raises(AssertionError, match="R"):
        _require_hours("R", lost)

    def report(idle: int, **extra):
        teachers = [_teacher(600) for _ in range(10 - idle)]
        teachers += [_teacher(600, lessons=False) for _ in range(idle)]
        # Neither counts: too few marked hours, or not active.
        teachers += [_teacher(600, lessons=False, marked=299)]
        teachers += [_teacher(600, lessons=False, active=False)]
        return hours_balance(
            demand={(10, 1): 600}, placed={(10, 1): 600}, unplaced={}, teachers=teachers, weeks=1
        )

    _require_hours("R", report(1))
    with pytest.raises(AssertionError, match="without lessons"):
        _require_hours("R", report(2))


# --- CLI and report shell ---


def test_parse_args_accepts_phase_3(tmp_path: Path):
    assert PHASE_RUNNERS[3] is run_phase_3

    args = parse_args(["--handover-dir", str(tmp_path), "--phase", "3"])

    assert args.phase == 3


class _DisposableEngine:
    async def dispose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_run_phase_3_failed_step_still_writes_report_with_failed_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    loaded = SimpleNamespace(
        engine=_DisposableEngine(),
        bootstrap_engine=_DisposableEngine(),
        output_dir=tmp_path,
        cfg={},
    )

    async def fake_load_school(config: object, *, label: str, prefix: str):
        assert (label, prefix) == ("P3", "p3")
        return loaded

    monkeypatch.setattr(school_acceptance, "_load_school", fake_load_school)

    config = SimpleNamespace(phase=3, output_dir=tmp_path, expected_json=None)

    with pytest.raises(AssertionError, match="folhas_operacionais"):
        await run_phase_3(config)

    report = json.loads((tmp_path / "acceptance-phase-3.json").read_text(encoding="utf-8"))
    assert report["phase"] == 3
    assert report["failed_at"] == "parse_phase_3_config"
    assert report["metrics"] == {}
    assert report["timings_s"] == {}
    assert report["memory_mib"] == {}
    assert "AssertionError" in report["error"]
