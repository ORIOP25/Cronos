"""Pure measurements and integer cost for school schedule priorities."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, time

from app.scheduler.domain.block_shape import adjacent, runs, shifts_apart
from app.scheduler.domain.calendar import Period, grid_dates
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    LessonInterval,
    PlanningSnapshot,
    ScheduledLesson,
    Unavailability,
    UnavailableResource,
    incomplete_class_ids,
)
from app.scheduler.domain.candidate_validation import class_day_shape
from app.scheduler.domain.class_day_shape import DayShape, Interval
from app.scheduler.domain.home_rooms import avoidable_room_changes
from app.scheduler.domain.priorities import (
    CRITERION_KEYS,
    LATE_DAY_COST,
    PRIORITY_MULTIPLIERS,
    UNIT_COSTS,
    PriorityWeights,
)
from app.scheduler.domain.quality import _gap_minutes

# Counts of single-lesson days, room changes and changed positions, priced in lesson minutes (T06).
LESSON_COUNT_KEYS = frozenset(
    {"teacher_single_lessons", "class_single_lessons", "class_same_room", "weekly_stability"}
)


def _period_interval(period: Period) -> Interval:
    return (
        period.start_local.hour * 60 + period.start_local.minute,
        period.end_local.hour * 60 + period.end_local.minute,
    )


def _run_slots(shape: DayShape, slots: Sequence[Interval]) -> tuple[Interval, ...]:
    """The grid hours that break a run: a break or a lunch turn never does (F4-D15)."""
    if shape.turns:
        return tuple(
            slot
            for slot in slots
            if not any(slot[0] < end and start < slot[1] for start, end in shape.turns)
        )
    if shape.lunch is not None:
        start, end, _minimum = shape.lunch
        return tuple(slot for slot in slots if not (start <= slot[0] and slot[1] <= end))
    return tuple(slots)


def subject_together_day_measure(
    snapshot: PlanningSnapshot,
    assignment_id: int,
    class_id: int,
    day: date,
    intervals: Sequence[Interval],
) -> int:
    """One class, assignment and day: extra runs plus one when lessons span two shifts."""
    rules = snapshot.school_rules.block_rules if snapshot.school_rules else None
    if rules is not None:
        limits = rules.limits_on(assignment_id, day)
        if limits is not None and limits.single_shift:
            return 0
    ordered = tuple(sorted(intervals))
    if len(ordered) < 2:
        return 0
    shape, slots = class_day_shape(snapshot, class_id, day)
    extra = max(0, len(runs(ordered, _run_slots(shape, slots))) - 1)
    both_shifts = any(
        shifts_apart(first, second, (shape,))
        for index, first in enumerate(ordered)
        for second in ordered[index + 1 :]
    )
    return extra + int(both_shifts)


def subject_together_gain(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    period: Period,
    intervals: Sequence[Interval],
) -> int:
    """Option measure: splits removed, plus one for a run continued in the same shift."""
    before = tuple(intervals)
    interval = _period_interval(period)
    after = (*before, interval)
    day = period.school_date
    rules = snapshot.school_rules.block_rules if snapshot.school_rules else None
    limits = rules.limits_on(assignment.assignment_id, day) if rules is not None else None
    if limits is not None and limits.single_shift:
        return 0
    gain = sum(
        subject_together_day_measure(snapshot, assignment.assignment_id, class_id, day, before)
        - subject_together_day_measure(snapshot, assignment.assignment_id, class_id, day, after)
        for class_id in assignment.class_ids
    )
    for class_id in assignment.class_ids:
        shape, slots = class_day_shape(snapshot, class_id, day)
        usable = _run_slots(shape, slots)
        gain += sum(
            1
            for row in before
            if adjacent(row, interval, usable) and not shifts_apart(row, interval, (shape,))
        )
    return gain


def _valid_lunch_turns(turns: Sequence[Interval], intervals: Sequence[Interval]) -> tuple[int, ...]:
    """Free turns with a lesson before and after: the class can take lunch there."""
    ordered = tuple(sorted(intervals))
    if len(turns) < 2 or not ordered:
        return ()
    return tuple(
        index
        for index, (start, end) in enumerate(turns)
        if not any(left < end and start < right for left, right in ordered)
        and any(right <= start for _left, right in ordered)
        and any(left >= end for left, _right in ordered)
    )


def lunch_turn_allocation(
    snapshot: PlanningSnapshot,
    building_id: int | None,
    intervals_by_class: Mapping[int, Sequence[Interval]],
) -> tuple[tuple[int, ...], dict[int, int]]:
    """Counts and greedy choices of the lunch turns used in one building and date."""
    rules = snapshot.school_rules.class_hours if snapshot.school_rules else None
    turns = rules.turns_for(building_id) if rules is not None else ()
    if len(turns) < 2:
        return (), {}
    counts = [0] * len(turns)
    choices: dict[int, int] = {}
    for other_id in sorted(intervals_by_class):
        valid = _valid_lunch_turns(turns, intervals_by_class[other_id])
        if not valid:
            continue
        choice = min(valid, key=lambda index: (counts[index], index))
        counts[choice] += 1
        choices[other_id] = choice
    return tuple(counts), choices


def _lunch_turn_score(counts: Sequence[int]) -> int:
    return sum(count * count for count in counts)


def lunch_turn_balance_gain(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    period: Period,
    occupancy: Mapping[tuple, Sequence[Interval]],
    class_ids: Sequence[int],
) -> int:
    """How much one option improves the lunch-turn balance of its building and date."""
    rules = snapshot.school_rules.class_hours if snapshot.school_rules else None
    if rules is None or not any(len(turns) >= 2 for _key, turns in rules.lunch_turns):
        return 0
    day = period.school_date
    interval = _period_interval(period)
    gain = 0
    for building in sorted(
        {snapshot.class_building_on(class_id, day) for class_id in assignment.class_ids},
        key=lambda value: value or 0,
    ):
        peers = [
            class_id
            for class_id in class_ids
            if snapshot.class_building_on(class_id, day) == building
        ]
        if not peers or len(rules.turns_for(building)) < 2:
            continue
        before = {
            class_id: tuple(occupancy.get(("class", class_id, day), ())) for class_id in peers
        }
        after = {
            class_id: (
                (*before[class_id], interval)
                if class_id in assignment.class_ids
                else before[class_id]
            )
            for class_id in peers
        }
        before_counts, _choices = lunch_turn_allocation(snapshot, building, before)
        after_counts, _choices = lunch_turn_allocation(snapshot, building, after)
        gain += _lunch_turn_score(before_counts) - _lunch_turn_score(after_counts)
    return gain


def _occupied_intervals(snapshot: PlanningSnapshot, candidate: CandidateSchedule):
    """The lesson intervals each teacher and class holds on each date, on the grid only."""
    teachers: dict[tuple[int, date], set[LessonInterval]] = defaultdict(set)
    classes: dict[tuple[int, date], set[LessonInterval]] = defaultdict(set)
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            raise ValueError("The candidate references an assignment outside the snapshot.")
        slots = snapshot.day_grid(lesson.period.school_date.weekday())
        if not any(slot.matches(lesson.period) for slot in slots):
            continue
        interval = LessonInterval.of(lesson.period)
        teacher_id = lesson.teacher_id or assignment.teacher_id
        teachers[(teacher_id, lesson.period.school_date)].add(interval)
        for class_id in assignment.class_ids:
            classes[(class_id, lesson.period.school_date)].add(interval)
    return teachers, classes


def _preference_minutes(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    lesson: ScheduledLesson,
) -> tuple[int, int]:
    teacher_id = lesson.teacher_id or assignment.teacher_id
    teacher_minutes = _overlap_minutes(
        lesson,
        snapshot.soft_unavailable_on(
            UnavailableResource.TEACHER, teacher_id, lesson.period.school_date
        ),
    )
    class_minutes = sum(
        _overlap_minutes(
            lesson,
            snapshot.soft_unavailable_on(
                UnavailableResource.CLASS, class_id, lesson.period.school_date
            ),
        )
        for class_id in assignment.class_ids
    )
    return teacher_minutes, class_minutes


def _overlap_minutes(lesson: ScheduledLesson, blocks: Sequence[Unavailability]) -> int:
    intervals = sorted(
        (
            max(lesson.period.start_utc, block.period.start_utc),
            min(lesson.period.end_utc, block.period.end_utc),
        )
        for block in blocks
        if block.overlaps(lesson.period)
    )
    merged = []
    for start, stop in intervals:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return sum(
        duration.days * 1440 + duration.seconds // 60
        for start, stop in merged
        if (duration := stop - start)
    )


def _single_lesson_days(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    assignments: Mapping[int, Assignment],
) -> tuple[int, int]:
    """Days a teacher (without a presence minimum) or a class has a single lesson.

    The owner counts whole days, not morning or afternoon shifts (21 Oct 2026).
    """
    teacher_days: dict[tuple[int, date], int] = defaultdict(int)
    class_days: dict[tuple[int, date], int] = defaultdict(int)
    teachers_with_minimum = {
        row.teacher_id for row in snapshot.teacher_presence if row.minimum_minutes is not None
    }
    for lesson in candidate.lessons:
        assignment = assignments[lesson.assignment_id]
        teacher_id = lesson.teacher_id or assignment.teacher_id
        if teacher_id not in teachers_with_minimum:
            teacher_days[(teacher_id, lesson.period.school_date)] += 1
        for class_id in assignment.class_ids:
            class_days[(class_id, lesson.period.school_date)] += 1
    return (
        sum(count == 1 for count in teacher_days.values()),
        sum(count == 1 for count in class_days.values()),
    )


def _weekly_stability(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    assignments: Mapping[int, Assignment],
) -> int:
    latest_by_class: dict[int, date] = {}
    subjects: dict[tuple[int, int, time, date], int] = {}
    for lesson in candidate.lessons:
        assignment = assignments[lesson.assignment_id]
        weekday = lesson.period.school_date.weekday()
        for class_id in assignment.class_ids:
            latest_by_class[class_id] = max(
                latest_by_class.get(class_id, lesson.period.school_date),
                lesson.period.school_date,
            )
            subjects[(class_id, weekday, lesson.period.start_local, lesson.period.school_date)] = (
                assignment.subject_id
            )
    changes = 0
    for class_id, latest in latest_by_class.items():
        for weekday in snapshot.grid_weekdays:
            teaching_days = tuple(
                day
                for day in grid_dates(snapshot.origin, latest, {weekday})
                if not snapshot.blocked_on(class_id, day)
            )
            starts = {
                slot.start_local for slot in snapshot.grid_slots if slot.day_of_week == weekday
            }
            for previous, current in zip(teaching_days, teaching_days[1:], strict=False):
                for start in starts:
                    before = subjects.get((class_id, weekday, start, previous))
                    after = subjects.get((class_id, weekday, start, current))
                    if before != after and (before is not None or after is not None):
                        changes += 1
    return changes


def _subject_pace(
    candidate: CandidateSchedule,
    assignments: Mapping[int, Assignment],
    *,
    incomplete: set[int] | frozenset[int] = frozenset(),
) -> int:
    completion: dict[tuple[int, int], date] = {}
    for lesson in candidate.lessons:
        assignment = assignments[lesson.assignment_id]
        for class_id in assignment.class_ids:
            if class_id in incomplete:
                continue
            key = (class_id, assignment.subject_id)
            completion[key] = max(
                completion.get(key, lesson.period.school_date), lesson.period.school_date
            )
    by_class: dict[int, list[date]] = defaultdict(list)
    for (class_id, _subject_id), day in completion.items():
        by_class[class_id].append(day)
    return sum((max(days) - min(days)).days for days in by_class.values() if len(days) > 1)


def measure_priority_metrics(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    *,
    changed_lessons: int = 0,
) -> dict[str, int | date | None]:
    """Measure all twelve priorities in integer domain units and a completion date."""
    if type(snapshot) is not PlanningSnapshot or type(candidate) is not CandidateSchedule:
        raise ValueError("Priority measurements need a snapshot and candidate schedule.")
    if type(changed_lessons) is not int or changed_lessons < 0:
        raise ValueError("Changed lesson count must be a nonnegative integer.")
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    incomplete = set(incomplete_class_ids(snapshot, candidate))
    unplaced_assignments = {entry.assignment_id for entry in candidate.unplaced}
    teacher_occupied, class_occupied = _occupied_intervals(snapshot, candidate)
    teacher_preferences = class_preferences = 0
    subject_days: defaultdict[tuple[int, int, date], list[Interval]] = defaultdict(list)
    for lesson in candidate.lessons:
        assignment = assignments[lesson.assignment_id]
        teacher_minutes, class_minutes = _preference_minutes(snapshot, assignment, lesson)
        teacher_preferences += teacher_minutes
        class_preferences += class_minutes
        interval = _period_interval(lesson.period)
        for class_id in assignment.class_ids:
            subject_days[(class_id, lesson.assignment_id, lesson.period.school_date)].append(
                interval
            )
    teacher_single, class_single = _single_lesson_days(snapshot, candidate, assignments)
    all_incomplete = bool(incomplete) and all(
        class_id in incomplete for row in snapshot.assignments for class_id in row.class_ids
    )
    finish_early: date | None = (
        None
        if all_incomplete
        else max(
            (
                lesson.period.school_date
                for lesson in candidate.lessons
                if lesson.assignment_id not in unplaced_assignments
                and any(
                    class_id not in incomplete
                    for class_id in assignments[lesson.assignment_id].class_ids
                )
            ),
            default=snapshot.origin,
        )
    )
    return {
        "finish_early": finish_early,
        "teacher_gaps": _gap_minutes(
            snapshot.grid_slots,
            teacher_occupied,
            snapshot.lunch_rule,
            snapshot.lunch_dispensed_teacher_ids,
            {
                key: snapshot.teacher_lunch_intervals(*key)
                for key in teacher_occupied
                if key in snapshot.teacher_lunch_days or snapshot.teacher_lunch_on(*key)
            },
        ),
        "class_gaps": _gap_minutes(snapshot.grid_slots, class_occupied, snapshot.lunch_rule),
        "teacher_single_lessons": teacher_single,
        "class_single_lessons": class_single,
        "teacher_preferences": teacher_preferences,
        "class_preferences": class_preferences,
        "class_same_room": avoidable_room_changes(snapshot, candidate),
        "weekly_stability": _weekly_stability(snapshot, candidate, assignments),
        "subject_pace": _subject_pace(candidate, assignments, incomplete=incomplete),
        "update_stability": changed_lessons,
        "subject_together": sum(
            subject_together_day_measure(snapshot, assignment_id, class_id, day, intervals)
            for (class_id, assignment_id, day), intervals in subject_days.items()
        ),
    }


def _lesson_minutes_measure(key: str, measure: int, lesson_minutes: int) -> int:
    return measure * lesson_minutes if key in LESSON_COUNT_KEYS else measure


def typical_lesson_minutes(grid_slots: Sequence[GridSlot]) -> int:
    """The most common grid slot length, the lesson minutes T13 prices one count at."""
    return Counter(slot.duration_minutes for slot in grid_slots).most_common(1)[0][0]


def priority_cost(
    metrics: Mapping[str, int | date | None],
    weights: PriorityWeights,
    *,
    origin: date,
    lesson_minutes: int,
    preferred_end_date: date | None = None,
) -> int:
    """Return the T13 weighted metric cost using integer arithmetic only.

    Counts of lessons (single-lesson days, room changes, changed positions) are
    priced in lesson minutes, as T06 does; ``update_stability`` already counts
    moved lessons. With ``preferred_end_date``, each day the last lesson falls
    after it adds the finish_early multiplier times ``LATE_DAY_COST`` (T12, T15).
    When ``finish_early`` is ``None`` (all classes incomplete), completion days
    are zero and lateness is skipped while pricing the other eleven criteria.
    """
    if set(metrics) != set(CRITERION_KEYS) or type(weights) is not PriorityWeights:
        raise ValueError("Priority cost needs exactly twelve metrics and validated weights.")
    finish_early = metrics["finish_early"]
    if type(origin) is not date or (finish_early is not None and type(finish_early) is not date):
        raise ValueError("Priority cost needs valid origin and completion dates.")
    if type(lesson_minutes) is not int or lesson_minutes <= 0:
        raise ValueError("Lesson minutes must be a positive integer.")
    if preferred_end_date is not None and type(preferred_end_date) is not date:
        raise ValueError("The preferred end date must be a date when given.")
    completion_days = 0 if finish_early is None else (finish_early - origin).days
    if completion_days < 0:
        raise ValueError("The completion date cannot precede the schedule origin.")
    total = 0
    for key in CRITERION_KEYS:
        measure = completion_days if key == "finish_early" else metrics[key]
        if type(measure) is not int or measure < 0:
            raise ValueError("Priority measures must be nonnegative integers.")
        priced = _lesson_minutes_measure(key, measure, lesson_minutes)
        total += PRIORITY_MULTIPLIERS[getattr(weights, key)] * UNIT_COSTS[key] * priced
    if preferred_end_date is not None and finish_early is not None:
        late_days = max(0, (finish_early - preferred_end_date).days)
        total += PRIORITY_MULTIPLIERS[weights.finish_early] * LATE_DAY_COST * late_days
    return total
