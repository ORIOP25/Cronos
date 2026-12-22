"""Pure teacher presence rules for one school day (D03, D04, D06, T03).

The day splits into one or two presences: the whole day without a lunch break, or
the morning and the afternoon separated by a free lunch choice inside the
configured window. Each presence is either empty or at least the minimum hours,
and its gap is the sum of empty grid blocks between its first and last lesson.
A presence made only of protected lessons is exempt; a presence with at least one
editable lesson counts every lesson, protected included.

No clock, database, solver or environment access lives here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from app.scheduler.domain.availability_marks import alternation_week
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    LunchRule,
    PlanningSnapshot,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.capacity import canonical_periods, residual_minutes


@dataclass(frozen=True)
class PresenceLesson:
    """One lesson of a teacher on a school day, measured in local minutes."""

    start_minute: int
    end_minute: int
    protected: bool

    def __post_init__(self) -> None:
        for name in ("start_minute", "end_minute"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer.")
        if self.start_minute >= self.end_minute:
            raise ValueError("A presence lesson must have a positive duration.")
        if type(self.protected) is not bool:
            raise ValueError("The protected flag must be a boolean.")


@dataclass(frozen=True)
class PresenceSlot:
    """One visible grid block of a day and whether the teacher can teach it."""

    start_minute: int
    end_minute: int
    possible: bool

    def __post_init__(self) -> None:
        for name in ("start_minute", "end_minute"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer.")
        if self.start_minute >= self.end_minute:
            raise ValueError("A presence slot must have a positive duration.")
        if type(self.possible) is not bool:
            raise ValueError("The possible flag must be a boolean.")


def teacher_lunch_blocks(
    preferences: Iterable[tuple[int, int, int, time]],
    alternation_starts: Mapping[int, date | None],
    school_dates: Iterable[date],
    lunch_rule: LunchRule | None,
    timezone_name: str,
) -> tuple[tuple[Unavailability, ...], frozenset[tuple[int, date]]]:
    """A teacher's own lunch (W08): the forbidden interval and the days it replaces the window.

    ``preferences`` holds ``(teacher_id, weekday, week, start_time)``. The interval
    lasts the school rule's minimum and starts at ``start_time`` on every school
    date of that weekday whose alternation week matches. Without a school lunch
    rule the preference does nothing.
    """
    if lunch_rule is None:
        return (), frozenset()
    minimum = timedelta(minutes=lunch_rule.minimum_minutes)
    dates = tuple(school_dates)
    blocks: list[Unavailability] = []
    days: set[tuple[int, date]] = set()
    for teacher_id, weekday, week, start in sorted(preferences):
        end = (datetime.combine(date.min, start) + minimum).time()
        if end <= start:
            continue
        for day in dates:
            if (
                day.weekday() == weekday
                and alternation_week(day, alternation_starts.get(teacher_id)) == week
            ):
                blocks.append(
                    Unavailability(
                        UnavailableResource.TEACHER,
                        teacher_id,
                        normalize_period(day, start, end, timezone_name),
                    )
                )
                days.add((teacher_id, day))
    return tuple(blocks), frozenset(days)


def break_minutes_in(
    intervals: Sequence[tuple[int, int]], breaks: Sequence[tuple[int, int]]
) -> int:
    """Minutes of ``intervals`` covered by the union of the local ``breaks``."""
    merged: list[tuple[int, int]] = []
    for left, right in sorted((left, right) for left, right in breaks if left < right):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    return sum(
        max(0, min(end, right) - max(start, left))
        for start, end in intervals
        for left, right in merged
    )


def lunch_options(
    boundaries: Sequence[int], window_end: int, minimum: int
) -> list[tuple[int, int]]:
    """Minimal windows of at least the minimum length, anchored at a boundary.

    A maximal free run always starts at a boundary. Its first boundary at or
    after ``origin + minimum`` lies inside the run, so requiring one of these
    minimal anchors to stay free is exact and keeps the option count linear.
    """
    options: list[tuple[int, int]] = []
    for origin in boundaries:
        if origin + minimum > window_end:
            continue
        closing = next(value for value in boundaries if value >= origin + minimum)
        options.append((origin, closing))
    return options


def _lunch_choices_from_intervals(
    intervals: Sequence[tuple[int, int]], rule: LunchRule
) -> list[tuple[int, int]]:
    start = rule.window_start_minutes
    end = rule.window_end_minutes
    boundaries = {start, end}
    for interval_start, interval_end in intervals:
        if start < interval_start < end:
            boundaries.add(interval_start)
        if start < interval_end < end:
            boundaries.add(interval_end)
    return lunch_options(sorted(boundaries), end, rule.minimum_minutes)


def _free(lessons: Sequence[PresenceLesson], start: int, end: int) -> bool:
    return all(not (lesson.start_minute < end and start < lesson.end_minute) for lesson in lessons)


def _intervals_free(intervals: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    return all(not (left < end and start < right) for left, right in intervals)


def _merged_intervals(intervals: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Union of the intervals, so overlapping buildings are not double counted."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(intervals):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _gap_minutes(
    lessons: Sequence[PresenceLesson],
    grid_slots: Sequence[tuple[int, int]],
    own_lunch: Sequence[tuple[int, int]] = (),
) -> int:
    first = min(lesson.start_minute for lesson in lessons)
    last = max(lesson.end_minute for lesson in lessons)
    grid = _merged_intervals(
        (max(start, first), min(end, last))
        for start, end in grid_slots
        if end > first and start < last
    )
    removed = _merged_intervals(
        [(lesson.start_minute, lesson.end_minute) for lesson in lessons] + list(own_lunch)
    )
    total = sum(end - start for start, end in grid)
    overlap = 0
    for grid_start, grid_end in grid:
        for cut_start, cut_end in removed:
            if cut_end <= grid_start:
                continue
            if cut_start >= grid_end:
                break
            overlap += min(grid_end, cut_end) - max(grid_start, cut_start)
    return total - overlap


def _presence_complies(
    lessons: Sequence[PresenceLesson],
    rule: TeacherPresenceRule,
    grid_slots: Sequence[tuple[int, int]],
    own_lunch: Sequence[tuple[int, int]] = (),
) -> bool:
    if not lessons:
        return True
    if all(lesson.protected for lesson in lessons):
        return True
    minutes = sum(lesson.end_minute - lesson.start_minute for lesson in lessons)
    if minutes < rule.minimum_minutes:
        return False
    return _gap_minutes(lessons, grid_slots, own_lunch) <= rule.max_gap_minutes


def _day_complies_with_occupied(
    lessons: Sequence[PresenceLesson],
    rule: TeacherPresenceRule,
    *,
    lunch_rule: LunchRule | None,
    grid_slots: Sequence[tuple[int, int]],
    own: tuple[tuple[int, int], ...],
    occupied: tuple[tuple[int, int], ...],
) -> bool:
    if not rule.lunch_required:
        return _presence_complies(tuple(lessons), rule, grid_slots, own)
    if own:
        for start, end in own:
            if not _free(lessons, start, end) or not _intervals_free(occupied, start, end):
                continue
            morning = [lesson for lesson in lessons if lesson.end_minute <= start]
            afternoon = [lesson for lesson in lessons if lesson.start_minute >= end]
            if _presence_complies(morning, rule, grid_slots, own) and _presence_complies(
                afternoon, rule, grid_slots, own
            ):
                return True
        return False
    if lunch_rule is None:
        return _presence_complies(tuple(lessons), rule, grid_slots, own)
    intervals = [(lesson.start_minute, lesson.end_minute) for lesson in lessons]
    intervals.extend(occupied)
    for start, end in _lunch_choices_from_intervals(intervals, lunch_rule):
        if not _free(lessons, start, end) or not _intervals_free(occupied, start, end):
            continue
        morning = [lesson for lesson in lessons if lesson.end_minute <= start]
        afternoon = [lesson for lesson in lessons if lesson.start_minute >= end]
        if _presence_complies(morning, rule, grid_slots, own) and _presence_complies(
            afternoon, rule, grid_slots, own
        ):
            return True
    return False


def teacher_day_complies(
    lessons: Sequence[PresenceLesson],
    rule: TeacherPresenceRule,
    *,
    lunch_rule: LunchRule | None,
    grid_slots: Sequence[tuple[int, int]] = (),
    own_lunch: Sequence[tuple[int, int]] = (),
    extra_occupied: Sequence[tuple[int, int]] = (),
    extra_occupied_options: Sequence[Sequence[tuple[int, int]]] | None = None,
) -> bool:
    """True when some valid lunch split keeps every non-exempt presence compliant.

    Without a minimum the presence rule imposes nothing. The teacher's own lunch
    (W08) replaces the school window and splits the day on days it applies.
    Without a required lunch the whole day is a single presence. Otherwise, with
    a configured window there must be a free lunch choice that splits the day
    into compliant presences; else the whole day is a single presence.
    ``extra_occupied`` holds non-lesson intervals, such as travel between
    buildings, that still block a free lunch choice (F3-R03).
    ``extra_occupied_options`` lists alternative placements of those intervals;
    the day complies when any placement leaves a valid split.
    """
    if rule.minimum_minutes is None:
        return True
    own = tuple(own_lunch)
    if extra_occupied_options is None:
        options: tuple[tuple[tuple[int, int], ...], ...] = (tuple(extra_occupied),)
    else:
        options = tuple(tuple(option) for option in extra_occupied_options) or ((),)
    return any(
        _day_complies_with_occupied(
            lessons,
            rule,
            lunch_rule=lunch_rule,
            grid_slots=grid_slots,
            own=own,
            occupied=occupied,
        )
        for occupied in options
    )


def longest_presence_minutes(
    rule: TeacherPresenceRule,
    day_slots: Sequence[tuple[int, int]],
    *,
    lunch_rule: LunchRule | None,
    own_lunch: Sequence[tuple[int, int]] = (),
) -> int:
    """Most lesson minutes one presence can hold on a day with these grid slots.

    Without a required lunch the whole day is one presence. With one, a presence
    lies on one side of a free lunch choice, so the longer side is the limit.
    """
    if not rule.lunch_required:
        return sum(end - start for start, end in day_slots)
    if own_lunch:
        return max(
            (
                max(
                    sum(end - start for start, end in day_slots if end <= start_lunch),
                    sum(end - start for start, end in day_slots if start >= end_lunch),
                )
                for start_lunch, end_lunch in own_lunch
            ),
            default=0,
        )
    if lunch_rule is None:
        return sum(end - start for start, end in day_slots)
    return max(
        (
            max(
                sum(end - start for start, end in day_slots if end <= lunch_start),
                sum(end - start for start, end in day_slots if start >= lunch_end),
            )
            for lunch_start, lunch_end in _lunch_choices_from_intervals(day_slots, lunch_rule)
        ),
        default=0,
    )


def presence_minutes_fit(left: int, *, minimum: int, longest: int) -> bool:
    """True when ``left`` minutes split into presences of ``minimum`` to ``longest``.

    k presences hold any total from k x minimum to k x longest, so a total in the
    hole between two such ranges can never be taught in valid presences.
    """
    if left == 0:
        return True
    if longest < minimum:
        return False
    return any(k * minimum <= left <= k * longest for k in range(1, left // minimum + 1))


def _span_reaches_minimum(
    slots: Sequence[PresenceSlot],
    minimum: int,
    max_gap: int,
    own_lunch: Sequence[tuple[int, int]] = (),
) -> bool:
    """True when a contiguous span of slots can host a presence of the minimum.

    The span starts and ends on a possible slot; the impossible slots inside it
    are the presence holes and may not exceed the maximum gap. The teacher's own
    lunch (W08) is not a hole. An impossible run longer than the gap ends the
    search from that possible slot.
    """
    for index, slot in enumerate(slots):
        if not slot.possible:
            continue
        possible = 0
        impossible = 0
        for candidate in slots[index:]:
            duration = candidate.end_minute - candidate.start_minute
            if candidate.possible:
                possible += duration
            else:
                impossible += duration - break_minutes_in(
                    ((candidate.start_minute, candidate.end_minute),), own_lunch
                )
            if impossible > max_gap:
                break
            if candidate.possible and possible >= minimum:
                return True
    return False


def _one_timeline(slots: Sequence[PresenceSlot]) -> list[PresenceSlot]:
    """The day without the other buildings' hours, optimistically (never a false refusal).

    A blank hour overlapping a possible one is no hole, overlapping blank hours are
    one hole, and an hour that two grids share counts once. Without overlaps the
    slots are returned unchanged.
    """
    ordered = sorted(slots, key=lambda slot: (slot.start_minute, slot.end_minute))
    if all(
        left.end_minute <= right.start_minute
        for left, right in zip(ordered, ordered[1:], strict=False)
    ):
        return ordered
    possible = sorted({(slot.start_minute, slot.end_minute) for slot in slots if slot.possible})
    holes = _merged_intervals(
        (slot.start_minute, slot.end_minute)
        for slot in slots
        if not slot.possible
        and not any(start < slot.end_minute and slot.start_minute < end for start, end in possible)
    )
    return sorted(
        [PresenceSlot(start, end, True) for start, end in possible]
        + [PresenceSlot(start, end, False) for start, end in holes],
        key=lambda slot: (slot.start_minute, slot.end_minute),
    )


def teacher_can_have_presence(
    rule: TeacherPresenceRule,
    slots_by_weekday: Mapping[int, Sequence[PresenceSlot]],
    *,
    lunch_rule: LunchRule | None,
    own_lunch: Sequence[tuple[int, int]] = (),
) -> bool:
    """True when some visible day can host a presence of the minimum (D08).

    The pure pre-check uses the visible grid and the teacher's impossible blocks.
    A rule without a minimum imposes nothing. With a required lunch, the span
    must lie on one side of a free lunch option (the school window or the
    teacher's own lunch, W08), so the break can be taken without overlapping
    the presence.
    """
    if rule.minimum_minutes is None:
        return True
    minimum = rule.minimum_minutes
    max_gap = rule.max_gap_minutes or 0
    for day_slots in slots_by_weekday.values():
        slots = _one_timeline(day_slots)
        if not slots:
            continue
        if not rule.lunch_required:
            if _span_reaches_minimum(slots, minimum, max_gap, own_lunch):
                return True
            continue
        if own_lunch:
            for start, end in own_lunch:
                morning = [slot for slot in slots if slot.end_minute <= start]
                afternoon = [slot for slot in slots if slot.start_minute >= end]
                if _span_reaches_minimum(
                    morning, minimum, max_gap, own_lunch
                ) or _span_reaches_minimum(afternoon, minimum, max_gap, own_lunch):
                    return True
            continue
        if lunch_rule is None:
            if _span_reaches_minimum(slots, minimum, max_gap, own_lunch):
                return True
            continue
        for start, end in _lunch_choices_from_intervals(
            ((slot.start_minute, slot.end_minute) for slot in slots), lunch_rule
        ):
            morning = [slot for slot in slots if slot.end_minute <= start]
            afternoon = [slot for slot in slots if slot.start_minute >= end]
            if _span_reaches_minimum(morning, minimum, max_gap, own_lunch) or _span_reaches_minimum(
                afternoon, minimum, max_gap, own_lunch
            ):
                return True
    return False


def impossible_presence_teacher_ids(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...]
) -> tuple[int, ...]:
    """Prove a minimum cannot fit, using optimistic physical daily capacity.

    Ignore competing classes, rooms and protected dates: excluding those here
    could reject a mixed presence that legitimately counts protected lessons.
    Teachers with no editable demand retain the protected-only exemption.
    """
    teachers_with_demand = {
        row.teacher_id
        for row in snapshot.assignments
        if not snapshot.teacher_is_inactive(row.teacher_id)
        and residual_minutes(snapshot, row.assignment_id) > 0
    }
    rules = [
        rule
        for rule in snapshot.teacher_presence
        if rule.minimum_minutes is not None and rule.teacher_id in teachers_with_demand
    ]
    if not rules:
        return ()
    ordered = tuple(
        period
        for period in canonical_periods(periods)
        if any(slot.matches(period) for slot in snapshot.grid_slots)
    )
    impossible = []
    for rule in rules:
        days: dict[date, list[PresenceSlot]] = {}
        for period in ordered:
            possible = not any(
                row.overlaps(period)
                for row in snapshot.hard_unavailable_on(
                    UnavailableResource.TEACHER, rule.teacher_id, period.school_date
                )
            )
            days.setdefault(period.school_date, []).append(
                PresenceSlot(
                    period.start_local.hour * 60 + period.start_local.minute,
                    period.end_local.hour * 60 + period.end_local.minute,
                    possible,
                )
            )
        if not any(
            teacher_can_have_presence(
                rule,
                {0: slots},
                lunch_rule=snapshot.lunch_rule,
                own_lunch=snapshot.teacher_lunch_intervals(rule.teacher_id, school_date),
            )
            for school_date, slots in days.items()
        ):
            impossible.append(rule.teacher_id)
    return tuple(sorted(impossible))
