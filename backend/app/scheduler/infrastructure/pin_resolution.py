"""A FIXED_LESSON rule on its days in force, as pins (Phase 4 S19)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import TYPE_CHECKING

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.rule_primitives import Pin
from app.scheduler.domain.school_rules import SchoolRule, TargetKind

if TYPE_CHECKING:
    from app.scheduler.infrastructure.rule_translation import RuleScope


def resolve_pins(
    rule: SchoolRule,
    scope: RuleScope,
    days: Sequence[date],
    window: dict[date, Period],
    sentence: str,
) -> list[Pin]:
    """One pin per day. ``window`` holds the rule hours of each day as a period.

    Without a slot inside them (the grid changed after the rule was saved), the pin
    asks for the window itself: nothing can place it, so the shortfall shows it.
    Pins never depend on the present instant, so the digest does not move with time.
    """
    if scope.periods_by_date is None:
        return []
    (class_id,) = rule.ids(TargetKind.CLASS)
    # Empty when the rule matches no assignment any more: nothing can give it (W11).
    assignment_ids = _alternatives(rule, scope, class_id)
    # With one building the place says nothing: it is an ordinary pin.
    place = next(iter(rule.ids(TargetKind.BUILDING)), None) if scope.room_building else None
    # A place takes every slot of its hours, also in a stored rule that names a number.
    wanted = None if rule.ids(TargetKind.BUILDING) else rule.params.get("lessons")
    rooms = _place_rooms(scope, assignment_ids, place)
    # On these days the place is where the class already is: an ordinary pin.
    usual = {
        day: scope.building_on(class_id, day) == place
        and _has_usual_room(scope, assignment_ids, place)
        for day in days
    }
    slots_by_day = {
        # A place that lost its rooms cannot be given: the window itself is asked.
        day: _slots(rule, scope, class_id, day, place)
        if place is None or usual[day] or rooms
        else ()
        for day in days
    }
    # A rule for every day does not ask for a lesson where the grid has no slot.
    names_days = bool(rule.weekdays or rule.dates)
    keeps_empty = names_days or not any(slots_by_day.values())
    pins = []
    for day, slots in slots_by_day.items():
        if not slots and not keeps_empty:
            continue
        lessons = (wanted or len(slots)) if slots else 1
        pins.append(
            Pin(
                assignment_ids,
                slots or (window[day],),
                lessons,
                rule.id,
                sentence,
                room_ids=() if usual[day] else rooms,
            )
        )
    return pins


def _slots(
    rule: SchoolRule, scope: RuleScope, class_id: int, day: date, place: int | None
) -> tuple[Period, ...]:
    """The slots inside the rule hours: of the place's own grid, else of the class's that day."""
    building = place if place in scope.own_grid_buildings else scope.grid_building_on(class_id, day)
    slots = {
        (period.start_local, period.end_local): period
        for period in scope.periods_by_date.get(day, ())
        if period.building_id in (None, building)
        and rule.start_time <= period.start_local
        and period.end_local <= rule.end_time
    }
    return tuple(slots.values())


def _place_rooms(
    scope: RuleScope, assignment_ids: tuple[int, ...], place: int | None
) -> tuple[int, ...]:
    """The rooms of the place that seat the class(es); all of them when none does."""
    there = [room for room, building in scope.room_building.items() if building == place]
    size = max(
        (
            sum(scope.class_sizes.get(class_id) or 0 for class_id in row.class_ids)
            for row in scope.assignments
            if row.assignment_id in assignment_ids
        ),
        default=0,
    )
    fitting = [
        room
        for room in there
        if (capacity := scope.room_capacities.get(room)) is None or capacity >= size
    ]
    return tuple(sorted(fitting or there))


def _has_usual_room(scope: RuleScope, assignment_ids: tuple[int, ...], place: int | None) -> bool:
    """True when a lesson of the pin already has a usual room in the place."""
    return any(
        scope.room_building.get(room) == place
        for row in scope.assignments
        if row.assignment_id in assignment_ids
        for room in row.eligible_room_ids or ()
    )


def _alternatives(rule: SchoolRule, scope: RuleScope, class_id: int) -> tuple[int, ...]:
    """The units of the teacher and class (and subject), a predecessor before its successor."""
    teachers, subjects = rule.ids(TargetKind.TEACHER), rule.ids(TargetKind.SUBJECT)
    pending = sorted(
        row.assignment_id
        for row in scope.assignments
        if row.teacher_id in teachers
        and class_id in row.class_ids
        and (not subjects or row.subject_id in subjects)
    )
    ordered: list[int] = []
    while pending:
        waiting = {then for first, then in scope.precedences if first in pending}
        chosen = next((row for row in pending if row not in waiting), pending[0])
        pending.remove(chosen)
        ordered.append(chosen)
    return tuple(ordered)
