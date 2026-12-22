"""What a proposal could not honour: rule shortfalls and dated schedule exceptions.

Rule shortfalls stay empty until the rules that ask for a minimum exist (S9).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.scheduler.domain.candidate import CandidateSchedule, PlanningSnapshot
from app.scheduler.domain.candidate_validation import accepted_short_days


@dataclass(frozen=True)
class RuleShortfall:
    """A rule, as a sentence, and how many minutes of it were not met."""

    rule_id: int | None
    sentence: str
    missing_minutes: int


@dataclass(frozen=True)
class ScheduleException:
    """A day that departs from the usual limits for one class (for example a short day)."""

    kind: str
    class_id: int
    day: date
    minutes: int


def rule_shortfalls(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> tuple[RuleShortfall, ...]:
    return ()


def schedule_exceptions(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> tuple[ScheduleException, ...]:
    """The short days the validator accepts, one per class and date (W12)."""
    return tuple(
        ScheduleException("SHORT_DAY", class_id, day, minutes)
        for class_id, day, minutes in accepted_short_days(snapshot, candidate)
    )
