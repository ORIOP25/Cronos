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
from functools import cached_property
from typing import Any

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

    def turns_for(self, building_id: int | None) -> tuple[Interval, ...]:
        return next((turns for key, turns in self.lunch_turns if key == building_id), ())

    def to_dict(self) -> dict[str, Any]:
        short = self.short_day
        return {
            "max_day_minutes": self.max_day_minutes,
            "max_week_minutes": self.max_week_minutes,
            "short_day": [short.single, short.each, short.with_group] if short else None,
            "lunch_turns": [
                [building_id, [list(turn) for turn in turns]]
                for building_id, turns in self.lunch_turns
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ClassHourRules:
        short = data["short_day"]
        return cls(
            data["max_day_minutes"],
            data["max_week_minutes"],
            ShortDay(*short) if short else None,
            tuple((building_id, turns) for building_id, turns in data["lunch_turns"]),
        )


@dataclass(frozen=True)
class SchoolRuleSet:
    assignment_blocks: tuple[AssignmentBlock, ...] = ()
    class_hours: ClassHourRules | None = None

    def __post_init__(self) -> None:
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
        cls, blocks: Iterable[AssignmentBlock], class_hours: ClassHourRules | None = None
    ) -> SchoolRuleSet | None:
        """An empty set is ``None``, so a school without rules stays as before (F4-I06)."""
        blocks = tuple(blocks)
        hours = class_hours or None
        return cls(blocks, hours) if blocks or hours else None

    def blocks(self, assignment_id: int, period: Period) -> bool:
        return any(
            row.period.overlaps(period)
            for row in self._days.get((assignment_id, period.school_date), ())
        )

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
        return cls.of(blocks, ClassHourRules.from_dict(hours) if hours else None)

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
        return hashlib.sha256(text.encode()).hexdigest()
