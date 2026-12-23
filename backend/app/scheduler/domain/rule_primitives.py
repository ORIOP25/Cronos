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


@dataclass(frozen=True)
class AssignmentBlock:
    """One assignment cannot have a lesson during ``period``, in any building.

    ``rule_id`` names the rule for diagnostics only. It is neither compared nor
    serialized, so equal rules have the effect, and the digest, of one (F4-R12).
    """

    assignment_id: int
    period: Period
    rule_id: int | None = field(default=None, compare=False)


def _key(block: AssignmentBlock) -> tuple:
    return (block.assignment_id, block.period.start_utc, block.period.end_utc)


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
class SchoolRuleSet:
    assignment_blocks: tuple[AssignmentBlock, ...] = ()
    class_hours: ClassHourRules | None = None
    teacher_limits: tuple[TeacherWeekLimit, ...] = ()
    role_margins: tuple[RoleMarginDay, ...] = ()
    block_rules: BlockRules | None = None

    def __post_init__(self) -> None:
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

    @classmethod
    def of(
        cls,
        blocks: Iterable[AssignmentBlock],
        class_hours: ClassHourRules | None = None,
        teacher_limits: Iterable[TeacherWeekLimit] = (),
        role_margins: Iterable[RoleMarginDay] = (),
        block_rules: BlockRules | None = None,
    ) -> SchoolRuleSet | None:
        """An empty set is ``None``, so a school without rules stays as before (F4-I06)."""
        blocks = tuple(blocks)
        hours = class_hours or None
        limits, margins = tuple(teacher_limits), tuple(role_margins)
        if not (blocks or hours or limits or margins or block_rules):
            return None
        return cls(blocks, hours, limits, margins, block_rules)

    def blocks(self, assignment_id: int, period: Period) -> bool:
        return any(
            row.period.overlaps(period)
            for row in self._days.get((assignment_id, period.school_date), ())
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
        return cls.of(
            blocks,
            ClassHourRules.from_dict(hours) if hours else None,
            limits,
            margins,
            BlockRules.from_dict(shapes) if shapes else None,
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
        return hashlib.sha256(text.encode()).hexdigest()
