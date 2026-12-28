"""Pure rules for the public free rooms page: free blocks and closed hours."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, time

from .school_rules import RuleKind, SchoolRule, TargetKind, in_force_on

Interval = tuple[time, time]


def _overlaps(first: Interval, second: Interval) -> bool:
    """Half-open: touching ends do not overlap."""
    return first[0] < second[1] and second[0] < first[1]


def free_intervals(
    blocks: Iterable[Interval], busy: Iterable[Interval]
) -> list[Interval]:
    """Free grid blocks of one room, joining consecutive free blocks.

    A block is free when no busy interval overlaps it. Consecutive free blocks
    of the grid join from the start of the first to the end of the last, even
    across a break in the grid.
    """
    ordered = sorted(blocks)
    spans = tuple(busy)
    free: list[Interval] = []
    previous: int | None = None
    for index, block in enumerate(ordered):
        if any(_overlaps(block, span) for span in spans):
            continue
        if free and previous == index - 1:
            free[-1] = (free[-1][0], block[1])
        else:
            free.append(block)
        previous = index
    return free


def _has_audience(rule: SchoolRule) -> bool:
    if rule.params.get("technological_only"):
        return True
    return any(
        target.kind in (TargetKind.TEACHER, TargetKind.SUBJECT, TargetKind.CLASS, TargetKind.COURSE)
        for target in rule.targets
    )


def closed_hours(
    rule: SchoolRule, day: date
) -> tuple[frozenset[int], Interval | None]:
    """Rooms closed by this rule on the day, and the closed interval.

    ``None`` as the interval means the whole day. An empty room set means the
    rule does not close any room on that day.
    """
    if not in_force_on(rule, day):
        return frozenset(), None
    if rule.kind is RuleKind.ROOM_RESERVED:
        pass
    elif rule.kind is RuleKind.ROOM_FORBIDDEN:
        if _has_audience(rule):
            return frozenset(), None
    else:
        return frozenset(), None
    rooms = frozenset(rule.ids(TargetKind.ROOM))
    if not rooms:
        return frozenset(), None
    if rule.start_time is None or rule.end_time is None:
        return rooms, None
    return rooms, (rule.start_time, rule.end_time)
