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
class SchoolRuleSet:
    assignment_blocks: tuple[AssignmentBlock, ...] = ()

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
    def of(cls, blocks: Iterable[AssignmentBlock]) -> SchoolRuleSet | None:
        """An empty set is ``None``, so a school without rules stays as before (F4-I06)."""
        blocks = tuple(blocks)
        return cls(blocks) if blocks else None

    def blocks(self, assignment_id: int, period: Period) -> bool:
        return any(
            row.period.overlaps(period)
            for row in self._days.get((assignment_id, period.school_date), ())
        )

    def to_dict(self) -> dict[str, Any]:
        return {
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

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> SchoolRuleSet | None:
        if data is None:
            return None
        return cls.of(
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

    def cache_text(self) -> str:
        """A short key of the whole set: every cached window appends it."""
        return self._digest

    @cached_property
    def _digest(self) -> str:
        text = ";".join(
            f"{row.assignment_id}:{row.period.start_utc.isoformat()}-{row.period.end_utc.isoformat()}"
            for row in self.assignment_blocks
        )
        return hashlib.sha256(text.encode()).hexdigest()
