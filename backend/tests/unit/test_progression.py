"""Unit tests for Phase 2 S9: pure progression rules (F2-D18..D25, W12, W15)."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import date, time, timedelta
from types import SimpleNamespace

import pytest

from app.scheduler.domain.progression import (
    CAUSE_CLASS_WITHOUT_FREE_HOURS,
    CAUSE_MODULE_WITHOUT_TEACHER,
    CAUSE_NO_SCHOOL_DAYS,
    CAUSE_TEACHER_WITHOUT_FREE_HOURS,
    RISK_DOES_NOT_FIT,
    RISK_NEEDS_EXTENSION,
    RISK_ON_TRACK,
    ClassInput,
    ModuleInput,
    ProgressionCalendar,
    ProgressionInput,
    Slot,
    SubjectInput,
    TeacherRef,
    _days,
    _slots_by_weekday,
    _teacher_window_capacity,
    compute_progression,
)
from app.services.progression_service import _swapped_impossible

TEACHER_ID = 1
SUBJECT_ID = 10


def _weekly_slots(per_day: int = 1, minutes: int = 60) -> tuple[Slot, ...]:
    return tuple(
        Slot(slot_id=weekday * 100 + index, weekday=weekday, minutes=minutes)
        for weekday in range(5)
        for index in range(per_day)
    )


def _calendar(
    *,
    first: date,
    preferred: date,
    hard: date | None = None,
    slots: tuple[Slot, ...] | None = None,
    blocked: frozenset[date] = frozenset(),
    class_blocked: dict[int, frozenset[date]] | None = None,
    class_impossible: dict[int, frozenset[int]] | None = None,
    teacher_impossible: dict[int, frozenset[int]] | None = None,
    today: date | None = None,
) -> ProgressionCalendar:
    return ProgressionCalendar(
        today=today or first,
        start_date=first,
        preferred_end_date=preferred,
        hard_end_date=hard or preferred,
        slots=slots or _weekly_slots(),
        blocked_dates=blocked,
        class_blocked_dates=class_blocked or {},
        class_impossible_slots=class_impossible or {},
        teacher_impossible_slots=teacher_impossible or {},
    )


def _module(
    module_id: int = 1,
    required_minutes: int = 600,
    *,
    teacher_id: int | None = TEACHER_ID,
    executed_minutes: int = 0,
    scheduled_minutes: int = 0,
    unplaced_minutes: int = 0,
    joint_unit_key: str | None = None,
    joint_class_ids: tuple[int, ...] = (),
) -> ModuleInput:
    return ModuleInput(
        module_id=module_id,
        name=f"Módulo {module_id}",
        order=0,
        teacher_id=teacher_id,
        required_minutes=required_minutes,
        executed_minutes=executed_minutes,
        scheduled_minutes=scheduled_minutes,
        unplaced_minutes=unplaced_minutes,
        joint_unit_key=joint_unit_key,
        joint_class_ids=joint_class_ids,
    )


def _class(
    class_id: int,
    modules: tuple[ModuleInput, ...],
    *,
    name: str | None = None,
    authorized: bool = False,
) -> ClassInput:
    return ClassInput(
        class_id=class_id,
        name=name or f"{class_id}",
        course_id=1,
        subjects=(SubjectInput(SUBJECT_ID, "Matemática", modules),),
        deadline_authorized=authorized,
    )


def _teachers(*, active: bool = True) -> dict[int, TeacherRef]:
    return {TEACHER_ID: TeacherRef(TEACHER_ID, "Ana Silva", active)}


def _weekdays(first: date, last: date) -> tuple[date, ...]:
    return tuple(
        day
        for offset in range((last - first).days + 1)
        if (day := first + timedelta(days=offset)).weekday() < 5
    )


def _run(
    calendar: ProgressionCalendar,
    classes: tuple[ClassInput, ...],
    *,
    teachers: dict[int, TeacherRef] | None = None,
    has_published_version: bool = False,
):
    return compute_progression(
        ProgressionInput(
            calendar=calendar,
            teachers=_teachers() if teachers is None else teachers,
            classes=classes,
            has_published_version=has_published_version,
        )
    )


def test_f2_r12_teacher_pace_sums_classes_in_unrounded_hours_per_week() -> None:
    first = date(2026, 1, 5)
    preferred = date(2026, 9, 11)
    weekdays = _weekdays(first, preferred)
    assert len(weekdays) == 180
    blocked_for_second = frozenset(weekdays[:40])
    calendar = _calendar(
        first=first,
        preferred=preferred,
        class_blocked={2: blocked_for_second},
    )
    classes = (
        _class(1, (_module(required_minutes=80 * 60),)),
        _class(2, (_module(required_minutes=40 * 60),)),
    )

    result = _run(calendar, classes)

    first_class = result.classes[0]
    second_class = result.classes[1]
    assert first_class.school_days_left == 180
    assert first_class.weeks_left == pytest.approx(36.0)
    assert first_class.required_weekly_hours == pytest.approx(80 / 36)
    assert second_class.school_days_left == 140
    assert second_class.weeks_left == pytest.approx(28.0)
    assert second_class.required_weekly_hours == pytest.approx(40 / 28)
    assert first_class.risk_status == RISK_ON_TRACK
    assert second_class.risk_status == RISK_ON_TRACK

    (teacher,) = result.teachers
    expected = 80 / 36 + 40 / 28
    assert teacher.total_minutes == 120 * 60
    assert teacher.remaining_minutes == 120 * 60
    assert teacher.required_weekly_hours == pytest.approx(expected)
    assert round(teacher.required_weekly_hours, 2) == 3.65


def test_f2_r21_joint_module_counts_once_per_teacher() -> None:
    first = date(2026, 1, 5)
    preferred = date(2026, 7, 31)
    calendar = _calendar(first=first, preferred=preferred)
    joint = {"joint_unit_key": "group:1", "joint_class_ids": (1, 2)}
    classes = (
        _class(1, (_module(required_minutes=60 * 60, **joint),)),
        _class(2, (_module(required_minutes=60 * 60, **joint),)),
    )

    result = _run(calendar, classes)

    assert [item.remaining_minutes for item in result.classes] == [3600, 3600]
    assert [item.required_weekly_hours for item in result.classes] == [
        pytest.approx(2.0),
        pytest.approx(2.0),
    ]
    (teacher,) = result.teachers
    assert teacher.total_minutes == 3600
    assert teacher.remaining_minutes == 3600
    assert teacher.required_weekly_hours == pytest.approx(2.0)
    assert teacher.class_ids == (1, 2)


def test_f2_r21_joint_unit_uses_intersection_of_member_class_days() -> None:
    first = date(2026, 1, 5)
    preferred = date(2026, 7, 31)
    weekdays = _weekdays(first, preferred)
    assert len(weekdays) == 150
    calendar = _calendar(
        first=first,
        preferred=preferred,
        class_blocked={2: frozenset(weekdays[:50])},
    )
    joint = {"joint_unit_key": "group:1", "joint_class_ids": (1, 2)}
    classes = (
        _class(1, (_module(required_minutes=60 * 60, **joint),)),
        _class(2, (_module(required_minutes=60 * 60, **joint),)),
    )

    result = _run(calendar, classes)

    (teacher,) = result.teachers
    assert teacher.required_weekly_hours == pytest.approx(3.0)
    assert [item.school_days_left for item in result.classes] == [150, 100]


def test_f2_r11_fct_until_year_end_has_no_school_days_and_no_division() -> None:
    first = date(2026, 1, 5)
    preferred = date(2026, 1, 16)
    hard = date(2026, 1, 23)
    fct_days = frozenset(
        first + timedelta(days=offset) for offset in range((hard - first).days + 1)
    )
    calendar = _calendar(
        first=first,
        preferred=preferred,
        hard=hard,
        class_blocked={1: fct_days},
    )
    classes = (_class(1, (_module(required_minutes=10 * 60),)),)

    result = _run(calendar, classes)

    progression_class = result.classes[0]
    assert progression_class.no_school_days is True
    assert progression_class.school_days_left == 0
    assert progression_class.weeks_left == 0.0
    assert progression_class.required_weekly_hours is None
    assert progression_class.risk_status == RISK_DOES_NOT_FIT
    assert CAUSE_NO_SCHOOL_DAYS in progression_class.risk_causes


@pytest.mark.parametrize(
    ("teacher_id", "teachers"),
    [
        (TEACHER_ID, {TEACHER_ID: TeacherRef(TEACHER_ID, "Ana Silva", False)}),
        (None, {TEACHER_ID: TeacherRef(TEACHER_ID, "Ana Silva", True)}),
    ],
)
def test_f2_r23_inactive_or_missing_teacher_marks_module_without_teacher(
    teacher_id: int | None,
    teachers: dict[int, TeacherRef],
) -> None:
    first = date(2026, 1, 5)
    preferred = date(2026, 1, 9)
    calendar = _calendar(
        first=first,
        preferred=preferred,
        slots=_weekly_slots(per_day=3),
    )
    classes = (_class(1, (_module(required_minutes=600, teacher_id=teacher_id),)),)

    result = _run(calendar, classes, teachers=teachers)

    progression_class = result.classes[0]
    module = progression_class.subjects[0].modules[0]
    assert module.teacher_active is False
    assert progression_class.risk_status == RISK_DOES_NOT_FIT
    assert CAUSE_MODULE_WITHOUT_TEACHER in progression_class.risk_causes
    assert result.teachers == ()


def test_w12_pace_above_35_hours_sets_flag_without_changing_risk() -> None:
    first = date(2026, 1, 5)
    calendar = _calendar(
        first=first,
        preferred=date(2026, 1, 9),
        slots=_weekly_slots(per_day=8),
    )
    classes = (_class(1, (_module(required_minutes=36 * 60),)),)

    result = _run(calendar, classes)

    progression_class = result.classes[0]
    assert progression_class.required_weekly_hours == pytest.approx(36.0)
    assert progression_class.above_35_hours is True
    assert progression_class.risk_status == RISK_ON_TRACK
    assert result.teachers[0].above_35_hours is True


def test_f2_d21_api_keeps_unrounded_floats() -> None:
    first = date(2026, 1, 5)
    calendar = _calendar(first=first, preferred=date(2026, 1, 9))
    classes = (_class(1, (_module(required_minutes=100),)),)

    result = _run(calendar, classes)

    pace = result.classes[0].required_weekly_hours
    assert pace == pytest.approx(100 / 60)
    assert pace != 1.7
    assert result.classes[0].above_35_hours is False


def test_risk_boundaries_use_preferred_then_hard_capacity() -> None:
    first = date(2026, 1, 5)
    calendar = _calendar(
        first=first,
        preferred=date(2026, 1, 9),
        hard=date(2026, 1, 16),
    )

    fits_preferred = _run(calendar, (_class(1, (_module(required_minutes=300),)),))
    fits_hard_only = _run(calendar, (_class(1, (_module(required_minutes=450),)),))
    too_large = _run(calendar, (_class(1, (_module(required_minutes=750),)),))

    assert fits_preferred.classes[0].risk_status == RISK_ON_TRACK
    assert fits_hard_only.classes[0].risk_status == RISK_NEEDS_EXTENSION
    assert too_large.classes[0].risk_status == RISK_DOES_NOT_FIT
    assert CAUSE_CLASS_WITHOUT_FREE_HOURS in too_large.classes[0].risk_causes


def test_teacher_impossible_slots_reduce_teacher_capacity() -> None:
    first = date(2026, 1, 5)
    slots = _weekly_slots()
    calendar = _calendar(
        first=first,
        preferred=date(2026, 1, 9),
        slots=slots,
        teacher_impossible={TEACHER_ID: frozenset(slot.slot_id for slot in slots)},
    )
    classes = (_class(1, (_module(required_minutes=60),)),)

    result = _run(calendar, classes)

    progression_class = result.classes[0]
    assert progression_class.risk_status == RISK_DOES_NOT_FIT
    assert CAUSE_TEACHER_WITHOUT_FREE_HOURS in progression_class.risk_causes
    assert CAUSE_CLASS_WITHOUT_FREE_HOURS not in progression_class.risk_causes


def test_unavailable_day_removed_when_all_class_slots_are_impossible() -> None:
    first = date(2026, 1, 5)
    slots = _weekly_slots()
    monday_slots = frozenset(slot.slot_id for slot in slots if slot.weekday == 0)
    calendar = _calendar(
        first=first,
        preferred=date(2026, 1, 9),
        slots=slots,
        class_impossible={1: monday_slots},
    )
    classes = (_class(1, (_module(required_minutes=60),)),)

    result = _run(calendar, classes)

    assert result.classes[0].school_days_left == 4


def test_published_version_reports_scheduled_missing_and_unplaced() -> None:
    first = date(2026, 1, 5)
    calendar = _calendar(
        first=first,
        preferred=date(2026, 1, 9),
        slots=_weekly_slots(per_day=5),
    )
    classes = (
        _class(
            1,
            (
                _module(
                    required_minutes=900,
                    executed_minutes=0,
                    scheduled_minutes=300,
                    unplaced_minutes=600,
                ),
            ),
        ),
    )

    estimate = _run(calendar, classes, has_published_version=False)
    published = _run(calendar, classes, has_published_version=True)

    estimated_class = estimate.classes[0]
    assert estimated_class.scheduled_minutes == 0
    assert estimated_class.unplaced_minutes == 0
    assert estimated_class.missing_minutes is None
    assert estimated_class.subjects[0].missing_minutes is None
    assert estimated_class.subjects[0].modules[0].missing_minutes is None

    published_class = published.classes[0]
    assert published_class.total_minutes == 900
    assert published_class.remaining_minutes == 900
    assert published_class.scheduled_minutes == 300
    assert published_class.unplaced_minutes == 600
    assert published_class.missing_minutes == 600
    assert published_class.subjects[0].missing_minutes == 600
    assert published_class.subjects[0].modules[0].missing_minutes == 600


def test_classes_sort_by_risk_then_name() -> None:
    first = date(2026, 1, 5)
    calendar = _calendar(
        first=first,
        preferred=date(2026, 1, 9),
        hard=date(2026, 1, 16),
        slots=_weekly_slots(per_day=1),
    )
    teachers = {
        TEACHER_ID: TeacherRef(TEACHER_ID, "Ana Silva", True),
        2: TeacherRef(2, "Bia Costa", True),
    }
    classes = (
        _class(1, (_module(required_minutes=300),), name="A"),
        _class(2, (_module(required_minutes=450, teacher_id=2),), name="Z"),
        _class(
            3,
            (_module(required_minutes=60, teacher_id=None),),
            name="M",
        ),
    )

    result = _run(calendar, classes, teachers=teachers)

    assert [item.class_name for item in result.classes] == ["M", "Z", "A"]
    assert [item.risk_status for item in result.classes] == [
        RISK_DOES_NOT_FIT,
        RISK_NEEDS_EXTENSION,
        RISK_ON_TRACK,
    ]


def test_empty_school_returns_empty_result() -> None:
    calendar = _calendar(first=date(2026, 1, 5), preferred=date(2026, 1, 9))

    result = _run(calendar, ())

    assert result.classes == ()
    assert result.teachers == ()


def test_unauthorized_class_between_preferred_and_hard_needs_extension() -> None:
    calendar = _calendar(
        first=date(2026, 1, 5),
        preferred=date(2026, 1, 9),
        hard=date(2026, 1, 23),
        today=date(2026, 1, 12),
    )
    classes = (_class(1, (_module(required_minutes=300),)),)

    result = _run(calendar, classes)

    progression_class = result.classes[0]
    assert progression_class.no_school_days is False
    assert CAUSE_NO_SCHOOL_DAYS not in progression_class.risk_causes
    assert progression_class.school_days_left == 0
    assert progression_class.required_weekly_hours is None
    assert progression_class.risk_status == RISK_NEEDS_EXTENSION


def test_teacher_capacity_aggregates_demand_across_classes() -> None:
    first = date(2026, 1, 5)
    hard = date(2026, 3, 13)
    calendar = _calendar(
        first=first,
        preferred=hard,
        hard=hard,
        slots=_weekly_slots(minutes=600),
    )
    classes = tuple(
        _class(class_id, (_module(required_minutes=300 * 60),)) for class_id in (1, 2, 3)
    )

    result = _run(calendar, classes)

    assert len(result.classes) == 3
    for progression_class in result.classes:
        assert progression_class.remaining_minutes == 300 * 60
        assert progression_class.risk_status == RISK_DOES_NOT_FIT
        assert CAUSE_TEACHER_WITHOUT_FREE_HOURS in progression_class.risk_causes
        assert CAUSE_CLASS_WITHOUT_FREE_HOURS not in progression_class.risk_causes


def test_authorized_class_with_unplaced_minutes_does_not_fit() -> None:
    calendar = _calendar(
        first=date(2026, 1, 5),
        preferred=date(2026, 1, 9),
        hard=date(2026, 1, 16),
        slots=_weekly_slots(per_day=3),
    )
    classes = (
        _class(
            1,
            (_module(required_minutes=600, unplaced_minutes=600),),
            authorized=True,
        ),
    )

    result = _run(calendar, classes, has_published_version=True)

    progression_class = result.classes[0]
    assert progression_class.deadline_authorized is True
    assert progression_class.unplaced_minutes == 600
    assert progression_class.risk_status == RISK_DOES_NOT_FIT
    assert CAUSE_NO_SCHOOL_DAYS not in progression_class.risk_causes
    assert CAUSE_CLASS_WITHOUT_FREE_HOURS not in progression_class.risk_causes


def test_a_swapped_day_takes_the_weekly_marks_of_the_old_day_hour_by_hour():
    def block(slot_id, weekday, hour):
        return SimpleNamespace(
            id=slot_id, day_of_week=weekday, start_time=time(hour), end_time=time(hour + 1)
        )

    day_slots = {0: [block(1, 0, 9), block(2, 0, 11)], 1: [block(3, 1, 9), block(4, 1, 11)]}
    # Tuesday 11:00 is blank in the week; Monday takes that over and frees its 09:00.
    result = _swapped_impossible(day_slots, date(2030, 9, 9), date(2030, 9, 10), frozenset({1, 4}))

    assert result == frozenset({2})


@pytest.mark.parametrize(
    ("day_limit", "week_limit", "required", "risk"),
    [
        (None, None, 2400, RISK_ON_TRACK),
        (420, None, 2400, RISK_DOES_NOT_FIT),
        (None, 2100, 2100, RISK_ON_TRACK),
        (None, 2100, 2160, RISK_DOES_NOT_FIT),
    ],
)
def test_class_limits_bound_the_free_hours_of_a_class(
    day_limit, week_limit, required, risk
) -> None:
    first = date(2026, 1, 5)
    calendar = replace(
        _calendar(first=first, preferred=date(2026, 1, 9), slots=_weekly_slots(per_day=8)),
        class_max_day_minutes=day_limit,
        class_max_week_minutes=week_limit,
    )

    result = _run(calendar, (_class(1, (_module(required_minutes=required),)),))

    assert result.classes[0].risk_status == risk


def test_class_above_hours_flag_follows_the_school_week_limit() -> None:
    first = date(2026, 1, 5)
    calendar = replace(
        _calendar(first=first, preferred=date(2026, 1, 9), slots=_weekly_slots(per_day=8)),
        class_max_week_minutes=1800,
    )

    result = _run(calendar, (_class(1, (_module(required_minutes=31 * 60),)),))

    assert result.classes[0].above_35_hours is True
    assert result.teachers[0].above_35_hours is False


def test_hours_already_given_this_week_count_against_the_week_limit() -> None:
    """Wednesday: 30 h of a 35 h week are given, so only 5 h are left this week."""
    first = date(2026, 1, 7)
    last = date(2026, 1, 9)
    calendar = replace(
        _calendar(first=first, preferred=last, slots=_weekly_slots(per_day=8)),
        class_max_week_minutes=2100,
        class_week_given_minutes={1: 1800},
    )

    result = _run(calendar, (_class(1, (_module(required_minutes=360),)),))

    assert result.classes[0].risk_status == RISK_DOES_NOT_FIT


def _reference_teacher_window_capacity(
    calendar: ProgressionCalendar,
    class_ids: tuple[int, ...],
    end: date,
    slots_by_weekday,
    days_cache,
    teacher_id: int,
) -> int:
    class_day_sets: dict[int, set[date]] = {}
    union_days: set[date] = set()
    for class_id in class_ids:
        class_days = set(_days(calendar, (class_id,), end, slots_by_weekday, days_cache))
        class_day_sets[class_id] = class_days
        union_days.update(class_days)
    total = 0
    for day in sorted(union_days):
        present_classes = [class_id for class_id in class_ids if day in class_day_sets[class_id]]
        teacher_impossible = calendar.teacher_impossible_on(teacher_id, day)
        for slot in slots_by_weekday.get(day.weekday(), ()):
            if slot.slot_id in teacher_impossible:
                continue
            if any(
                slot.slot_id not in calendar.class_impossible_on(class_id, day)
                for class_id in present_classes
            ):
                total += slot.minutes
    return total


def test_teacher_window_capacity_matches_reference_on_seeded_random_calendars() -> None:
    rng = random.Random(20261230)
    first = date(2026, 1, 5)
    teacher_id = 99
    for case in range(150):
        slots = tuple(
            Slot(
                slot_id=index + 1,
                weekday=rng.randint(0, 6),
                minutes=rng.choice((30, 45, 50, 60, 90)),
            )
            for index in range(rng.randint(1, 12))
        )
        slot_ids = tuple(slot.slot_id for slot in slots)
        span = rng.randint(1, 21)
        end = first + timedelta(days=span)
        days = tuple(first + timedelta(days=offset) for offset in range(span + 1))
        class_count = rng.randint(1, 4)
        class_ids = tuple(range(1, class_count + 1))
        blocked_dates = frozenset(rng.sample(days, rng.randint(0, min(4, len(days)))))
        class_blocked = {}
        class_impossible = {}
        class_dated = {}
        for class_id in class_ids:
            class_blocked[class_id] = frozenset(
                rng.sample(days, rng.randint(0, min(3, len(days))))
            )
            class_impossible[class_id] = frozenset(
                rng.sample(slot_ids, rng.randint(0, min(3, len(slot_ids))))
            )
            for _ in range(rng.randint(1, 3)):
                class_dated[(class_id, rng.choice(days))] = frozenset(
                    rng.sample(slot_ids, rng.randint(0, min(3, len(slot_ids))))
                )
        teacher_impossible = {
            teacher_id: frozenset(rng.sample(slot_ids, rng.randint(0, min(3, len(slot_ids)))))
        }
        teacher_dated = {
            (teacher_id, rng.choice(days)): frozenset(
                rng.sample(slot_ids, rng.randint(0, min(3, len(slot_ids))))
            )
            for _ in range(rng.randint(1, 3))
        }
        calendar = ProgressionCalendar(
            today=first,
            start_date=first,
            preferred_end_date=end,
            hard_end_date=end,
            slots=slots,
            blocked_dates=blocked_dates,
            class_blocked_dates=class_blocked,
            class_impossible_slots=class_impossible,
            teacher_impossible_slots=teacher_impossible,
            class_dated_slots=class_dated,
            teacher_dated_slots=teacher_dated,
        )
        slots_by_weekday = _slots_by_weekday(calendar)
        expected = _reference_teacher_window_capacity(
            calendar, class_ids, end, slots_by_weekday, {}, teacher_id
        )
        actual = _teacher_window_capacity(
            calendar, class_ids, end, slots_by_weekday, {}, teacher_id
        )
        assert actual == expected, f"case {case}"
