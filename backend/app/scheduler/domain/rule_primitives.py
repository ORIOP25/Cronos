"""What the engine reads from the school rules (W04, W05).

The engine never sees rule kinds: a translator turns each rule into these
primitives. ``SchoolRuleSet`` owns its serialized and cache forms, so a new
primitive changes only this module.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, time
from fractions import Fraction
from functools import cached_property
from typing import Any

from .block_shape import BlockRules
from .calendar import Period, normalize_period
from .class_day_shape import Interval, ShortDay


def _period_row(period: Period) -> list:
    return [
        period.school_date.isoformat(),
        period.start_local.strftime("%H:%M"),
        period.end_local.strftime("%H:%M"),
        period.timezone_name,
        period.building_id,
    ]


def _period_of(
    day: str, start: str, end: str, timezone_name: str, building_id: int | None
) -> Period:
    return normalize_period(
        date.fromisoformat(day),
        time.fromisoformat(start),
        time.fromisoformat(end),
        timezone_name,
        building_id,
    )


@dataclass(frozen=True)
class AssignmentBlock:
    """One assignment cannot have a lesson during ``period``, in any building.

    ``rule_id`` and ``sentence`` name the rule for diagnostics only. They are
    neither compared nor serialized, so equal rules have the effect, and the
    digest, of one (F4-R12).
    """

    assignment_id: int
    period: Period
    rule_id: int | None = field(default=None, compare=False)
    sentence: str = field(default="", compare=False)


def _key(block: AssignmentBlock) -> tuple:
    return (block.assignment_id, block.period.start_utc, block.period.end_utc)


@dataclass(frozen=True)
class ModuleHold:
    """One assignment cannot earn credit of ``module_id`` on ``days``.

    ``rule_id`` and ``sentence`` name the rule for diagnostics only.
    """

    assignment_id: int
    module_id: int
    days: tuple[date, ...]
    rule_id: int | None = field(default=None, compare=False)
    sentence: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "days", tuple(sorted(set(self.days))))


def _hold_key(hold: ModuleHold) -> tuple:
    return (hold.assignment_id, hold.module_id, hold.days)


@dataclass(frozen=True)
class SimultaneousLimit:
    """At most ``maximum`` lessons of ``assignment_ids`` share an instant on ``days``."""

    assignment_ids: tuple[int, ...]
    days: tuple[date, ...]
    maximum: int
    rule_id: int | None = field(default=None, compare=False)
    sentence: str = field(default="", compare=False)
    # The times of the group lessons that count in this limit, one entry per lesson (S21).
    given: tuple[Period, ...] = ()
    # Only the translation and the choice of group hours read it.
    subject_ids: tuple[int, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "assignment_ids", tuple(sorted(set(self.assignment_ids))))
        object.__setattr__(self, "days", tuple(sorted(set(self.days))))


def _simultaneous_key(limit: SimultaneousLimit) -> tuple:
    return (limit.assignment_ids, limit.days, limit.maximum)


@dataclass(frozen=True)
class ClassOrder:
    """The order of the classes of one teacher on ``days`` (W20), never a prohibition.

    With ``max_difference_minutes`` the teacher's hours to ``class_ids`` in each
    ISO week should differ by at most that much (balance). ``None`` puts these
    classes first (priority).
    """

    teacher_id: int
    class_ids: tuple[int, ...]
    days: tuple[date, ...]
    max_difference_minutes: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "class_ids", tuple(sorted(set(self.class_ids))))
        object.__setattr__(self, "days", tuple(sorted(set(self.days))))


def _class_order_key(order: ClassOrder) -> tuple:
    difference = order.max_difference_minutes
    return (
        order.teacher_id,
        order.class_ids,
        order.days,
        difference is not None,
        difference or 0,
    )


@dataclass(frozen=True)
class ClassHourRules:
    """The school's class hours (W07, W09). ``None`` means the rule is off.

    ``lunch_turns`` holds ``(building_id, turns)`` in local minutes. The key is
    ``None`` in a school with a single building, whose classes carry none.
    """

    max_day_minutes: int | None = None
    max_week_minutes: int | None = None
    short_day: ShortDay | None = None
    lunch_turns: tuple[tuple[int | None, tuple[Interval, ...]], ...] = ()
    # ``(class_id, iso_year, iso_week, minutes)`` already given, not in the snapshot.
    given: tuple[tuple[int, int, int, int], ...] = ()

    def __post_init__(self) -> None:
        turns = tuple(
            (building_id, tuple(sorted(tuple(turn) for turn in rows)))
            for building_id, rows in sorted(self.lunch_turns, key=lambda row: row[0] or 0)
            if rows
        )
        object.__setattr__(self, "lunch_turns", turns)

    def __bool__(self) -> bool:
        return (
            self.max_day_minutes is not None
            or self.max_week_minutes is not None
            or self.short_day is not None
            or bool(self.lunch_turns)
        )

    def given_minutes(self) -> dict[tuple[int, tuple[int, int]], int]:
        return {(class_id, (year, week)): minutes for class_id, year, week, minutes in self.given}

    def turns_for(self, building_id: int | None) -> tuple[Interval, ...]:
        return next((turns for key, turns in self.lunch_turns if key == building_id), ())

    def to_dict(self) -> dict[str, Any]:
        short = self.short_day
        data = {
            "max_day_minutes": self.max_day_minutes,
            "max_week_minutes": self.max_week_minutes,
            "short_day": [short.single, short.each, short.with_group] if short else None,
            "lunch_turns": [
                [building_id, [list(turn) for turn in turns]]
                for building_id, turns in self.lunch_turns
            ],
        }
        if self.given:
            data["given"] = [list(row) for row in self.given]
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ClassHourRules:
        short = data["short_day"]
        return cls(
            data["max_day_minutes"],
            data["max_week_minutes"],
            ShortDay(*short) if short else None,
            tuple((building_id, turns) for building_id, turns in data["lunch_turns"]),
            tuple(tuple(row) for row in data.get("given", ())),
        )


@dataclass(frozen=True)
class TeacherWeekLimit:
    """One teacher in one ISO week, counting the lessons of ``class_ids`` on ``days``.

    No classes means every lesson. ``max_minutes`` and ``max_days`` are invariants;
    ``min_minutes`` is a request. ``rule_id`` and ``sentence`` only name the rule.
    """

    teacher_id: int
    days: tuple[date, ...]
    class_ids: tuple[int, ...] = ()
    min_minutes: int | None = None
    max_minutes: int | None = None
    max_days: int | None = None
    rule_id: int | None = field(default=None, compare=False)
    sentence: str = field(default="", compare=False)

    def counts(self, class_ids: Iterable[int]) -> bool:
        return not self.class_ids or any(class_id in self.class_ids for class_id in class_ids)

    def row(self) -> list:
        return [
            self.teacher_id,
            [day.isoformat() for day in self.days],
            list(self.class_ids),
            self.min_minutes,
            self.max_minutes,
            self.max_days,
        ]


@dataclass(frozen=True, order=True)
class RoleMarginDay:
    """The role margin of one teacher on one date, instead of the school's."""

    teacher_id: int
    day: date
    percent: int


def _limit_key(limit: TeacherWeekLimit) -> str:
    return str(limit.row())


@dataclass(frozen=True)
class RoomChoice:
    """Rooms one assignment may use on ``days``; empty days means every day.

    ``allowed`` is ``None`` when the rules do not restrict the eligible rooms.
    ``preferred`` ranks the rooms one by one in order, ``relaxed`` marks the
    dropped required rooms that rank before the class home room, and
    ``course_rooms`` are the rooms of the class course, which share one rank.
    ``rule_id``, ``sentence``, ``too_small`` and ``too_small_detail`` only inform diagnostics.
    """

    assignment_id: int
    days: tuple[date, ...] = ()
    allowed: frozenset[int] | None = None
    preferred: tuple[int, ...] = ()
    relaxed: tuple[int, ...] = ()
    course_rooms: tuple[int, ...] = ()
    rule_id: int | None = field(default=None, compare=False)
    sentence: str = field(default="", compare=False)
    too_small: tuple[str, ...] = field(default=(), compare=False)
    too_small_detail: tuple[str, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "days", tuple(sorted(set(self.days))))
        if self.allowed is not None:
            object.__setattr__(self, "allowed", frozenset(self.allowed))
        object.__setattr__(self, "preferred", tuple(dict.fromkeys(self.preferred)))
        object.__setattr__(self, "relaxed", tuple(self.relaxed))
        object.__setattr__(self, "course_rooms", tuple(self.course_rooms))
        object.__setattr__(self, "too_small", tuple(self.too_small))
        object.__setattr__(self, "too_small_detail", tuple(self.too_small_detail))


def _room_choice_key(choice: RoomChoice) -> tuple:
    allowed = None if choice.allowed is None else tuple(sorted(choice.allowed))
    return (
        choice.assignment_id,
        choice.days,
        choice.allowed is None,
        allowed or (),
        choice.preferred,
        choice.relaxed,
        choice.course_rooms,
    )


@dataclass(frozen=True)
class GroupLesson:
    """One lesson of a student group: decided before the search, no module and no credit (W25).

    ``class_ids`` are the classes with students in it that day.
    """

    group_id: int
    teacher_id: int
    room_id: int
    period: Period
    class_ids: tuple[int, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "class_ids", tuple(sorted(set(self.class_ids))))


def _group_lesson_key(lesson: GroupLesson) -> tuple:
    return (lesson.period.start_utc, lesson.period.end_utc, lesson.group_id)


@dataclass(frozen=True)
class Pin:
    """``lessons`` lessons asked at one of ``periods``, a request: never an invariant."""

    assignment_ids: tuple[int, ...]  # alternatives, in order: the first with hours left teaches
    periods: tuple[Period, ...]  # same school date, chronological
    lessons: int
    rule_id: int | None = field(default=None, compare=False)
    sentence: str = field(default="", compare=False)
    # The rooms of the place where the lessons happen (S20); empty: the usual rooms.
    room_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "room_ids", tuple(sorted(set(self.room_ids))))
        object.__setattr__(self, "assignment_ids", tuple(dict.fromkeys(self.assignment_ids)))
        object.__setattr__(
            self, "periods", tuple(sorted(self.periods, key=lambda row: row.start_utc))
        )


def _pin_key(pin: Pin) -> tuple:
    return (
        pin.assignment_ids,
        tuple((row.start_utc, row.end_utc, row.building_id or 0) for row in pin.periods),
        pin.lessons,
        pin.room_ids,
    )


@dataclass(frozen=True)
class SchoolRuleSet:
    assignment_blocks: tuple[AssignmentBlock, ...] = ()
    class_hours: ClassHourRules | None = None
    teacher_limits: tuple[TeacherWeekLimit, ...] = ()
    role_margins: tuple[RoleMarginDay, ...] = ()
    block_rules: BlockRules | None = None
    module_holds: tuple[ModuleHold, ...] = ()
    simultaneous_limits: tuple[SimultaneousLimit, ...] = ()
    room_choices: tuple[RoomChoice, ...] = ()
    class_orders: tuple[ClassOrder, ...] = ()
    pins: tuple[Pin, ...] = ()
    group_lessons: tuple[GroupLesson, ...] = ()
    # What each group asked and has no hour for: ``(sentence, minutes)``, for the report only.
    group_missing: tuple[tuple[str, int], ...] = field(default=(), compare=False)
    # Derived: some pin names a place. Read on every eligibility test.
    has_places: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "group_lessons", tuple(sorted(self.group_lessons, key=_group_lesson_key))
        )
        group_days: dict[tuple[int, date], list[Period]] = {}
        for lesson in self.group_lessons:
            for class_id in lesson.class_ids:
                group_days.setdefault((class_id, lesson.period.school_date), []).append(
                    lesson.period
                )
        object.__setattr__(self, "_group_days", group_days)
        pins: dict[tuple, Pin] = {}
        for pin in sorted(self.pins, key=lambda row: (_pin_key(row), row.rule_id or 0)):
            pins.setdefault(_pin_key(pin), pin)
        object.__setattr__(self, "pins", tuple(pins.values()))
        object.__setattr__(self, "has_places", any(row.room_ids for row in self.pins))
        limits: dict[str, TeacherWeekLimit] = {}
        for limit in sorted(
            self.teacher_limits, key=lambda row: (_limit_key(row), row.rule_id or 0)
        ):
            limits.setdefault(_limit_key(limit), limit)
        object.__setattr__(self, "teacher_limits", tuple(limits.values()))
        # Two rules on one day: the higher margin, whatever the row order.
        margins: dict[tuple[int, date], int] = {}
        for row in self.role_margins:
            key = (row.teacher_id, row.day)
            margins[key] = max(row.percent, margins.get(key, 0))
        object.__setattr__(
            self,
            "role_margins",
            tuple(RoleMarginDay(*key, percent) for key, percent in sorted(margins.items())),
        )
        object.__setattr__(self, "_margins", margins)
        unique: dict[tuple, AssignmentBlock] = {}
        for block in sorted(self.assignment_blocks, key=lambda row: (_key(row), row.rule_id or 0)):
            unique.setdefault(_key(block), block)
        days: dict[tuple[int, date], list[AssignmentBlock]] = {}
        for block in unique.values():
            days.setdefault((block.assignment_id, block.period.school_date), []).append(block)
        object.__setattr__(self, "assignment_blocks", tuple(unique.values()))
        object.__setattr__(self, "_days", days)
        holds: dict[tuple, ModuleHold] = {}
        for hold in sorted(self.module_holds, key=lambda row: (_hold_key(row), row.rule_id or 0)):
            holds.setdefault(_hold_key(hold), hold)
        held: dict[tuple[int, date], list[ModuleHold]] = {}
        for hold in holds.values():
            for held_day in hold.days:
                held.setdefault((hold.assignment_id, held_day), []).append(hold)
        object.__setattr__(self, "module_holds", tuple(holds.values()))
        object.__setattr__(self, "_module_holds", held)
        simultaneous: dict[tuple, SimultaneousLimit] = {}
        for limit in sorted(
            self.simultaneous_limits,
            key=lambda row: (_simultaneous_key(row), row.rule_id or 0),
        ):
            simultaneous.setdefault(_simultaneous_key(limit), limit)
        object.__setattr__(self, "simultaneous_limits", tuple(simultaneous.values()))
        orders: dict[tuple, ClassOrder] = {}
        for order in sorted(self.class_orders, key=_class_order_key):
            orders.setdefault(_class_order_key(order), order)
        object.__setattr__(self, "class_orders", tuple(orders.values()))
        choices: dict[tuple, RoomChoice] = {}
        for choice in sorted(
            self.room_choices,
            key=lambda row: (_room_choice_key(row), row.rule_id or 0),
        ):
            choices.setdefault(_room_choice_key(choice), choice)
        object.__setattr__(self, "room_choices", tuple(choices.values()))
        by_day: dict[tuple[int, date], RoomChoice] = {}
        general: dict[int, RoomChoice] = {}
        for choice in choices.values():
            if choice.days:
                for day in choice.days:
                    by_day.setdefault((choice.assignment_id, day), choice)
            else:
                general.setdefault(choice.assignment_id, choice)
        object.__setattr__(self, "_room_choices_by_day", by_day)
        object.__setattr__(self, "_room_choices_general", general)

    @classmethod
    def of(
        cls,
        blocks: Iterable[AssignmentBlock],
        class_hours: ClassHourRules | None = None,
        teacher_limits: Iterable[TeacherWeekLimit] = (),
        role_margins: Iterable[RoleMarginDay] = (),
        block_rules: BlockRules | None = None,
        module_holds: Iterable[ModuleHold] = (),
        simultaneous_limits: Iterable[SimultaneousLimit] = (),
        room_choices: Iterable[RoomChoice] = (),
        class_orders: Iterable[ClassOrder] = (),
        pins: Iterable[Pin] = (),
        group_lessons: Iterable[GroupLesson] = (),
    ) -> SchoolRuleSet | None:
        """An empty set is ``None``, so a school without rules stays as before (F4-I06)."""
        blocks = tuple(blocks)
        hours = class_hours or None
        limits, margins = tuple(teacher_limits), tuple(role_margins)
        holds, simultaneous = tuple(module_holds), tuple(simultaneous_limits)
        choices, orders = tuple(room_choices), tuple(class_orders)
        pins = tuple(pins)
        parts = (
            blocks,
            hours,
            limits,
            margins,
            block_rules,
            holds,
            simultaneous,
            choices,
            orders,
            pins,
            tuple(group_lessons),
        )
        if not any(parts):
            return None
        return cls(*parts)

    def group_periods_on(self, class_id: int, day: date) -> tuple[Period, ...]:
        """The times of the group lessons that students of the class have on the day."""
        return tuple(self._group_days.get((class_id, day), ()))

    def rooms_on(self, assignment_id: int, day: date) -> RoomChoice | None:
        choice = self._room_choices_by_day.get((assignment_id, day))
        if choice is not None:
            return choice
        return self._room_choices_general.get(assignment_id)

    def blocks(self, assignment_id: int, period: Period) -> bool:
        return any(
            row.period.overlaps(period)
            for row in self._days.get((assignment_id, period.school_date), ())
        )

    def block_on(self, assignment_id: int, period: Period) -> AssignmentBlock | None:
        """The block that refuses ``period``, choosing the lowest rule id."""
        rows = [
            row
            for row in self._days.get((assignment_id, period.school_date), ())
            if row.period.overlaps(period)
        ]
        return min(rows, key=lambda row: row.rule_id or 0, default=None)

    def module_holds_on(self, assignment_id: int, day: date) -> tuple[ModuleHold, ...]:
        return tuple(self._module_holds.get((assignment_id, day), ()))

    def module_held(self, assignment_id: int, module_id: int, day: date) -> bool:
        return any(
            hold.module_id == module_id for hold in self._module_holds.get((assignment_id, day), ())
        )

    def margin_percent(
        self, teacher_id: int, iso_year: int, iso_week: int, default: int
    ) -> int | Fraction:
        """Exact average of the Monday to Friday margins of one ISO week (W14)."""
        days = [date.fromisocalendar(iso_year, iso_week, weekday) for weekday in range(1, 6)]
        overrides = [self._margins.get((teacher_id, day)) for day in days]
        if all(value is None for value in overrides):
            return default
        return Fraction(sum(default if value is None else value for value in overrides), 5)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "assignment_blocks": [
                [
                    row.assignment_id,
                    row.period.school_date.isoformat(),
                    row.period.start_local.strftime("%H:%M"),
                    row.period.end_local.strftime("%H:%M"),
                    row.period.timezone_name,
                ]
                for row in self.assignment_blocks
            ]
        }
        if self.class_hours:
            data["class_hours"] = self.class_hours.to_dict()
        if self.teacher_limits:
            data["teacher_limits"] = [limit.row() for limit in self.teacher_limits]
        if self.role_margins:
            data["role_margins"] = [
                [row.teacher_id, row.day.isoformat(), row.percent] for row in self.role_margins
            ]
        if self.block_rules:
            data["block_rules"] = self.block_rules.to_dict()
        if self.module_holds:
            data["module_holds"] = [
                [row.assignment_id, row.module_id, [day.isoformat() for day in row.days]]
                for row in self.module_holds
            ]
        if self.simultaneous_limits:
            data["simultaneous_limits"] = [
                [list(row.assignment_ids), [day.isoformat() for day in row.days], row.maximum]
                + ([[_period_row(period) for period in row.given]] if row.given else [])
                for row in self.simultaneous_limits
            ]
        if self.room_choices:
            data["room_choices"] = [
                [
                    row.assignment_id,
                    [day.isoformat() for day in row.days],
                    None if row.allowed is None else sorted(row.allowed),
                    list(row.preferred),
                    list(row.relaxed),
                    list(row.course_rooms),
                ]
                for row in self.room_choices
            ]
        if self.class_orders:
            data["class_orders"] = [
                [
                    row.teacher_id,
                    list(row.class_ids),
                    [day.isoformat() for day in row.days],
                    row.max_difference_minutes,
                ]
                for row in self.class_orders
            ]
        if self.pins:
            data["pins"] = [
                [
                    list(row.assignment_ids),
                    row.periods[0].school_date.isoformat(),
                    [
                        [
                            period.start_local.strftime("%H:%M"),
                            period.end_local.strftime("%H:%M"),
                            period.building_id,
                        ]
                        for period in row.periods
                    ],
                    row.periods[0].timezone_name,
                    row.lessons,
                    *([list(row.room_ids)] if row.room_ids else []),
                ]
                for row in self.pins
            ]
        if self.group_lessons:
            data["group_lessons"] = [
                [row.group_id, row.teacher_id, row.room_id, list(row.class_ids)]
                + _period_row(row.period)
                for row in self.group_lessons
            ]
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> SchoolRuleSet | None:
        if data is None:
            return None
        hours = data.get("class_hours")
        blocks = (
            AssignmentBlock(
                assignment_id,
                normalize_period(
                    date.fromisoformat(day),
                    time.fromisoformat(start),
                    time.fromisoformat(end),
                    timezone_name,
                ),
            )
            for assignment_id, day, start, end, timezone_name in data["assignment_blocks"]
        )
        limits = (
            TeacherWeekLimit(
                teacher_id,
                tuple(date.fromisoformat(day) for day in days),
                tuple(class_ids),
                minimum,
                maximum,
                max_days,
            )
            for teacher_id, days, class_ids, minimum, maximum, max_days in data.get(
                "teacher_limits", ()
            )
        )
        margins = (
            RoleMarginDay(teacher_id, date.fromisoformat(day), percent)
            for teacher_id, day, percent in data.get("role_margins", ())
        )
        shapes = data.get("block_rules")
        holds = (
            ModuleHold(
                assignment_id,
                module_id,
                tuple(date.fromisoformat(day) for day in days),
            )
            for assignment_id, module_id, days in data.get("module_holds", ())
        )
        simultaneous = (
            SimultaneousLimit(
                tuple(assignment_ids),
                tuple(date.fromisoformat(day) for day in days),
                maximum,
                given=tuple(_period_of(*row) for row in given[0]) if given else (),
            )
            for assignment_ids, days, maximum, *given in data.get("simultaneous_limits", ())
        )
        choices = (
            RoomChoice(
                assignment_id,
                tuple(date.fromisoformat(day) for day in days),
                None if allowed is None else frozenset(allowed),
                tuple(preferred),
                tuple(relaxed),
                tuple(course),
            )
            for assignment_id, days, allowed, preferred, relaxed, course in data.get(
                "room_choices", ()
            )
        )
        orders = (
            ClassOrder(
                teacher_id,
                tuple(class_ids),
                tuple(date.fromisoformat(day) for day in days),
                difference,
            )
            for teacher_id, class_ids, days, difference in data.get("class_orders", ())
        )
        pins = (
            Pin(
                tuple(assignment_ids),
                tuple(
                    normalize_period(
                        date.fromisoformat(day),
                        time.fromisoformat(start),
                        time.fromisoformat(end),
                        timezone_name,
                        building_id,
                    )
                    for start, end, building_id in hours
                ),
                lessons,
                room_ids=tuple(rooms[0]) if rooms else (),
            )
            for assignment_ids, day, hours, timezone_name, lessons, *rooms in data.get("pins", ())
        )
        group_lessons = (
            GroupLesson(group_id, teacher_id, room_id, _period_of(*period), tuple(class_ids))
            for group_id, teacher_id, room_id, class_ids, *period in data.get("group_lessons", ())
        )
        return cls.of(
            blocks,
            ClassHourRules.from_dict(hours) if hours else None,
            limits,
            margins,
            BlockRules.from_dict(shapes) if shapes else None,
            holds,
            simultaneous,
            choices,
            orders,
            pins,
            group_lessons,
        )

    def cache_text(self) -> str:
        """A short key of the whole set: every cached window appends it."""
        return self._digest

    @cached_property
    def _digest(self) -> str:
        text = ";".join(
            f"{row.assignment_id}:{row.period.start_utc.isoformat()}-{row.period.end_utc.isoformat()}"
            for row in self.assignment_blocks
        )
        if self.class_hours:
            text += f"|{self.class_hours.to_dict()}"
        if self.teacher_limits or self.role_margins:
            data = self.to_dict()
            text += f"|{data.get('teacher_limits')}|{data.get('role_margins')}"
        if self.block_rules:
            text += f"|{self.block_rules.to_dict()}"
        if self.module_holds:
            text += f"|{self.to_dict().get('module_holds')}"
        if self.simultaneous_limits:
            text += f"|{self.to_dict().get('simultaneous_limits')}"
        if self.room_choices:
            text += f"|{self.to_dict().get('room_choices')}"
        if self.class_orders:
            text += f"|{self.to_dict().get('class_orders')}"
        if self.pins:
            text += f"|{self.to_dict().get('pins')}"
        if self.group_lessons:
            text += f"|{self.to_dict().get('group_lessons')}"
        return hashlib.sha256(text.encode()).hexdigest()
