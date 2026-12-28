"""A day swap moves the published lessons themselves (W27).

Each future lesson that the swap removes from the old date takes a free period
of the new one and keeps its identity. It never adds a lesson, so the stability
window stays closed to everything else.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import date, timedelta
from types import MappingProxyType

from .calendar import Period
from .candidate import (
    Assignment,
    PlanningSnapshot,
    ScheduledLesson,
    SwapGap,
    UnavailableResource,
)
from .candidate_validation import (
    ValidationViolationCode,
    concentration_pairs,
    day_rule_breaches,
    lesson_violations,
)
from .capacity import rooms_for
from .class_day_gaps import class_day_gap_minutes
from .group_slots import plan_groups
from .role_capacity import iso_week_of
from .rule_primitives import GroupLesson

# Facts of a published lesson that moving it does not decide.
_IGNORED = frozenset(
    {
        ValidationViolationCode.EDITABLE_WINDOW_VIOLATION,
        ValidationViolationCode.SLICE_MISMATCH,
    }
)
# ponytail: a day holds about ten lessons. The cap bounds a search in which the day
# rules or the clashes refuse most combinations; the best set found by then moves.
_MAXIMUM_STEPS = 2_000
# ponytail: the search for fewer gaps never repeats an occupation of the day, so the cap
# is rarely reached. Two swaps into one day close their gaps one after the other.
_MAXIMUM_GAP_STEPS = 6_000

#: The lessons of a class on a date that the plan no longer holds: given, or logged.
ClassHours = Mapping[tuple[int, date], Sequence[Period]]
_NO_HOURS: ClassHours = MappingProxyType({})
_Accepts = Callable[[list[ScheduledLesson]], bool]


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
    group_lessons: Sequence[GroupLesson] = (),
    given: ClassHours = _NO_HOURS,
) -> dict[int, ScheduledLesson]:
    """``lesson_id -> lesson on the new date``, for the lessons that have a place there.

    ``published`` holds the lessons that are still to be planned and ``staying``
    those the configuration keeps where they are. As many lessons as possible
    move, in the free hours that leave the class days with the fewest gaps, and at
    their own start time among equals. A move never breaks a rule that the
    published timetable respected. A protected lesson of a student group keeps its
    time: ``group_lessons`` are the published ones. ``given`` only counts for the gaps.
    """
    snapshot = plan_groups(snapshot, (), tuple(periods), published=group_lessons)
    timetable = _Timetable(snapshot, published, staying, swaps, periods, given)
    # A unit waits for its predecessors, which a later swap may move: go again.
    moved = True
    while moved:
        moved = False
        for swap in timetable.swaps:
            moved = timetable.apply(swap) or moved
    # Every lesson that can move has its place: only now look at the gaps (W18), so that a
    # swap never takes the one hour that another swap needs.
    for swap in timetable.swaps:
        timetable.close_gaps(swap)
    return timetable.moves


def swap_gaps(
    snapshot: PlanningSnapshot,
    published: Sequence[ScheduledLesson],
    staying: Sequence[ScheduledLesson],
    arranged: Sequence[ScheduledLesson],
    swaps: Sequence[DaySwap],
    periods: Sequence[Period],
    group_lessons: Sequence[GroupLesson] = (),
    given: ClassHours = _NO_HOURS,
    evicted: Set[int] = frozenset(),
) -> tuple[SwapGap, ...]:
    """The class days, on both dates of each swap, where the swap opened a gap.

    ``arranged`` are the lessons once the swaps are applied. ``evicted`` are the lessons
    of the new date that leave because the teacher takes the hours of the old weekday.
    A lesson that left for another reason leaves the day before and after: the swap did
    not open its hour.
    """
    snapshot = plan_groups(snapshot, (), tuple(periods), published=group_lessons)
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    swapped = set(evicted)
    touched = {
        (class_id, lesson.period.school_date)
        for lesson in published
        if lesson.lesson_id in evicted
        for class_id in assignments[lesson.assignment_id].class_ids
    }
    for swap in swaps:
        for lesson in published:
            assignment = assignments[lesson.assignment_id]
            if _removed_by(snapshot, swap, lesson, assignment):
                swapped.add(lesson.lesson_id)
                touched.update(
                    (class_id, day)
                    for class_id in assignment.class_ids
                    for day in (swap.source.school_date, swap.target)
                )
    kept = {row.lesson_id for row in staying} | swapped
    before = _class_days([row for row in published if row.lesson_id in kept], assignments)
    after = _class_days(arranged, assignments)
    found = []
    for key in sorted(touched):
        own = tuple(given.get(key, ()))
        old, new = (
            class_day_gap_minutes(snapshot, *key, [*own, *rows.get(key, ())])
            for rows in (before, after)
        )
        if new > old:
            found.append(SwapGap(*key, before=old, opened=new - old, given=own))
    return tuple(found)


def _class_days(
    lessons: Iterable[ScheduledLesson], assignments: Mapping[int, Assignment]
) -> dict[tuple[int, date], list[Period]]:
    days: dict[tuple[int, date], list[Period]] = defaultdict(list)
    for lesson in lessons:
        for class_id in assignments[lesson.assignment_id].class_ids:
            days[(class_id, lesson.period.school_date)].append(lesson.period)
    return days


class _Timetable:
    """The published lessons by date and assignment, updated as lessons move."""

    def __init__(
        self,
        snapshot: PlanningSnapshot,
        published: Sequence[ScheduledLesson],
        staying: Sequence[ScheduledLesson],
        swaps: Iterable[DaySwap],
        periods: Sequence[Period],
        given: ClassHours = _NO_HOURS,
    ) -> None:
        self.snapshot = snapshot
        self.given = given
        self.assignments = {row.assignment_id: row for row in snapshot.assignments}
        self.swaps = sorted(
            swaps, key=lambda row: (row.target, row.source.start_utc, row.teacher_id)
        )
        self.moves: dict[int, ScheduledLesson] = {}
        self.original = {row.lesson_id: row for row in published}
        self.periods: dict[date, list[Period]] = defaultdict(list)
        for period in sorted(periods, key=lambda row: (row.start_utc, row.building_id or 0)):
            if period.start_utc > snapshot.now_utc:
                self.periods[period.school_date].append(period)
        published_on: dict[date, list[ScheduledLesson]] = defaultdict(list)
        # assignment -> lesson -> the lesson where it stands now
        self.of_assignment: dict[int, dict[int, ScheduledLesson]] = defaultdict(dict)
        for lesson in published:
            published_on[lesson.period.school_date].append(lesson)
            self.of_assignment[lesson.assignment_id][lesson.lesson_id] = lesson
        self.removed = {
            swap: [
                lesson
                for lesson in published_on[swap.source.school_date]
                if _removed_by(snapshot, swap, lesson, self.assignments[lesson.assignment_id])
            ]
            for swap in self.swaps
        }
        # Lessons without a place where they were published: the search places them later.
        self.pending = {row.lesson_id for row in published} - {row.lesson_id for row in staying}
        self.pending.update(row.lesson_id for rows in self.removed.values() for row in rows)
        self.staying_on: dict[date, dict[int, ScheduledLesson]] = defaultdict(dict)
        for lesson in staying:
            if lesson.lesson_id not in self.pending:
                self.staying_on[lesson.period.school_date][lesson.lesson_id] = lesson
        self.predecessors: dict[int, set[int]] = defaultdict(set)
        for source, target in (*snapshot.precedences, *concentration_pairs(snapshot)):
            self.predecessors[target].add(source)
        # Concentration only orders lessons: it never asks the earlier class to be complete.
        self.completed_first: dict[int, set[int]] = defaultdict(set)
        for source, target in snapshot.precedences:
            self.completed_first[target].add(source)
        self.missing: dict[int, int] = {}

    def apply(self, swap: DaySwap) -> bool:
        """Move what has a place on the new date; say whether anything moved."""
        movers = [row for row in self._movers(swap) if row.lesson_id not in self.moves]
        if not movers:
            return False
        options = self._places(movers, swap.target)
        found = self._best(movers, options, swap.target) if any(options) else []
        self._place(found, swap.target)
        return bool(found)

    def close_gaps(self, swap: DaySwap) -> None:
        """As many lessons of the swap, in the hours that open the fewest gaps."""
        movers = self._movers(swap)
        placed = [self.moves[row.lesson_id] for row in movers if row.lesson_id in self.moves]
        if not placed:
            return
        for lesson in placed:
            del self.staying_on[swap.target][lesson.lesson_id]
        options = self._places(movers, swap.target)
        found = self._fewest_gaps(movers, options, swap.target, placed)
        self._place(found, swap.target)
        for left in {row.lesson_id for row in placed} - {row.lesson_id for row in found}:
            lesson = self.original[left]
            self.of_assignment[lesson.assignment_id][left] = lesson
            del self.moves[left]
            self.pending.add(left)

    def _movers(self, swap: DaySwap) -> list[ScheduledLesson]:
        # A shrunk curriculum releases lessons; none may enter the window first.
        rows = [row for row in self.removed[swap] if self._missing(row.assignment_id) >= 0]
        return sorted(rows, key=lambda row: (row.period.start_utc, row.lesson_id))

    def _places(
        self, movers: Sequence[ScheduledLesson], target: date
    ) -> list[list[ScheduledLesson]]:
        """The free hours of the new date for each lesson."""
        mover_ids = {row.lesson_id for row in movers}
        on_target = list(self.staying_on[target].values())
        wanted = {row.period.start_local for row in movers}
        return [
            []
            if self._blocked(lesson, mover_ids, target)
            else _options(
                self.snapshot, lesson, self.assignments, on_target, self.periods[target], wanted
            )
            for lesson in movers
        ]

    def _place(self, lessons: Iterable[ScheduledLesson], target: date) -> None:
        for lesson in lessons:
            self.staying_on[target][lesson.lesson_id] = lesson
            self.of_assignment[lesson.assignment_id][lesson.lesson_id] = lesson
            self.moves[lesson.lesson_id] = lesson
            self.pending.discard(lesson.lesson_id)

    def _missing(self, assignment_id: int) -> int:
        """The minutes that no published lesson gives yet; negative when they give too many."""
        if assignment_id not in self.missing:
            self.missing[assignment_id] = (
                sum(row.required_minutes for row in self.assignments[assignment_id].modules)
                - sum(self.snapshot.executed_for(assignment_id).values())
                - sum(row.credit_minutes for row in self.of_assignment[assignment_id].values())
            )
        return self.missing[assignment_id]

    def _waits_for(self, lesson: ScheduledLesson, earlier: ScheduledLesson) -> bool:
        """True when ``lesson`` cannot move while ``earlier`` has no place.

        That holds for a predecessor unit, and for a partial lesson, which must
        stay the last one of its assignment.
        """
        return earlier.period.start_utc < lesson.period.start_utc and (
            earlier.assignment_id in self.predecessors.get(lesson.assignment_id, ())
            or (
                earlier.assignment_id == lesson.assignment_id
                and lesson.credit_minutes < lesson.period.duration_minutes
            )
        )

    def _blocked(self, lesson: ScheduledLesson, mover_ids: set[int], target: date) -> bool:
        before = self.predecessors.get(lesson.assignment_id, set())
        if target < lesson.period.school_date and any(
            self._missing(row) > 0 for row in self.completed_first.get(lesson.assignment_id, ())
        ):
            return True
        tied = {lesson.assignment_id, *before}
        return any(
            self._waits_for(lesson, row)
            for assignment_id in tied
            for key, row in self.of_assignment.get(assignment_id, {}).items()
            if key in self.pending and key not in mover_ids
        )

    def _best(
        self,
        movers: Sequence[ScheduledLesson],
        options: Sequence[Sequence[ScheduledLesson]],
        target: date,
    ) -> list[ScheduledLesson]:
        """The largest set of options found that no rule refuses."""
        week = iso_week_of(target)
        in_week = [row for row in movers if iso_week_of(row.period.school_date) == week]
        allowed, in_order = self._judges(movers, target, in_week)

        def one_by_one(accepts: _Accepts) -> list[ScheduledLesson]:
            placed: list[ScheduledLesson] = []
            refused: list[ScheduledLesson] = []
            for index, lesson in enumerate(movers):
                options_left = self._choices(lesson, options[index], placed, refused)
                option = next((row for row in options_left if accepts([*placed, row])), None)
                if option is None:
                    refused.append(lesson)
                else:
                    placed.append(option)
            return placed

        # One by one first, so that a lesson that no rule accepts never holds the others.
        best = one_by_one(allowed)
        # Some day rules, such as the minimum presence, only accept several lessons together.
        together = one_by_one(in_order)
        if len(together) > len(best) and allowed(together):
            best = together

        # Then look for a larger set.
        possible = [sum(map(bool, options[index:])) for index in range(len(movers) + 1)]
        steps = 0

        def search(index: int, chosen: list[ScheduledLesson], left: list[ScheduledLesson]) -> None:
            nonlocal best, steps
            if len(chosen) + possible[index] <= len(best) or steps >= _MAXIMUM_STEPS:
                return
            steps += 1
            if index == len(movers):
                if allowed(chosen):
                    best = chosen
                return
            for option in self._choices(movers[index], options[index], chosen, left):
                search(index + 1, [*chosen, option], left)
            search(index + 1, chosen, [*left, movers[index]])

        search(0, [], [])

        return best

    def _judges(
        self,
        movers: Sequence[ScheduledLesson],
        target: date,
        reference: Sequence[ScheduledLesson],
    ) -> tuple[_Accepts, _Accepts]:
        """Does a set of moved lessons break a rule that ``reference`` respects, and the order?

        The second function only looks at the order of the units and of the lessons.
        """
        teachers = {_teacher(row, self.assignments[row.assignment_id]) for row in movers}
        classes = {
            class_id for row in movers for class_id in self.assignments[row.assignment_id].class_ids
        }
        week = target - timedelta(days=target.weekday())
        mover_ids = {row.lesson_id for row in movers}
        rules = self.snapshot.school_rules
        limits = rules.simultaneous_limits if rules is not None else ()
        mover_assignments = {row.assignment_id for row in movers}
        limit_members = {
            assignment_id
            for limit in limits
            if mover_assignments.intersection(limit.assignment_ids)
            for assignment_id in limit.assignment_ids
        }
        current = [
            row
            for offset in range(7)
            for row in self.staying_on.get(week + timedelta(days=offset), {}).values()
            if _teacher(row, self.assignments[row.assignment_id]) in teachers
            or classes.intersection(self.assignments[row.assignment_id].class_ids)
            or (row.period.school_date == target and row.assignment_id in limit_members)
        ]
        accepted = day_rule_breaches(self.snapshot, [*current, *reference], target)
        tied = {row.assignment_id for row in movers}
        tied.update(
            other
            for pair in (*self.snapshot.precedences, *concentration_pairs(self.snapshot))
            if tied.intersection(pair)
            for other in pair
        )
        # A lesson without a place goes wherever the search finds: no order to keep here.
        before = [
            row
            for assignment_id in tied
            for key, row in self.of_assignment.get(assignment_id, {}).items()
            if key in mover_ids or key not in self.pending
        ]
        # Against the published timetable: a half-moved one is out of order by itself.
        disorder = out_of_order(self.snapshot, [self.original[row.lesson_id] for row in before])

        def in_order(chosen: list[ScheduledLesson]) -> bool:
            moved = {row.lesson_id: row for row in chosen}
            after = [
                moved.get(row.lesson_id, row)
                for row in before
                if row.lesson_id in moved or row.lesson_id not in mover_ids
            ]
            return not out_of_order(self.snapshot, after) - disorder

        def allowed(chosen: list[ScheduledLesson]) -> bool:
            breaches = day_rule_breaches(self.snapshot, current + chosen, target)
            return not breaches - accepted and in_order(chosen)

        return allowed, in_order

    def _choices(
        self,
        lesson: ScheduledLesson,
        options: Sequence[ScheduledLesson],
        chosen: Sequence[ScheduledLesson],
        left: Sequence[ScheduledLesson],
    ) -> list[ScheduledLesson]:
        # The movers are chronological: what a lesson waits for was decided before it.
        if any(self._waits_for(lesson, row) for row in left):
            return []
        # The movers share one teacher, so two of them never share a time.
        return [
            option
            for option in options
            if not any(option.period.overlaps(row.period) for row in chosen)
        ]

    def _fewest_gaps(
        self,
        movers: Sequence[ScheduledLesson],
        options: Sequence[Sequence[ScheduledLesson]],
        target: date,
        placed: Sequence[ScheduledLesson],
    ) -> list[ScheduledLesson]:
        """As many lessons as ``placed``, with the fewest gaps and no other rule broken."""
        allowed, _ = self._judges(movers, target, placed)
        mover_ids = {row.lesson_id for row in movers}
        classes = {
            class_id for row in movers for class_id in self.assignments[row.assignment_id].class_ids
        }
        # A lesson that another swap moved may wait for one of these: that one stays placed.
        others = [self.original[key] for key in self.moves if key not in mover_ids]
        needed = {
            row.lesson_id for row in movers if any(self._waits_for(other, row) for other in others)
        }
        class_day = {
            class_id: [
                *self.given.get((class_id, target), ()),
                *(
                    row.period
                    for row in self.staying_on[target].values()
                    if class_id in self.assignments[row.assignment_id].class_ids
                ),
            ]
            for class_id in classes
        }

        def gaps(chosen: list[ScheduledLesson]) -> int:
            """The gap minutes of the classes on the new date (W18)."""
            return sum(
                class_day_gap_minutes(
                    self.snapshot,
                    class_id,
                    target,
                    [
                        *periods,
                        *(
                            row.period
                            for row in chosen
                            if class_id in self.assignments[row.assignment_id].class_ids
                        ),
                    ],
                )
                for class_id, periods in class_day.items()
            )

        best = list(placed)
        fewest = gaps(best)
        steps = 0
        seen: set[tuple] = set()
        possible = [sum(map(bool, options[index:])) for index in range(len(movers) + 1)]

        def search(index: int, chosen: list[ScheduledLesson], left: list[ScheduledLesson]) -> None:
            nonlocal best, fewest, steps
            # Two lessons of one assignment are alike, except a partial one.
            state = (
                index,
                frozenset((row.period, row.assignment_id, row.credit_minutes) for row in chosen),
                frozenset((row.assignment_id, row.credit_minutes) for row in left),
            )
            if (
                fewest == 0
                or len(chosen) + possible[index] < len(placed)
                or steps >= _MAXIMUM_GAP_STEPS
                or state in seen
            ):
                return
            seen.add(state)
            steps += 1
            if index == len(movers):
                found = gaps(chosen)
                if found < fewest and allowed(chosen):
                    best, fewest = chosen, found
                return
            lesson = movers[index]
            for option in self._choices(lesson, options[index], chosen, left):
                search(index + 1, [*chosen, option], left)
            if lesson.lesson_id not in needed:
                search(index + 1, chosen, [*left, lesson])

        search(0, [], [])
        return best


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
        for room_id in ordered_rooms(snapshot, lesson, assignment, period):
            moved: ScheduledLesson = replace(lesson, period=period, room_id=room_id)
            if not clashing(moved, current, assignments, snapshot.shared_room_ids) and all(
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


def ordered_rooms(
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


def clashing(
    moved: ScheduledLesson,
    others: Iterable[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    shared_room_ids: frozenset[int],
) -> set[UnavailableResource]:
    """Which resources of ``moved`` another lesson already uses at that time."""
    own = assignments[moved.assignment_id]
    busy: set[UnavailableResource] = set()
    for other in others:
        if not other.period.overlaps(moved.period):
            continue
        theirs = assignments[other.assignment_id]
        if other.room_id == moved.room_id and moved.room_id not in shared_room_ids:
            busy.add(UnavailableResource.ROOM)
        if _teacher(other, theirs) == _teacher(moved, own):
            busy.add(UnavailableResource.TEACHER)
        if set(theirs.class_ids) & set(own.class_ids):
            busy.add(UnavailableResource.CLASS)
    return busy


def out_of_order(snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]) -> set:
    found: set = set()
    by_assignment: dict[int, list[ScheduledLesson]] = {}
    for lesson in lessons:
        by_assignment.setdefault(lesson.assignment_id, []).append(lesson)
    for source, target in (*snapshot.precedences, *concentration_pairs(snapshot)):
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
