"""What a proposal could not honour: rule shortfalls and dated schedule exceptions."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from app.scheduler.domain.candidate import CandidateSchedule, PlanningSnapshot
from app.scheduler.domain.candidate_validation import accepted_short_days
from app.scheduler.domain.teacher_limits import TeacherWeeks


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
    """The minimums of the teacher week that the timetable does not reach (W11).

    A week with no day left to plan is not judged; the current one is judged on
    what is left of its limits (``remaining_limits``). Nor is a week after the last lesson the
    rule could count, when nothing of it is left to place.
    """
    weeks = TeacherWeeks.of(snapshot.school_rules)
    if weeks is None:
        return ()
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    now = snapshot.now_utc
    today = now.astimezone(ZoneInfo(snapshot.timezone_name)).date() if now else date.min
    lessons = []
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        teacher_id = lesson.teacher_id or assignment.teacher_id
        day = lesson.period.school_date
        weeks.add(teacher_id, assignment.class_ids, day, lesson.period.duration_minutes)
        lessons.append((teacher_id, assignment.class_ids, day))
    unplaced = [assignments[row.assignment_id] for row in candidate.unplaced]
    missing: dict[tuple[int | None, str], int] = defaultdict(int)
    for index, limit in enumerate(weeks.limits):
        if limit.min_minutes is None or not any(_open(snapshot, day, today) for day in limit.days):
            continue
        short = limit.min_minutes - weeks.minutes(index)
        if short <= 0:
            continue
        last = max(
            (
                day
                for teacher_id, class_ids, day in lessons
                if teacher_id == limit.teacher_id and limit.counts(class_ids)
            ),
            default=None,
        )
        pending = any(
            row.teacher_id == limit.teacher_id and limit.counts(row.class_ids) for row in unplaced
        )
        if pending or last is None or limit.days[0] <= last:
            missing[(limit.rule_id, limit.sentence)] += short
    return tuple(
        RuleShortfall(rule_id, sentence, minutes)
        for (rule_id, sentence), minutes in sorted(
            missing.items(), key=lambda item: (item[0][0] or 0, item[0][1])
        )
    )


def _open(snapshot: PlanningSnapshot, day: date, today: date) -> bool:
    return day >= today and day not in snapshot.protected_dates


def schedule_exceptions(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> tuple[ScheduleException, ...]:
    """The short days the validator accepts, one per class and date (W12)."""
    return tuple(
        ScheduleException("SHORT_DAY", class_id, day, minutes)
        for class_id, day, minutes in accepted_short_days(snapshot, candidate)
    )
