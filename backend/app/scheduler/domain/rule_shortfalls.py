"""What a proposal could not honour: rule shortfalls and dated schedule exceptions."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from app.scheduler.domain.block_shape import runs
from app.scheduler.domain.candidate import CandidateSchedule, PlanningSnapshot
from app.scheduler.domain.candidate_validation import (
    accepted_short_days,
    block_day,
    local_interval,
)
from app.scheduler.domain.class_day_gaps import class_day_gap_minutes
from app.scheduler.domain.pins import pin_shortfalls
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
    subject_name: str | None = None


def rule_shortfalls(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> tuple[RuleShortfall, ...]:
    """The requests that the timetable does not reach (W11), one row per rule."""
    missing: dict[tuple[int | None, str], int] = defaultdict(int)
    _add_week_minimums(snapshot, candidate, missing)
    for pin, minutes in pin_shortfalls(snapshot, candidate):
        missing[(pin.rule_id, pin.sentence)] += minutes
    _add_unmatched_pins(snapshot, missing)
    for sentence, minutes in snapshot.school_rules.group_missing if snapshot.school_rules else ():
        missing[(None, sentence)] += minutes
    return tuple(
        RuleShortfall(rule_id, sentence, minutes)
        for (rule_id, sentence), minutes in sorted(
            missing.items(), key=lambda item: (item[0][0] or 0, item[0][1])
        )
    )


def _today(snapshot: PlanningSnapshot) -> date:
    now = snapshot.now_utc
    return now.astimezone(ZoneInfo(snapshot.timezone_name)).date() if now else date.min


def _add_unmatched_pins(
    snapshot: PlanningSnapshot, missing: dict[tuple[int | None, str], int]
) -> None:
    """Fixed-time lessons of a rule with no assignment, or only of archived teachers (W11)."""
    today = _today(snapshot)
    archived = {
        row.assignment_id
        for row in snapshot.assignments
        if snapshot.teacher_is_inactive(row.teacher_id)
    }
    for pin in snapshot.school_rules.pins if snapshot.school_rules else ():
        if archived.issuperset(pin.assignment_ids) and _open(
            snapshot, pin.periods[0].school_date, today
        ):
            missing[(pin.rule_id, pin.sentence)] += pin.lessons * pin.periods[0].duration_minutes


def _add_week_minimums(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    missing: dict[tuple[int | None, str], int],
) -> None:
    """The minimums of the teacher week.

    A week with no day left to plan is not judged; the current one is judged on
    what is left of its limits (``remaining_limits``). Nor is a week after the last lesson the
    rule could count, when nothing of it is left to place.
    """
    weeks = TeacherWeeks.of(snapshot.school_rules)
    if weeks is None:
        return
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    today = _today(snapshot)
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


def _open(snapshot: PlanningSnapshot, day: date, today: date) -> bool:
    return day >= today and day not in snapshot.protected_dates


def schedule_exceptions(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> tuple[ScheduleException, ...]:
    """Accepted short days (W12), shorter blocks than requested and gaps of a day swap (W18)."""
    short_days = (
        ScheduleException("SHORT_DAY", class_id, day, minutes)
        for class_id, day, minutes in accepted_short_days(snapshot, candidate)
    )
    return (
        *short_days,
        *_short_blocks(snapshot, candidate),
        *_swap_gaps(snapshot, candidate),
    )


def _swap_gaps(snapshot: PlanningSnapshot, candidate: CandidateSchedule) -> list[ScheduleException]:
    """The gap minutes that a day swap opened and the proposal still has."""
    if not snapshot.swap_gaps:
        return []
    classes = {row.assignment_id: row.class_ids for row in snapshot.assignments}
    on_day: dict[tuple[int, date], list] = defaultdict(list)
    for lesson in candidate.lessons:
        for class_id in classes[lesson.assignment_id]:
            on_day[(class_id, lesson.period.school_date)].append(lesson.period)
    found = []
    for row in snapshot.swap_gaps:
        periods = (*row.given, *on_day[(row.class_id, row.day)])
        left = class_day_gap_minutes(snapshot, row.class_id, row.day, periods) - row.before
        # What the rest of the generation opened is not of the swap.
        if (minutes := min(left, row.opened)) > 0:
            found.append(ScheduleException("SWAP_GAP", row.class_id, row.day, minutes))
    return found


def _short_blocks(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> list[ScheduleException]:
    """Lessons the proposal leaves in a block below the requested size (F4-R09)."""
    if not snapshot.school_rules or snapshot.school_rules.block_rules is None:
        return []
    days: dict[tuple[int, date], list] = defaultdict(list)
    for lesson in candidate.lessons:
        days[(lesson.assignment_id, lesson.period.school_date)].append(lesson)
    protected = {row.lesson_id for row in snapshot.protected_lessons}
    short: dict[tuple[int, date, int], int] = defaultdict(int)
    names = {
        row.assignment_id: row.subject_name for row in snapshot.school_rules.block_rules.shapes
    }
    subject_names = {}
    for (identity, day), lessons in days.items():
        assignment = snapshot.assignment_for(identity)
        context = block_day(snapshot, assignment, day)
        if context is None or context[0].block_min is None:
            continue
        rows = {local_interval(lesson.period): lesson for lesson in lessons}
        taught = snapshot.school_rules.block_rules.given_on(identity, day)
        for run in runs([*taught, *rows], context[1]):
            editable = any(
                interval in rows and rows[interval].lesson_id not in protected for interval in run
            )
            if len(run) < context[0].block_min and editable:
                minutes = sum(
                    rows[interval].period.duration_minutes for interval in run if interval in rows
                )
                for class_id in assignment.class_ids:
                    short[(class_id, day, assignment.subject_id)] += minutes
                subject_names[assignment.subject_id] = names.get(identity)
    return [
        ScheduleException("SHORT_BLOCK", class_id, day, minutes, subject_names[subject_id])
        for (class_id, day, subject_id), minutes in sorted(short.items())
    ]
