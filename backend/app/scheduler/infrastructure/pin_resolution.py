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
    slots_by_day = {day: _slots(rule, scope, class_id, day) for day in days}
    # A rule for every day does not ask for a lesson where the grid has no slot.
    names_days = bool(rule.weekdays or rule.dates)
    keeps_empty = names_days or not any(slots_by_day.values())
    pins = []
    for day, slots in slots_by_day.items():
        if not slots and not keeps_empty:
            continue
        lessons = (rule.params.get("lessons") or len(slots)) if slots else 1
        pins.append(Pin(assignment_ids, slots or (window[day],), lessons, rule.id, sentence))
    return pins


def _slots(rule: SchoolRule, scope: RuleScope, class_id: int, day: date) -> tuple[Period, ...]:
    """The slots of the grid the class follows that day, inside the rule hours."""
    building = scope.grid_building_on(class_id, day)
    slots = {
        (period.start_local, period.end_local): period
        for period in scope.periods_by_date.get(day, ())
        if period.building_id in (None, building)
        and rule.start_time <= period.start_local
        and period.end_local <= rule.end_time
    }
    return tuple(slots.values())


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
