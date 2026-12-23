"""Lesson blocks of one assignment on one day, and the primitives behind them (Phase 4).

Lessons are consecutive when no grid period of the building lies between them: a
break does not cut a block, a skipped period does.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from datetime import date
from functools import lru_cache

from .class_day_shape import DayShape, Interval


@dataclass(frozen=True, order=True)
class BlockLimits:
    """The block values of an assignment on one date; ``None`` is no rule."""

    block_min: int | None = None
    block_max: int | None = None
    day_max: int | None = None
    single_shift: bool = False


@dataclass(frozen=True, order=True)
class AssignmentShape:
    """The block values the subject of one assignment brings, and its concentration."""

    assignment_id: int
    block_min: int | None = None
    block_max: int | None = None
    day_max: int | None = None
    single_shift: bool = False
    concentrated: bool = False
    # Only for the exception list; never serialised, so it is in no digest.
    subject_name: str | None = field(default=None, compare=False)

    @property
    def limits(self) -> BlockLimits | None:
        values = BlockLimits(self.block_min, self.block_max, self.day_max, self.single_shift)
        empty = values == BlockLimits()  # NOSONAR - a dataclass compares by value
        return None if empty else values


@dataclass(frozen=True)
class BlockException:
    """Values that replace the subject ones of one assignment on some dates."""

    assignment_id: int
    days: tuple[date, ...]
    block_min: int | None = None
    block_max: int | None = None
    day_max: int | None = None
    both_shifts: bool = False


def _replaced(base: BlockLimits, rows: Sequence[BlockException]) -> BlockLimits:
    """The values in force; between exceptions the most permissive value wins."""
    minimums = [row.block_min for row in rows if row.block_min is not None]
    maximums = [row.block_max for row in rows if row.block_max is not None]
    day_maximums = [row.day_max for row in rows if row.day_max is not None]
    block_max = max(maximums) if maximums else base.block_max
    day_max = max(day_maximums) if day_maximums else base.day_max
    if maximums and day_max is not None:
        day_max = max(day_max, block_max)
    block_min = min(minimums) if minimums else base.block_min
    if block_min is not None:
        # An exception that lowers a maximum lowers the request with it.
        block_min = min(value for value in (block_min, block_max, day_max) if value)
    return BlockLimits(
        block_min,
        block_max,
        day_max,
        base.single_shift and not any(row.both_shifts for row in rows),
    )


@dataclass(frozen=True)
class BlockRules:
    """Every block and concentration rule of a school, by assignment."""

    shapes: tuple[AssignmentShape, ...]
    exceptions: tuple[BlockException, ...] = ()
    # ``(assignment_id, day, start_minute, end_minute)`` already given from today on,
    # which the snapshot's lessons do not hold.
    given: tuple[tuple[int, date, int, int], ...] = ()

    def __post_init__(self) -> None:
        shapes = tuple(sorted(self.shapes))
        ordered = tuple(
            sorted(
                set(self.exceptions),
                key=lambda row: (row.assignment_id, row.days, repr(row)),
            )
        )
        object.__setattr__(self, "shapes", shapes)
        object.__setattr__(self, "exceptions", ordered)
        by_day: dict[tuple[int, date], list[BlockException]] = {}
        for row in ordered:
            for day in row.days:
                by_day.setdefault((row.assignment_id, day), []).append(row)
        object.__setattr__(self, "_shapes", {row.assignment_id: row for row in shapes})
        object.__setattr__(self, "_by_day", by_day)
        object.__setattr__(self, "given", tuple(sorted(self.given)))
        taught: dict[tuple[int, date], list[Interval]] = {}
        for assignment_id, day, start, end in self.given:
            taught.setdefault((assignment_id, day), []).append((start, end))
        object.__setattr__(self, "_given", taught)

    def given_on(self, assignment_id: int, day: date) -> list[Interval]:
        return list(self._given.get((assignment_id, day), ()))

    def limits_on(self, assignment_id: int, day: date) -> BlockLimits | None:
        """An exception never creates a rule for a subject without block values."""
        shape = self._shapes.get(assignment_id)
        base = shape.limits if shape is not None else None
        if base is None:
            return None
        rows = self._by_day.get((assignment_id, day))
        return _replaced(base, rows) if rows else base

    def concentrated(self) -> frozenset[int]:
        return frozenset(row.assignment_id for row in self.shapes if row.concentrated)

    def without_minimum(self, identities: AbstractSet[int]) -> BlockRules:
        """The same limits, but one lesson is a whole block for these assignments.

        The value stays set: an exception only applies to a subject with block values.
        """

        def drop(rows):
            return tuple(
                replace(row, block_min=1)
                if row.assignment_id in identities and row.block_min is not None
                else row
                for row in rows
            )

        shapes, exceptions = drop(self.shapes), drop(self.exceptions)
        return replace(self, shapes=shapes, exceptions=exceptions)  # NOSONAR - returns BlockRules

    def to_dict(self) -> dict:
        data: dict = {
            "shapes": [
                {key: value for key, value in _row_dict(row).items() if key != "subject_name"}
                for row in self.shapes
            ]
        }
        if self.exceptions:
            data["exceptions"] = [
                {**_row_dict(row), "days": [day.isoformat() for day in row.days]}
                for row in self.exceptions
            ]
        if self.given:
            data["given"] = [
                [identity, day.isoformat(), start, end] for identity, day, start, end in self.given
            ]
        return data

    @classmethod
    def from_dict(cls, data: Mapping) -> BlockRules:
        return cls(
            tuple(AssignmentShape(**row) for row in data["shapes"]),
            tuple(
                BlockException(
                    **{**row, "days": tuple(date.fromisoformat(day) for day in row["days"])}
                )
                for row in data.get("exceptions", ())
            ),
            tuple(
                (identity, date.fromisoformat(day), start, end)
                for identity, day, start, end in data.get("given", ())
            ),
        )


def _row_dict(row) -> dict:
    return {name: value for name, value in vars(row).items() if value not in (None, False)}


def adjacent(left: Interval, right: Interval, slots: Sequence[Interval]) -> bool:
    """True when no grid period lies between the two lessons, ``left`` first."""
    return left[1] <= right[0] and not any(
        start >= left[1] and end <= right[0] for start, end in slots
    )


def runs(intervals: Sequence[Interval], slots: Sequence[Interval]) -> list[list[Interval]]:
    """The blocks of one assignment on one day."""
    found: list[list[Interval]] = []
    for interval in sorted(intervals):
        if found and adjacent(found[-1][-1], interval, slots):
            found[-1].append(interval)
        else:
            found.append([interval])
    return found


def shifts_apart(first: Interval, second: Interval, shapes: Sequence[DayShape]) -> bool:
    """True when a lunch (W08) of one of the classes can lie between the two lessons."""
    early, late = sorted((first, second))
    return any(_lunch_between(early, late, shape) for shape in shapes)


def _lunch_between(early: Interval, late: Interval, shape: DayShape) -> bool:
    if shape.turns:
        return any(early[1] <= start and late[0] >= end for start, end in shape.turns)
    if shape.lunch is None:
        return False
    start, end, minimum = shape.lunch
    return min(late[0], end) - max(early[1], start) >= minimum


@lru_cache(maxsize=4096)
def most_lessons(
    intervals: tuple[Interval, ...],
    limits: BlockLimits,
    slots: tuple[Interval, ...],
    shapes: tuple[DayShape, ...],
) -> int:
    """The most lessons of one assignment the hard limits leave in the free hours of a day."""
    sides = [intervals]
    if limits.single_shift:
        # Each side holds the hours that may share a day with its first lesson to end.
        sides = [
            tuple(
                row
                for row in intervals
                if row[1] >= pivot[1] and not shifts_apart(pivot, row, shapes)
            )
            for pivot in intervals
        ]
    most = max(
        sum(
            len(run) - (len(run) // (limits.block_max + 1) if limits.block_max else 0)
            for run in runs(side, slots)
        )
        for side in sides
    )
    return most if limits.day_max is None else min(most, limits.day_max)


def block_breaches(
    intervals: Sequence[Interval],
    limits: BlockLimits,
    slots: Sequence[Interval],
    shapes: Sequence[DayShape],
    editable: frozenset[Interval] | None = None,
) -> list[str]:
    """The hard limits one assignment day breaks through an editable lesson.

    ``editable`` of ``None`` means every lesson is; facts alone never break a rule.
    """

    def touches(rows) -> bool:
        return editable is None or any(row in editable for row in rows)

    found = []
    if limits.block_max is not None and any(
        len(run) > limits.block_max and touches(run) for run in runs(intervals, slots)
    ):
        found.append("block_max")
    if limits.day_max is not None and len(intervals) > limits.day_max and touches(intervals):
        found.append("block_day_max")
    if limits.single_shift and any(
        shifts_apart(first, second, shapes) and touches((first, second))
        for index, first in enumerate(intervals)
        for second in intervals[index + 1 :]
    ):
        found.append("block_single_shift")
    return found
