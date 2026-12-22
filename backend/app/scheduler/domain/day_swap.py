"""A day swap moves the published lessons themselves (W27).

Each future lesson that the swap removes from the old date takes a free period
of the new one and keeps its identity. It never adds a lesson, so the stability
window stays closed to everything else.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

from .calendar import Period
from .candidate import Assignment, PlanningSnapshot, ScheduledLesson
from .candidate_validation import ValidationViolationCode, day_rule_breaches, lesson_violations
from .capacity import rooms_for

# Facts of a published lesson that moving it does not decide.
_IGNORED = frozenset(
    {
        ValidationViolationCode.EDITABLE_WINDOW_VIOLATION,
        ValidationViolationCode.SLICE_MISMATCH,
    }
)
# ponytail: a day holds about ten lessons; the cap only bounds a search in which
# the day rules refuse every combination, and then nothing moves.
_MAXIMUM_COMBINATIONS = 2_000


@dataclass(frozen=True)
class DaySwap:
    teacher_id: int
    source: Period  # The hours of the old date that the swap takes away.
    target: date


def relocate_swapped_lessons(
    snapshot: PlanningSnapshot,
    published: Sequence[ScheduledLesson],
    staying: Sequence[ScheduledLesson],
    swaps: Iterable[DaySwap],
    periods: Sequence[Period],
) -> dict[int, ScheduledLesson]:
    """``lesson_id -> lesson on the new date``, for the lessons that have a place there.

    ``published`` holds the lessons that are still to be planned and ``staying``
    those the configuration keeps where they are. As many lessons as possible
    move, at their own start time when free. A move never breaks a rule that the
    published timetable respected.
    """
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    moves: dict[int, ScheduledLesson] = {}
    for swap in sorted(swaps, key=lambda row: (row.target, row.source.start_utc, row.teacher_id)):
        movers = sorted(
            (
                lesson
                for lesson in published
                if lesson.lesson_id not in moves
                and _removed_by(snapshot, swap, lesson, assignments[lesson.assignment_id])
                and _fits_curriculum(snapshot, published, assignments[lesson.assignment_id])
            ),
            key=lambda row: (row.period.start_utc, row.lesson_id),
        )
        if not movers:
            continue
        mover_ids = {row.lesson_id for row in movers}
        current = [
            moves.get(row.lesson_id, row) for row in staying if row.lesson_id not in mover_ids
        ]
        targets = sorted(
            (
                period
                for period in periods
                if period.school_date == swap.target and period.start_utc > snapshot.now_utc
            ),
            key=lambda row: (row.start_utc, row.building_id or 0),
        )
        wanted = {row.period.start_local for row in movers}
        options = [
            _options(snapshot, lesson, assignments, current, targets, wanted) for lesson in movers
        ]
        before = [moves.get(row.lesson_id, row) for row in published]
        moves.update(_best(snapshot, options, current, before, swap.target))
    return moves


def _teacher(lesson: ScheduledLesson, assignment: Assignment) -> int:
    return lesson.teacher_id or assignment.teacher_id


def _removed_by(
    snapshot: PlanningSnapshot, swap: DaySwap, lesson: ScheduledLesson, assignment: Assignment
) -> bool:
    day = lesson.period.school_date
    return (
        _teacher(lesson, assignment) == swap.teacher_id
        and lesson.period.start_utc > snapshot.now_utc
        and lesson.period.overlaps(swap.source)
        and not any(snapshot.blocked_on(row, day) for row in assignment.class_ids)
    )


def _fits_curriculum(
    snapshot: PlanningSnapshot, published: Sequence[ScheduledLesson], assignment: Assignment
) -> bool:
    """A shrunk curriculum releases lessons; none of them may enter the window first."""
    residual = sum(row.required_minutes for row in assignment.modules) - sum(
        snapshot.executed_for(assignment.assignment_id).values()
    )
    return residual >= sum(
        row.credit_minutes for row in published if row.assignment_id == assignment.assignment_id
    )


def _options(
    snapshot: PlanningSnapshot,
    lesson: ScheduledLesson,
    assignments: Mapping[int, Assignment],
    current: Sequence[ScheduledLesson],
    targets: Sequence[Period],
    wanted: set,
) -> list[ScheduledLesson]:
    """The lesson in each free period: its own start first, the others' starts last."""
    assignment = assignments[lesson.assignment_id]
    options = []
    for period in targets:
        if period.duration_minutes != lesson.period.duration_minutes:
            continue
        for room_id in _rooms(snapshot, lesson, assignment, period):
            moved = replace(lesson, period=period, room_id=room_id)
            if not _clashes(moved, current, assignments) and all(
                violation.code in _IGNORED
                for violation in lesson_violations(snapshot, moved, assignments=assignments)
            ):
                options.append(moved)
                break
    start = lesson.period.start_local
    return sorted(
        options,
        key=lambda row: (
            row.period.start_local != start,
            row.period.start_local in wanted,
        ),
    )


def _rooms(
    snapshot: PlanningSnapshot,
    lesson: ScheduledLesson,
    assignment: Assignment,
    period: Period,
) -> list[int]:
    """The room it has, then the home room of its classes, then any eligible one."""
    eligible = rooms_for(snapshot, assignment, period)
    preferred = [
        lesson.room_id,
        *(row.room_id for row in snapshot.home_rooms if row.class_id in assignment.class_ids),
        *sorted(eligible),
    ]
    return [room_id for room_id in dict.fromkeys(preferred) if room_id in eligible]


def _clashes(
    moved: ScheduledLesson,
    others: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
) -> bool:
    own = assignments[moved.assignment_id]
    for other in others:
        if not other.period.overlaps(moved.period):
            continue
        theirs = assignments[other.assignment_id]
        if (
            other.room_id == moved.room_id
            or _teacher(other, theirs) == _teacher(moved, own)
            or set(theirs.class_ids) & set(own.class_ids)
        ):
            return True
    return False


def _best(
    snapshot: PlanningSnapshot,
    options: Sequence[Sequence[ScheduledLesson]],
    current: Sequence[ScheduledLesson],
    before: Sequence[ScheduledLesson],
    target: date,
) -> dict[int, ScheduledLesson]:
    """The first of the largest sets of options that no day rule refuses."""
    accepted = day_rule_breaches(snapshot, [*current], target)
    best: list[ScheduledLesson] = []
    combinations = 0

    def search(index: int, chosen: list[ScheduledLesson]) -> None:
        nonlocal best, combinations
        if len(chosen) + len(options) - index <= len(best) or combinations > _MAXIMUM_COMBINATIONS:
            return
        if index == len(options):
            combinations += 1
            if day_rule_breaches(snapshot, [*current, *chosen], target) <= accepted and not (
                _order_breaches(snapshot, before, chosen)
            ):
                best = list(chosen)
            return
        for option in options[index]:
            # The movers share one teacher, so two of them never share a time.
            if not any(option.period.overlaps(row.period) for row in chosen):
                search(index + 1, [*chosen, option])
        search(index + 1, chosen)

    search(0, [])
    return {row.lesson_id: row for row in best}


def _order_breaches(
    snapshot: PlanningSnapshot,
    before: Sequence[ScheduledLesson],
    chosen: Sequence[ScheduledLesson],
) -> bool:
    """True when a move breaks the unit precedences or puts a partial lesson early."""
    moved = {row.lesson_id: row for row in chosen}
    after = [moved.get(row.lesson_id, row) for row in before]
    return bool(_out_of_order(snapshot, after) - _out_of_order(snapshot, before))


def _out_of_order(snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]) -> set:
    found: set = set()
    by_assignment: dict[int, list[ScheduledLesson]] = {}
    for lesson in lessons:
        by_assignment.setdefault(lesson.assignment_id, []).append(lesson)
    for source, target in snapshot.precedences:
        last = max((row.period.end_utc for row in by_assignment.get(source, ())), default=None)
        if last is not None:
            found.update(
                row.lesson_id
                for row in by_assignment.get(target, ())
                if row.period.start_utc < last
            )
    for rows in by_assignment.values():
        latest = max(row.period.start_utc for row in rows)
        found.update(
            ("partial", row.lesson_id)
            for row in rows
            if row.credit_minutes < row.period.duration_minutes and row.period.start_utc < latest
        )
    return found
