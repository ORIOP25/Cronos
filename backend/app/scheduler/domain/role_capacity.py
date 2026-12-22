"""Pure role-capacity rules (W22, F3-D32..D37, F3-R13..R15, F3-R31).

A teacher's non-protected roles reserve a weekly share of their available
teaching time: the school counts the annual minutes over ``role_weeks_per_year``
weeks and keeps ``role_margin_percent`` of that share for lessons. Protected
roles have fixed slots that forbid teaching outright, and every meeting a
teacher attends forbids teaching during its real interval. Meetings linked to a
role type count toward that role's weekly reserve without double counting.

No clock, database, solver or environment access: the values come from the
snapshot and the functions only compute.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, time, timedelta
from fractions import Fraction

from app.scheduler.domain.availability_marks import alternation_week
from app.scheduler.domain.calendar import Period

DEFAULT_ROLE_WEEKS_PER_YEAR = 40
DEFAULT_ROLE_MARGIN_PERCENT = 50


def _minute_of_day(value: time) -> int:
    return value.hour * 60 + value.minute


def _check_local_time(value: time, name: str) -> None:
    if type(value) is not time or value.tzinfo is not None or value.second or value.microsecond:
        raise ValueError(f"{name} must be a naive minute-precision local time.")


@dataclass(frozen=True)
class TeacherRole:
    """Annual role minutes of one teacher for one school role type."""

    teacher_id: int
    role_type_id: int
    annual_minutes: int
    protected: bool = False

    def __post_init__(self) -> None:
        for name in ("teacher_id", "role_type_id", "annual_minutes"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer.")
        if type(self.protected) is not bool:
            raise ValueError("The protected flag must be a boolean.")


@dataclass(frozen=True)
class ProtectedRoleSlot:
    """Recurring protected role interval of one teacher (F3-D34)."""

    teacher_id: int
    weekday: int
    start_local: time
    end_local: time
    week: int = 1
    alternation_start: date | None = None

    def __post_init__(self) -> None:
        if type(self.teacher_id) is not int or self.teacher_id <= 0:
            raise ValueError("A protected role slot needs a positive teacher ID.")
        if type(self.weekday) is not int or not 0 <= self.weekday <= 6:
            raise ValueError("Protected role weekdays must be numbers from 0 to 6.")
        _check_local_time(self.start_local, "start_local")
        _check_local_time(self.end_local, "end_local")
        if self.start_local >= self.end_local:
            raise ValueError("A protected role slot must have a positive duration.")
        if type(self.week) is not int or self.week not in (1, 2):
            raise ValueError("A protected role slot week must be 1 or 2.")
        if self.alternation_start is not None and type(self.alternation_start) is not date:
            raise ValueError("The alternation start must be a date when present.")

    @property
    def interval(self) -> tuple[int, int]:
        return _minute_of_day(self.start_local), _minute_of_day(self.end_local)

    def applies_on(self, day: date) -> bool:
        """The slot applies on its weekday and alternation week (F3-I05)."""
        return day.weekday() == self.weekday and (
            alternation_week(day, self.alternation_start) == self.week
        )

    def overlaps(self, period: Period) -> bool:
        start, end = self.interval
        return start < _minute_of_day(period.end_local) and _minute_of_day(period.start_local) < end


@dataclass(frozen=True)
class TeacherMeeting:
    """One meeting block for one participating teacher (F3-D36, F3-R15)."""

    teacher_id: int
    school_date: date
    start_local: time
    end_local: time
    role_type_id: int | None = None

    def __post_init__(self) -> None:
        if type(self.teacher_id) is not int or self.teacher_id <= 0:
            raise ValueError("A teacher meeting needs a positive teacher ID.")
        if type(self.school_date) is not date:
            raise ValueError("A meeting needs a school date.")
        _check_local_time(self.start_local, "start_local")
        _check_local_time(self.end_local, "end_local")
        if self.start_local >= self.end_local:
            raise ValueError("A meeting must have a positive duration.")
        if self.role_type_id is not None and (
            type(self.role_type_id) is not int or self.role_type_id <= 0
        ):
            raise ValueError("A meeting role type ID must be positive when present.")

    @property
    def interval(self) -> tuple[int, int]:
        return _minute_of_day(self.start_local), _minute_of_day(self.end_local)

    @property
    def duration_minutes(self) -> int:
        return _minute_of_day(self.end_local) - _minute_of_day(self.start_local)

    def overlaps(self, period: Period) -> bool:
        return self.school_date == period.school_date and (
            self.start_local < period.end_local and period.start_local < self.end_local
        )


def iso_week_of(day: date) -> tuple[int, int]:
    iso = day.isocalendar()
    return iso.year, iso.week


def union_minutes(intervals: Sequence[tuple[int, int]]) -> int:
    """Total minutes of the union, merging overlapping and touching intervals."""
    total = 0
    current_start: int | None = None
    current_end = 0
    for start, end in sorted(intervals):
        if current_start is None:
            current_start, current_end = start, end
        elif start <= current_end:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    if current_start is not None:
        total += current_end - current_start
    return total


def non_yielding_minutes(
    teacher_id: int,
    roles: Sequence[TeacherRole],
    meetings: Sequence[TeacherMeeting],
    iso_year: int,
    iso_week: int,
    *,
    weeks_per_year: int = DEFAULT_ROLE_WEEKS_PER_YEAR,
    margin_percent: int | Fraction = DEFAULT_ROLE_MARGIN_PERCENT,
) -> int | None:
    """Weekly role minutes that cannot yield to lessons, or None without roles.

    Non-protected roles are grouped by role type. The weekly share that does not
    yield is rounded up to the minute and reduced by the meetings in the ISO week
    linked to that role type (never below zero). Protected roles do not take part
    in this reserve; their slots simply forbid teaching (F3-D33, F3-R31).
    """
    if type(weeks_per_year) is not int or weeks_per_year <= 0:
        raise ValueError("Role weeks per year must be a positive integer.")
    if type(margin_percent) not in (int, Fraction) or not 0 <= margin_percent <= 100:
        raise ValueError("The role margin must be between 0 and 100 percent.")
    annual_by_type: dict[int, int] = defaultdict(int)
    for role in roles:
        if role.teacher_id == teacher_id and not role.protected:
            annual_by_type[role.role_type_id] += role.annual_minutes
    if not annual_by_type:
        return None
    meeting_intervals: dict[int, dict[date, list[tuple[int, int]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for meeting in meetings:
        if (
            meeting.teacher_id == teacher_id
            and meeting.role_type_id is not None
            and iso_week_of(meeting.school_date) == (iso_year, iso_week)
        ):
            meeting_intervals[meeting.role_type_id][meeting.school_date].append(meeting.interval)
    meeting_minutes_by_type = {
        role_type_id: sum(union_minutes(intervals) for intervals in by_day.values())
        for role_type_id, by_day in meeting_intervals.items()
    }
    kept_fraction = Fraction(100 - margin_percent) / 100
    total = 0
    for role_type_id, annual_minutes in annual_by_type.items():
        weekly = Fraction(annual_minutes, weeks_per_year)
        reserved = math.ceil(weekly * kept_fraction)
        total += max(0, reserved - meeting_minutes_by_type.get(role_type_id, 0))
    return total


def period_forbidden(
    teacher_id: int,
    period: Period,
    slots: Sequence[ProtectedRoleSlot] = (),
    meetings: Sequence[TeacherMeeting] = (),
) -> bool:
    """True when a protected role slot or a meeting forbids teaching this period."""
    return any(
        slot.teacher_id == teacher_id
        and slot.applies_on(period.school_date)
        and slot.overlaps(period)
        for slot in slots
    ) or any(meeting.teacher_id == teacher_id and meeting.overlaps(period) for meeting in meetings)


def _interval_blocked_by_building(
    start: int,
    end: int,
    building_id: int | None,
    forbidden: Sequence[tuple[int, int, int | None]],
) -> bool:
    return any(
        start < forbidden_end
        and forbidden_start < end
        and (building_id is None or forbidden_building is None or building_id == forbidden_building)
        for forbidden_start, forbidden_end, forbidden_building in forbidden
    )


def available_minutes(
    iso_year: int,
    iso_week: int,
    *,
    grid_intervals_by_weekday: Mapping[int, Sequence[tuple[int, int, int | None]]],
    blocked_dates: Collection[date],
    origin: date,
    hard_end_date: date,
    forbidden_intervals: Callable[[date], Sequence[tuple[int, int, int | None]]],
) -> int:
    """Union of the grid periods of the ISO week that are not forbidden (W22).

    Grid intervals and forbidden intervals carry the building they belong to.
    A building-scoped unavailability only removes that building's slots; a
    teacher-wide interval (``None``) removes every building's slot. Periods of
    different buildings that overlap in time count once.
    """
    monday = date.fromisocalendar(iso_year, iso_week, 1)
    total = 0
    for offset in range(7):
        day = monday + timedelta(days=offset)
        if day < origin or day > hard_end_date or day in blocked_dates:
            continue
        slots = grid_intervals_by_weekday.get(day.weekday(), ())
        if not slots:
            continue
        forbidden = forbidden_intervals(day)
        usable = [
            (start, end)
            for start, end, building_id in slots
            if not _interval_blocked_by_building(start, end, building_id, forbidden)
        ]
        total += union_minutes(usable)
    return total
