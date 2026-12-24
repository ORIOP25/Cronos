"""Book the lessons asked at a fixed time before a construction walk (Phase 4 S19).

Both constructors decide every other lesson around these, as around the lessons an
update retains. Each constructor is the "desk": it books tentatively and then keeps
or drops what one teacher got on one day. A pin not booked here is tried again when
the walk reaches its period, where ``pin_wants`` puts it first.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import date
from itertools import groupby
from typing import Protocol

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import PlanningSnapshot
from app.scheduler.domain.pins import open_pins, period_time
from app.scheduler.domain.rule_primitives import Pin


class PinDesk(Protocol):
    def start_pins(self) -> None: ...

    def holds_pin(self, assignment_id: int, period: Period) -> bool: ...

    def try_pin(self, assignment_id: int, period: Period) -> bool: ...

    def undo_pins(self, count: int) -> None: ...

    def keep_pins(self, teacher_id: int, day: date) -> None: ...


def book_pins(snapshot: PlanningSnapshot, desk: PinDesk) -> None:
    """Pins by date and start; the presence minimum is judged on a whole teacher day.

    A published lesson that already gives a pin is the one booked for it.
    """
    published = frozenset(
        (row.assignment_id, period_time(row.period)) for row in snapshot.baseline_lessons
    )
    groups: defaultdict[tuple[int, date], list[Pin]] = defaultdict(list)
    for pin in open_pins(snapshot):
        teacher_id = snapshot.assignment_for(pin.assignment_ids[0]).teacher_id
        groups[(teacher_id, pin.periods[0].school_date)].append(pin)
    for (teacher_id, day), pins in groups.items():
        desk.start_pins()
        for pin in pins:
            _book(desk, pin, published)
        desk.keep_pins(teacher_id, day)


def walk_steps(
    periods: Sequence[Period], ahead: Mapping[date, AbstractSet[int]]
) -> Iterator[tuple[Period, AbstractSet[int] | None]]:
    """The periods of a construction walk, each with the classes it may serve (None: all).

    A day with lessons booked ahead is walked again from its last period to its first,
    for their classes only: the day then grows backwards from the booked lesson, where
    the chronological walk had to refuse a second gap hour before it.
    """
    for day, rows in groupby(periods, key=lambda row: row.school_date):
        rows = tuple(rows)
        for period in rows:
            yield period, None
        if classes := ahead.get(day):
            for period in reversed(rows):
                yield period, classes


def _book(desk: PinDesk, pin: Pin, published: AbstractSet[tuple]) -> None:
    """The run of consecutive periods that holds them all, else one by one.

    Periods with published lessons come first, so that an update keeps them.
    """

    def is_published(assignment_id: int, period: Period) -> bool:
        return (assignment_id, period_time(period)) in published

    def unpublished(period: Period) -> bool:
        return not any(is_published(identity, period) for identity in pin.assignment_ids)

    def book_period(period: Period) -> bool:
        identities = sorted(pin.assignment_ids, key=lambda row: not is_published(row, period))
        return any(desk.try_pin(identity, period) for identity in identities)

    free = [
        period
        for period in pin.periods
        if not any(desk.holds_pin(identity, period) for identity in pin.assignment_ids)
    ]
    wanted = pin.lessons - (len(pin.periods) - len(free))
    if wanted <= 0:
        return
    runs = [free[start : start + wanted] for start in range(len(free) - wanted + 1)]
    for run in sorted(runs, key=lambda rows: sum(unpublished(row) for row in rows)):
        booked = 0
        for period in run:
            if not book_period(period):
                break
            booked += 1
        if booked == wanted:
            return
        desk.undo_pins(booked)
    for period in sorted(free, key=unpublished):
        if wanted and book_period(period):
            wanted -= 1
