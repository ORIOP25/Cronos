"""The shape of one class day: shifts, lunch turns and short days (W08, W10).

Everything is in local minutes of one day. An interval is ``(start, end)``;
``slots`` are the grid hours of the building the class follows that day. Callers
resolve the day's ``DayShape`` once; the functions never look at a snapshot, so
constructors can call them in a hot loop.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import combinations
from typing import Protocol

Interval = tuple[int, int]

_LONGEST_LUNCH_SLOTS = 2
_GROUP_LESSON_MINUTES = 120


class DayReason(StrEnum):
    CLASS_LUNCH = "CLASS_LUNCH"
    SHORT_DAY = "SHORT_DAY"


@dataclass(frozen=True)
class ShortDay:
    single: int = 180
    each: int = 120
    with_group: int = 180


@dataclass(frozen=True)
class DayShape:
    """The rules of one class day. ``turns`` replace ``lunch`` when present.

    ``lunch`` is ``(window_start, window_end, minimum_minutes)`` of the school
    lunch rule, which only separates the shifts here. ``group`` are the times of
    the class's group lessons that day.
    """

    turns: tuple[Interval, ...] = ()
    lunch: tuple[int, int, int] | None = None
    short_day: ShortDay | None = None
    max_day: int | None = None
    group: tuple[Interval, ...] = ()


class _HoursLike(Protocol):
    @property
    def short_day(self) -> ShortDay | None: ...

    @property
    def max_day_minutes(self) -> int | None: ...

    def turns_for(self, building_id: int | None) -> Sequence[Interval]: ...


class _LunchLike(Protocol):
    @property
    def window_start_minutes(self) -> int: ...

    @property
    def window_end_minutes(self) -> int: ...

    @property
    def minimum_minutes(self) -> int: ...


def day_shape_of(
    hours: _HoursLike | None,
    lunch: _LunchLike | None,
    class_building_id: int | None,
    *,
    group: Sequence[Interval] = (),
) -> DayShape:
    """The day shape from the class hour rules, the school lunch and the group hours."""
    return DayShape(
        turns=tuple(hours.turns_for(class_building_id)) if hours is not None else (),
        lunch=(
            lunch.window_start_minutes,
            lunch.window_end_minutes,
            lunch.minimum_minutes,
        )
        if lunch is not None
        else None,
        short_day=hours.short_day if hours is not None else None,
        max_day=hours.max_day_minutes if hours is not None else None,
        group=tuple(sorted(set(group))),
    )


def class_grid_slots(
    grid_slots: Sequence[tuple[int, int, int | None]], grid_building_id: int | None
) -> tuple[Interval, ...]:
    """The grid hours of the building the class follows on the date."""
    return tuple(
        (start, end)
        for start, end, building in grid_slots
        if building in (None, grid_building_id)
    )


def _minutes(intervals: Sequence[Interval]) -> int:
    return sum(end - start for start, end in intervals)


def within_minutes(intervals: Sequence[Interval], cap: int | None) -> bool:
    return cap is None or _minutes(intervals) <= cap


def _free(intervals: Sequence[Interval], start: int, end: int) -> bool:
    return all(not (left < end and start < right) for left, right in intervals)


def _lunch_breaks(intervals: Sequence[Interval], lunch: tuple[int, int, int]) -> list[Interval]:
    """Maximal free intervals inside the window that are long enough for lunch."""
    window_start, window_end, minimum = lunch
    breaks = []
    cursor = window_start
    for start, end in sorted(intervals):
        if min(start, window_end) - cursor >= minimum:
            breaks.append((cursor, min(start, window_end)))
        cursor = max(cursor, end)
    if window_end - cursor >= minimum:
        breaks.append((cursor, window_end))
    return breaks


def _splits(
    intervals: Sequence[Interval], shape: DayShape
) -> list[tuple[Interval, list[Interval], list[Interval]]] | None:
    """The two-shift readings of a day: ``(free break, before, after)``.

    An empty list means one shift. ``None`` means the day has turns and none is free.
    """
    if shape.turns:
        breaks = [turn for turn in shape.turns if _free(intervals, *turn)]
        if not breaks:
            return None
    elif shape.lunch is not None:
        breaks = _lunch_breaks(intervals, shape.lunch)
    else:
        breaks = []
    splits = []
    for start, end in breaks:
        before = [row for row in intervals if row[1] <= start]
        after = [row for row in intervals if row[0] >= end]
        if not before or not after:
            return []
        splits.append(((start, end), before, after))
    return splits


def _skipped_slots(
    before: Sequence[Interval], after: Sequence[Interval], slots: Sequence[Interval]
) -> int:
    """Grid hours that lie entirely in the lunch gap; breaks are not slots."""
    gap_start = max(end for _, end in before)
    gap_end = min(start for start, _ in after)
    return sum(1 for start, end in slots if start >= gap_start and end <= gap_end)


def _is_group_day(shape: DayShape) -> bool:
    return bool(shape.group) and _minutes(shape.group) >= _GROUP_LESSON_MINUTES


def day_reasons(
    intervals: Sequence[Interval],
    slots: Sequence[Interval],
    shape: DayShape,
) -> tuple[DayReason, ...]:
    """Why the lessons of one class day break the lunch turns or the short day.

    ``intervals`` are the class's lessons without the group lessons. On a day with
    a long group lesson, those outside its times must reach ``ShortDay.with_group``
    (R43). The daily cap is checked by ``within_minutes``.
    """
    if not intervals:
        return ()
    splits = _splits(intervals, shape)
    if splits is None:
        return (DayReason.CLASS_LUNCH,)
    # Only turns bound the lunch length (W08).
    if shape.turns and splits:
        splits = [
            row for row in splits if _skipped_slots(row[1], row[2], slots) <= _LONGEST_LUNCH_SLOTS
        ]
        if not splits:
            return (DayReason.CLASS_LUNCH,)
    short = shape.short_day
    if short is None:
        return ()
    if _is_group_day(shape):
        others = [row for row in intervals if _free(shape.group, *row)]
        if _minutes(others) < short.with_group:
            return (DayReason.SHORT_DAY,)
    total = _minutes(intervals)
    if not splits:
        complies = total >= short.single
    else:
        complies = any(
            _minutes(before) >= short.each and _minutes(after) >= short.each
            for _, before, after in splits
        )
    return () if complies else (DayReason.SHORT_DAY,)


def day_complies(intervals: Sequence[Interval], slots: Sequence[Interval], shape: DayShape) -> bool:
    """True when the day keeps the cap, a free lunch and the shape."""
    return (
        within_minutes(intervals, shape.max_day)
        and bool(shape.turns or not shape.lunch or _lunch_breaks(intervals, shape.lunch))
        and not day_reasons(intervals, slots, shape)
    )


def _nearest(side: Sequence[Interval], minutes: int) -> list[Interval]:
    """The first hours of ``side``, ordered from the lunch outwards, that reach ``minutes``."""
    chosen: list[Interval] = []
    for row in side:
        if chosen and _minutes(chosen) >= minutes:
            break
        chosen.append(row)
    return chosen


def compliant_day_possible(
    possible: Sequence[Interval], slots: Sequence[Interval], shape: DayShape
) -> bool:
    """True when some of the ``possible`` hours make a day within the cap and the shape.

    It tries, around each possible lunch, the fewest hours nearest to it on one
    side or on both. That settles a grid with hours of one length; with several
    lengths the nearest hours may pass the cap where others fit, and a group day
    asks for hours outside the group times, so it then looks at every subset.
    """

    hours = sorted(possible)
    short = shape.short_day
    single = short.single if short else 1
    each = short.each if short else 1
    if shape.turns:
        breaks = list(shape.turns)
    elif shape.lunch is not None:
        window_start, window_end, minimum = shape.lunch
        edges = {window_start, *(end for _, end in slots), *(start - minimum for start, _ in slots)}
        breaks = [
            (edge, edge + minimum) for edge in edges if window_start <= edge <= window_end - minimum
        ]
    else:
        breaks = [(24 * 60, 24 * 60)]
    for start, end in breaks:
        before = [row for row in reversed(hours) if row[1] <= start]
        after = [row for row in hours if row[0] >= end]
        attempts = [
            _nearest(before, single),
            _nearest(after, single),
            _nearest(before, each) + _nearest(after, each),
        ]
        if any(attempt and day_complies(attempt, slots, shape) for attempt in attempts):
            return True
    if not _is_group_day(shape) and len({end - start for start, end in hours}) < 2:
        return False
    return any(
        day_complies(subset, slots, shape)
        for size in range(1, len(hours) + 1)
        for subset in combinations(hours, size)
    )
