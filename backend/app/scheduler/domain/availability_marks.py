"""School availability marks (W03, W05): the single rule every reader uses.

A teacher or class that has submitted its availability stores one score per
timeslot: Aulas, Adicionais or Cargos (classes use Aulas and Adicionais only).
A submitted resource with no row for a timeslot is blank (not available). A
resource that has not submitted is free everywhere.
"""

from __future__ import annotations

from datetime import date, timedelta
from enum import StrEnum

LESSONS_SCORE = 2
ADDITIONAL_SCORE = 0
ROLES_SCORE = 3


class AvailabilityMark(StrEnum):
    AULAS = "AULAS"
    ADICIONAIS = "ADICIONAIS"
    CARGOS = "CARGOS"
    BLANK = "BLANK"
    FREE = "FREE"


_MARK_BY_SCORE = {
    LESSONS_SCORE: AvailabilityMark.AULAS,
    ADDITIONAL_SCORE: AvailabilityMark.ADICIONAIS,
    ROLES_SCORE: AvailabilityMark.CARGOS,
}


def mark_at(submitted: bool, score: int | None) -> AvailabilityMark:
    """Return the mark of one timeslot; ``score`` is None when there is no row."""
    if not submitted:
        return AvailabilityMark.FREE
    if score is None:
        return AvailabilityMark.BLANK
    try:
        return _MARK_BY_SCORE[score]
    except KeyError:
        raise ValueError(f"Unsupported availability score: {score}") from None


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def alternation_week(day: date, start: date | None) -> int:
    """Return 1 or 2: the week of ``day`` in the teacher's two-week alternation.

    Weeks count Monday to Monday from ``start`` and never stop for holidays.
    """
    if start is None:
        return 1
    return ((_monday(day) - _monday(start)).days // 7) % 2 + 1
